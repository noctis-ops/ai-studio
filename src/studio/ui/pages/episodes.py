"""Episodes list, New episode form, and 7 detail tabs (§I, §L, §N, T-UI-04, T-UI-06..08)."""

from __future__ import annotations

from datetime import UTC, datetime

import streamlit as st

from studio.domain.enums import Profile
from studio.services import bible as svc_bible
from studio.services import budget as svc_budget
from studio.services import export as svc_export
from studio.services import gates as svc_gates
from studio.services import media as svc_media
from studio.services import retention as svc_retention
from studio.services import runs as svc_runs
from studio.services import shots as svc_shots
from studio.services.db import Services
from studio.services.dto import ActionContext, ActionResult, CostPreview, RunView
from studio.ui.confirm import render_confirm_step, render_free_confirm_step
from studio.ui.format import (
    format_bytes,
    format_ts_short,
    format_usd_exact,
    safe_label,
)
from studio.ui.media import render_media_ref
from studio.ui.narration_editor import render_narration_editor
from studio.ui.rtl import inject_rtl_css_once, render_text_preview, sanitize_widget_key
from studio.ui.state import (
    open_services,
    selected_episode_id,
    selected_run_id,
    set_selected_episode_id,
    set_selected_run_id,
    show_service_error,
)
from studio.ui.theme import inject_theme_once, render_status_badge


def _render_new_episode_form(svc: Services) -> None:
    with st.expander("New episode / run", expanded=False):
        mode = st.radio(
            "Pipeline mode",
            options=("demo", "production"),
            horizontal=True,
            key="new_ep_mode",
        )
        final_ok, final_reason = svc_runs.final_profile_eligibility(svc)
        profiles = (
            [Profile.SANDBOX.value, Profile.DRAFT.value, Profile.FINAL.value]
            if mode == "demo"
            else [Profile.DRAFT.value, Profile.FINAL.value]
        )
        if not final_ok:
            st.caption(f"`final` profile unavailable: {final_reason}")
            profiles = [p for p in profiles if p != Profile.FINAL.value]

        profile = st.selectbox("Profile", options=profiles, key="new_ep_profile")
        series_rows = svc_bible.list_series(svc)
        series_choices: list[str | None] = [None] + [r["id"] for r in series_rows]
        series_map = {r["id"]: f"{r['name']} ({r['id']})" for r in series_rows}
        series_id = st.selectbox(
            "Series",
            options=series_choices,
            format_func=lambda sid: (
                "Default / new series" if sid is None else series_map.get(sid, sid)
            ),
            key="new_ep_series",
        )
        concept = st.text_area(
            "Concept",
            value="" if mode == "demo" else "An inspiring desert oasis fable",
            key="new_ep_concept",
        )
        source_kind = st.radio(
            "Origin",
            options=("original", "adaptation"),
            horizontal=True,
            key="new_ep_source_kind",
        )
        source_ref: str | None = None
        source_license: str | None = None
        if source_kind == "adaptation":
            source_ref = st.text_input("Source reference", key="new_ep_source_ref")
            source_license = st.text_input("Source license", key="new_ep_source_license")

        all_langs = list(svc.settings.languages)
        all_aspects = list(svc.settings.aspects)
        languages = st.multiselect(
            "Languages",
            options=all_langs,
            default=all_langs[:1],
            key="new_ep_langs",
        )
        aspects = st.multiselect(
            "Aspects",
            options=all_aspects,
            default=all_aspects[:1],
            key="new_ep_aspects",
        )

        # B14: never expose auto_approve in final profile.
        auto_approve = False
        if profile != Profile.FINAL.value:
            auto_approve = st.checkbox(
                "Auto-approve gates (sandbox/draft only)",
                value=False,
                key="new_ep_auto_approve",
            )

        ack_label: str | None = None
        if mode == "production":
            ack_label = "I acknowledge paid LLM spend for S1-S4 (--allow-paid-llm)"

        res = render_confirm_step(
            scope=f"new_run_{mode}_{profile}",
            button_label="Preview & start run",
            preview_fn=lambda: svc_runs.create_run_preview(
                open_services(),
                mode=str(mode),
                profile=str(profile),
                languages=list(languages) or None,
                aspects=list(aspects) or None,
            ),
            execute_fn=lambda ctx, prev: svc_runs.start_run(
                open_services(),
                ctx,
                mode=str(mode),
                profile=str(profile),
                concept=concept or None,
                series_id=series_id,
                languages=list(languages) or None,
                aspects=list(aspects) or None,
                auto_approve=bool(auto_approve) and profile != Profile.FINAL.value,
                allow_paid_llm=(mode == "production"),
                source_kind=str(source_kind),
                source_ref=source_ref,
                source_license=source_license,
                preview=prev,
            ),
            extra_ack_label=ack_label,
        )
        if res is not None and isinstance(res.data, dict):
            rid = res.data.get("run_id")
            eid = res.data.get("episode_id")
            if rid:
                set_selected_run_id(str(rid))
            if eid:
                set_selected_episode_id(str(eid))


def _render_pipeline_tab(svc: Services, run_id: str) -> None:
    run = svc_runs.get_run(svc, run_id)
    render_status_badge(f"Status: {run.status}", tone="ok" if run.status == "completed" else "info")
    st.caption(
        f"Run `{run.id}` · profile `{run.profile}` · spent {format_usd_exact(run.spent_musd)}"
    )

    is_prod = any(s.stage == "s4p_media_preflight" for s in run.stages)
    if run.status in ("failed", "halted_budget"):
        render_free_confirm_step(
            scope=f"ep_resume_{run.id}",
            button_label="Resume run",
            summary=f"Resume run {run.id}.",
            execute_fn=lambda ctx: svc_runs.resume_run(
                open_services(), ctx, run_id=run.id, production=is_prod
            ),
        )

    st.markdown("**Stages**")
    if run.stages:
        st.table(
            [
                {
                    "stage": s.stage,
                    "subject": f"{s.subject_kind}:{s.subject_id}",
                    "status": s.status,
                    "attempt": s.attempt,
                    "error": s.error_message or "-",
                    "remediation": s.remediation or "-",
                }
                for s in run.stages
            ]
        )
    else:
        st.caption("No stage runs recorded yet.")

    for s in run.stages:
        if s.purged_info:
            sha = str(s.purged_info.get("sha") or "")
            subj = s.subject_id if s.subject_id != "episode" else None
            st.warning(
                f"Stage `{s.stage}` failed due to purged asset `{sha[:12]}`. "
                "Authorize one-shot repay and resume below."
            )
            def _repay_prev(stg: str = s.stage, sb: str | None = subj) -> CostPreview:
                live_svc = open_services()
                return svc_retention.repay_preview(
                    live_svc.write.db,
                    settings=live_svc.settings,
                    run_id=run.id,
                    stage=stg,
                    subject=sb,
                )

            def _repay_exec(
                ctx: ActionContext,
                prev: CostPreview,
                stg: str = s.stage,
                sb: str | None = subj,
            ) -> ActionResult:
                live_svc = open_services()
                data = svc_retention.authorize_repay(
                    live_svc.write.db,
                    live_svc.clock,
                    live_svc.ids,
                    settings=live_svc.settings,
                    run_id=run.id,
                    stage=stg,
                    subject=sb,
                    confirm_token=prev.confirm_token,
                    typed_confirmation=ctx.typed_confirmation,
                    actor=ctx.actor,
                    idempotency_key=ctx.idempotency_key,
                )
                return ActionResult(
                    action="authorize_repay",
                    subject_kind="cache_key",
                    subject_id=prev.subject_id,
                    status="succeeded",
                    data=data,
                )

            res = render_confirm_step(
                scope=f"repay_{run.id}_{s.stage}_{s.subject_id}",
                button_label=f"Preview & authorize repay ({s.stage})",
                preview_fn=_repay_prev,
                execute_fn=_repay_exec,
            )
            if res is not None:
                st.info("Repay authorized. Click Resume run above to re-enqueue.")

    st.markdown("**Jobs**")
    if run.jobs:
        st.table(
            [
                {
                    "id": j.id,
                    "stage": j.stage,
                    "subject": j.subject_id,
                    "status": j.status,
                    "attempt": j.attempt,
                    "updated": format_ts_short(j.updated_at),
                    "error": j.last_error or "-",
                }
                for j in run.jobs
            ]
        )
    else:
        st.caption("No jobs recorded.")


def _render_script_tab(svc: Services, episode_id: str) -> None:
    data = svc_runs.episode_script(svc, episode_id=episode_id)
    for deliv in data["deliverables"]:
        st.markdown(
            f"**Deliverable `{deliv['id']}`** ({deliv['aspect']} · {deliv['language']} · "
            f"safety={deliv['safety_status']})"
        )
        meta = deliv.get("metadata") or {}
        if meta:
            st.json(meta)
    for track in data["tracks"]:
        tid = track["id"]
        st.markdown(f"**Track `{tid}` ({track['aspect']})**")
        scenes = data["scenes_by_track"].get(tid, [])
        if scenes:
            st.table(scenes)
        shots = data["shots_by_track"].get(tid, [])
        if shots:
            st.table(shots)


def _render_shots_tab(svc: Services, run_id: str, episode_id: str) -> None:
    shot_rows = svc_shots.list_shots(svc, episode_id=episode_id)
    if not shot_rows:
        st.info("No shots planned for this episode yet.")
        return

    st.table(
        [
            {
                "id": sh.id,
                "aspect": sh.aspect,
                "shot_no": sh.seq_no,
                "status": sh.status,
                "kf_attempts": sh.keyframe_attempts,
                "clip_attempts": sh.clip_attempts,
                "cost": format_usd_exact(sh.total_cost_musd),
                "kf_qc": sh.latest_keyframe.qc_status if sh.latest_keyframe else "-",
                "clip_qc": sh.latest_clip.qc_status if sh.latest_clip else "-",
                "prompt": safe_label(sh.prompt, max_len=60),
            }
            for sh in shot_rows
        ]
    )

    shot_ids = [s.id for s in shot_rows]
    shot_map = {s.id: s for s in shot_rows}
    pick = st.selectbox(
        "Inspect shot attempt history",
        options=shot_ids,
        format_func=lambda sid: f"{sid} (#{shot_map[sid].seq_no}, {shot_map[sid].aspect})",
        key=sanitize_widget_key(episode_id, prefix="shot_hist_pick"),
    )
    sh = shot_map[str(pick)]
    if sh.keyframe_attempts >= 3 or sh.clip_attempts >= 3:
        st.warning(
            f"High attempt count on {sh.id} "
            f"(keyframes={sh.keyframe_attempts}, clips={sh.clip_attempts}); "
            f"total cost so far: {format_usd_exact(sh.total_cost_musd)}."
        )

    attempts = svc_shots.attempt_history(svc, shot_id=str(pick))
    if attempts:
        st.table(
            [
                {
                    "attempt_id": a.id,
                    "kind": a.kind,
                    "no": a.attempt_no,
                    "qc": a.qc_status,
                    "cost": format_usd_exact(a.cost_musd),
                    "nonce": a.nonce,
                    "created": format_ts_short(a.created_at),
                }
                for a in attempts
            ]
        )
        max_mb = int(getattr(svc.settings.ui, "inline_video_max_mb", 250))
        with_media = [a for a in attempts if a.conformed_asset_id or a.asset_id]
        if len(with_media) >= 2:
            st.markdown("**Side-by-side comparison**")
            c1, c2 = st.columns(2)
            for col, att in ((c1, with_media[-2]), (c2, with_media[-1])):
                with col:
                    sha = str(att.conformed_asset_id or att.asset_id)
                    try:
                        ref = svc_media.media_ref(svc, sha)
                        render_media_ref(
                            ref,
                            max_video_mb=max_mb,
                            label=f"{att.kind} #{att.attempt_no} ({att.qc_status})",
                        )
                    except Exception as exc:
                        show_service_error(exc, home=svc.home)
        elif with_media:
            att = with_media[-1]
            sha = str(att.conformed_asset_id or att.asset_id)
            try:
                render_media_ref(
                    svc_media.media_ref(svc, sha),
                    max_video_mb=max_mb,
                    label=f"Latest {att.kind} #{att.attempt_no}",
                )
            except Exception as exc:
                show_service_error(exc, home=svc.home)

    st.markdown("**Regenerate shots**")
    regen_kind = st.radio(
        "Kind",
        options=("keyframe", "clip"),
        horizontal=True,
        key=sanitize_widget_key(episode_id, prefix="regen_kind"),
    )
    sel_shots = st.multiselect(
        "Select shots",
        options=shot_ids,
        default=shot_ids[:1],
        key=sanitize_widget_key(episode_id, prefix="regen_shots"),
    )
    regen_reason = st.text_input(
        "Reason",
        value="visual refinement",
        key=sanitize_widget_key(episode_id, prefix="regen_reason"),
    )
    if sel_shots:
        high_attempts = any(
            (
                shot_map[sid].keyframe_attempts
                if regen_kind == "keyframe"
                else shot_map[sid].clip_attempts
            )
            >= 3
            for sid in sel_shots
        )
        warn_msg = (
            "One or more selected shots already have >= 3 attempts."
            if high_attempts
            else None
        )
        render_confirm_step(
            scope=f"shot_regen_{run_id}_{regen_kind}",
            button_label="Preview regeneration cost",
            preview_fn=lambda: svc_shots.regenerate_preview(
                open_services(),
                run_id=run_id,
                shot_ids=list(sel_shots),
                kind=str(regen_kind),
            ),
            execute_fn=lambda ctx, prev: svc_shots.regenerate(
                open_services(),
                ctx,
                run_id=run_id,
                shot_ids=list(sel_shots),
                kind=str(regen_kind),
                reason=regen_reason,
                preview=prev,
            ),
            warning_text=warn_msg,
        )


def _render_costs_tab(svc: Services, episode_id: str) -> None:
    bview = svc_budget.budget_view(svc, episode_id=episode_id)
    st.metric(
        "Episode spent",
        format_usd_exact(bview.episode_spent_musd),
        delta=(
            f"Remaining: {format_usd_exact(bview.episode_remaining_musd)}"
            if bview.episode_remaining_musd is not None
            else "uncapped"
        ),
    )
    models = svc_budget.by_model(svc, episode_id=episode_id)
    if models:
        st.table(
            [
                {
                    "capability": m["capability"],
                    "model": m["model_key"],
                    "calls": m["calls"],
                    "spent": format_usd_exact(int(m["spent_musd"])),
                }
                for m in models
            ]
        )
    entries, _ = svc_budget.ledger(svc, episode_id=episode_id, page=1, page_size=50)
    if entries:
        st.table(
            [
                {
                    "ts": format_ts_short(e.ts),
                    "capability": e.capability,
                    "model": e.model_key,
                    "status": e.status,
                    "cache_hit": "yes" if e.cache_hit else "no",
                    "cost": format_usd_exact(e.cost_musd),
                }
                for e in entries
            ]
        )


def _render_export_publish_tab(svc: Services, run: RunView) -> None:
    delivs = svc_runs.episode_deliverables(svc, episode_id=run.episode_id)
    if not delivs:
        st.info("No deliverables yet.")
        return

    g3_gates = [
        g for g in svc_gates.gate_history(svc, run_id=run.id) if g.gate == "G3_FINAL_CUT"
    ]
    g3_approved = any(g.status == "approved" for g in g3_gates)

    for d in delivs:
        did = d["id"]
        with st.container(border=True):
            st.markdown(
                f"**Deliverable `{did}`** ({d['aspect']} · {d['language']} · `{d['channel_id']}`)"
            )
            try:
                pre = svc_export.export_preflight(svc, run_id=run.id, deliverable_id=did)
                st.caption(
                    f"Preflight ({pre.profile}): final_ready={pre.can_export_final} · "
                    f"blockers={list(pre.blockers)} · draft_flags={list(pre.draft_flags)}"
                )
            except Exception as exc:
                pre = None
                show_service_error(exc, home=svc.home)

            exports = svc_export.list_exports(svc, deliverable_id=did)
            if exports:
                for ex in exports:
                    st.write(f"Export `{ex.id}` ({ex.profile}, {ex.status}) -> `{ex.rel_dir_path}`")
                    if ex.files:
                        st.table(list(ex.files))
                    if ex.metadata:
                        with st.expander(f"metadata.json ({ex.id})"):
                            st.json(ex.metadata)
            else:
                st.caption("No exports written yet.")

            if g3_approved:
                override_reason = ""
                override_phrase: str | None = None
                use_override = False
                if run.profile == Profile.FINAL.value and pre and pre.overrides_available:
                    use_override = st.checkbox(
                        "Override commercial-use check (final only, audited)",
                        key=sanitize_widget_key(did, prefix="exp_ovr"),
                    )
                    if use_override:
                        override_reason = st.text_input(
                            "Override reason (>= 20 chars)",
                            key=sanitize_widget_key(did, prefix="exp_ovr_reason"),
                        )
                        override_phrase = "override commercial use"

                def _exp_exec(
                    ctx: ActionContext,
                    target: str = did,
                    ovr: bool = use_override,
                    rsn: str = override_reason,
                ) -> ActionResult:
                    return svc_export.export_run(
                        open_services(),
                        ctx,
                        run_id=run.id,
                        deliverable=target,
                        override_commercial_use=ovr,
                        reason=rsn or None,
                    )

                render_free_confirm_step(
                    scope=f"export_{run.id}_{did}",
                    button_label="Export now",
                    summary=f"Write versioned export bundle for deliverable {did}.",
                    typed_phrase=override_phrase if use_override else None,
                    execute_fn=_exp_exec,
                )
            else:
                st.caption("Export now unlocks only after G3 Final render is approved.")

            def _rebuild_exec(ctx: ActionContext, target: str = did) -> ActionResult:
                return svc_export.render_rebuild(
                    open_services(), ctx, run_id=run.id, deliverable=target
                )

            render_free_confirm_step(
                scope=f"rebuild_{run.id}_{did}",
                button_label="Rebuild render (free)",
                summary=(
                    f"Re-queue S11 assembly for {did}. "
                    "Warning: a new render requires a new G3 approval round."
                ),
                execute_fn=_rebuild_exec,
            )

    st.subheader("Publish")
    st.caption(
        "Publishing marks the episode closed to future paid stages and enables retention purge."
    )
    deliv_ids = [str(d["id"]) for d in delivs]
    deliv_labels = {
        str(d["id"]): f"{d['id']} ({d['aspect']} · {d['language']})" for d in delivs
    }
    pub_deliv = st.selectbox(
        "Deliverable to publish",
        options=deliv_ids,
        format_func=lambda did: deliv_labels.get(did, did),
        key=f"pub_deliv_{run.episode_id}",
    )
    pub_url = st.text_input("Published URL (http/https)", key=f"pub_url_{run.episode_id}")
    pub_at = st.text_input(
        "Published at (UTC ISO-8601)",
        value=datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        key=f"pub_at_{run.episode_id}",
    )
    allow_non_final = st.checkbox(
        "Allow non-final export (H6.7)",
        value=False,
        key=f"pub_non_final_{run.episode_id}",
    )
    non_final_reason = ""
    if allow_non_final:
        non_final_reason = st.text_input(
            "Non-final publish reason",
            key=f"pub_reason_{run.episode_id}",
        )
    render_free_confirm_step(
        scope=f"publish_{run.episode_id}",
        button_label="Mark published",
        summary=(
            f"Publish deliverable {pub_deliv} (episode {run.episode_id}). "
            "This closes the episode to paid stages and enables purge."
        ),
        typed_phrase=run.episode_id,
        execute_fn=lambda ctx: svc_retention.publish_mark(
            open_services(),
            ctx,
            deliverable_id=str(pub_deliv),
            url=pub_url,
            published_at=pub_at or None,
            allow_non_final=allow_non_final,
            reason=non_final_reason or None,
        ),
    )


def _render_retention_tab(svc: Services, episode_id: str) -> None:
    try:
        plan = svc_retention.purge_plan(svc, episode_id=episode_id)
        st.write(
            f"Purge candidates: {plan.total_count} · "
            f"Reclaimable: {format_bytes(plan.total_bytes)} · "
            f"Protected: {plan.protected}"
        )
        if plan.protected_counts:
            st.caption(f"Protected breakdown: {plan.protected_counts}")
        if plan.items:
            st.table(list(plan.items))
    except Exception as exc:
        show_service_error(exc, home=svc.home)

    prefix = episode_id[:8]
    st.caption(
        "Purge refuses unpublished episodes. Locked files are reported so you can close "
        "any video player and re-run safely."
    )
    res = render_free_confirm_step(
        scope=f"purge_{episode_id}",
        button_label="Run episode purge",
        summary=f"Purge eligible intermediates for episode {episode_id}.",
        typed_phrase=prefix,
        execute_fn=lambda ctx: svc_retention.purge_run(
            open_services(), ctx, episode_id=episode_id
        ),
    )
    if res is not None and isinstance(res.details, dict):
        locked = res.details.get("locked") or res.details.get("errors") or []
        if locked:
            st.warning(
                "Some files were locked and kept. Close any active player and re-run purge: "
                f"{locked}"
            )


def render() -> None:
    """Render the Episodes list, New episode form, and Detail tabs."""
    inject_theme_once()
    inject_rtl_css_once()
    st.title("Episodes")

    svc = open_services()
    _render_new_episode_form(svc)

    runs = svc_runs.list_runs(svc, limit=200)
    if not runs:
        st.info("No episodes or runs found yet.")
        return

    page_size = int(getattr(svc.settings.ui, "table_page_size", 50))
    total_pages = max(1, (len(runs) + page_size - 1) // page_size)
    page = 1
    if total_pages > 1:
        page = int(st.number_input("Page", min_value=1, max_value=total_pages, value=1))
    start = (page - 1) * page_size
    page_runs = runs[start : start + page_size]

    st.subheader("Runs")
    st.table(
        [
            {
                "run_id": r.id,
                "episode_id": r.episode_id,
                "title": safe_label(r.episode_title, max_len=45),
                "series": r.series_id,
                "profile": r.profile,
                "status": r.status,
                "languages": ",".join(r.languages),
                "aspects": ",".join(r.aspects),
                "spent": format_usd_exact(r.spent_musd),
                "cap": format_usd_exact(r.cap_musd) if r.cap_musd is not None else "uncapped",
                "updated": format_ts_short(r.updated_at),
            }
            for r in page_runs
        ]
    )

    run_ids = [r.id for r in runs]
    run_map = {r.id: r for r in runs}
    cur_run = selected_run_id()
    if cur_run not in run_map:
        cur_ep = selected_episode_id()
        cur_run = next((r.id for r in runs if r.episode_id == cur_ep), run_ids[0])
    chosen_run_id = st.selectbox(
        "Inspect episode / run",
        options=run_ids,
        index=run_ids.index(cur_run),
        format_func=lambda rid: (
            f"{rid} — {run_map[rid].episode_title[:40]} ({run_map[rid].status})"
        ),
        key="episodes_select_run",
    )
    set_selected_run_id(str(chosen_run_id))
    active_run = run_map[str(chosen_run_id)]
    set_selected_episode_id(active_run.episode_id)

    render_text_preview(active_run.episode_title, direction="auto")

    tabs = st.tabs(
        [
            "Pipeline",
            "Script",
            "Narration",
            "Shots",
            "Costs",
            "Export & Publish",
            "Retention",
        ]
    )
    with tabs[0]:
        _render_pipeline_tab(svc, active_run.id)
    with tabs[1]:
        _render_script_tab(svc, active_run.episode_id)
    with tabs[2]:
        render_narration_editor(svc, episode_id=active_run.episode_id)
    with tabs[3]:
        _render_shots_tab(svc, active_run.id, active_run.episode_id)
    with tabs[4]:
        _render_costs_tab(svc, active_run.episode_id)
    with tabs[5]:
        _render_export_publish_tab(svc, active_run)
    with tabs[6]:
        _render_retention_tab(svc, active_run.episode_id)


if __name__ == "__main__":
    render()
