"""Gate Review page: frozen vs live panel + per-kind bodies G0/G1/G2/G3 (§I, §J)."""

from __future__ import annotations

import json
from typing import Any

import streamlit as st

from studio.domain.enums import GateKind
from studio.services import export as svc_export
from studio.services import gates as svc_gates
from studio.services import media as svc_media
from studio.services import narration as svc_narration
from studio.services import runs as svc_runs
from studio.services import shots as svc_shots
from studio.services.db import Services
from studio.services.dto import ActionContext, ActionResult, GatePanelView, GateView
from studio.ui.confirm import render_confirm_step, render_free_confirm_step
from studio.ui.format import format_usd_exact, safe_label
from studio.ui.media import render_media_ref
from studio.ui.narration_editor import render_narration_editor
from studio.ui.rtl import (
    direction_for_language,
    inject_rtl_css_once,
    language_display_name,
    render_text_preview,
    sanitize_widget_key,
)
from studio.ui.state import (
    open_services,
    selected_gate_id,
    set_selected_gate_id,
    show_service_error,
)
from studio.ui.theme import inject_theme_once, render_drift_banner, render_status_badge


def _render_panel_card(title: str, panel: GatePanelView | None) -> None:
    st.markdown(f"**{title}**")
    if panel is None:
        st.caption("No panel snapshot recorded.")
        return
    st.write(
        f"Verdict: **{panel.verdict}** · "
        f"Estimate: {format_usd_exact(panel.estimate_musd)} · "
        f"Spent: {format_usd_exact(panel.spent_musd)} · "
        f"Reserved: {format_usd_exact(panel.reserved_musd)}"
    )
    ep_rem = (
        format_usd_exact(panel.episode_remaining_musd)
        if panel.episode_remaining_musd is not None
        else "uncapped"
    )
    mo_rem = (
        format_usd_exact(panel.month_remaining_musd)
        if panel.month_remaining_musd is not None
        else "uncapped"
    )
    st.caption(f"Remaining caps — episode: {ep_rem} · monthly: {mo_rem}")
    if panel.estimate_by_bucket:
        st.caption(
            "Buckets: "
            + ", ".join(
                f"{k}={format_usd_exact(v)}"
                for k, v in sorted(panel.estimate_by_bucket.items())
            )
        )


def _over_cap_ack_label(gate: GateView) -> str | None:
    verdict = (gate.live_panel.verdict if gate.live_panel else "") or ""
    if verdict == "over_remaining_cap":
        return "I acknowledge this approval exceeds remaining cap (over_remaining_cap)"
    return None


def _render_g1_script(svc: Services, gate: GateView) -> None:
    st.subheader("G1 Script review")
    script = svc_runs.episode_script(svc, episode_id=gate.episode_id)
    for track in script["tracks"]:
        tid = track["id"]
        st.markdown(f"**Track `{tid}` ({track['aspect']})**")
        if script["scenes_by_track"].get(tid):
            st.table(script["scenes_by_track"][tid])
        if script["shots_by_track"].get(tid):
            st.table(script["shots_by_track"][tid])

    lines = svc_narration.get_narration(svc, episode_id=gate.episode_id)
    if lines:
        st.markdown("**Narration lines**")
        for ln in lines:
            st.caption(
                f"[{language_display_name(ln.language)}] Line {ln.seq_no} · "
                f"billable={ln.billable_chars}"
            )
            render_text_preview(ln.text_final, direction=direction_for_language(ln.language))

    with st.expander("Open Narration editor"):
        render_narration_editor(svc, episode_id=gate.episode_id)

    st.caption(
        "Note (B13): Full gate reject is not supported on G1 Script; "
        "edit narration lines above if text changes are needed before approval."
    )


def _render_g1_metadata(gate: GateView) -> tuple[bool, str | None]:
    st.subheader("G1 Metadata & safety review")
    delivs = gate.payload.get("deliverables") or []
    total_flagged = 0
    for d in delivs:
        meta = json.loads(str(d.get("metadata_json") or "{}")) if d.get("metadata_json") else {}
        safety = str(d.get("safety_status") or "pending")
        issues = meta.get("issues") if isinstance(meta, dict) else []
        if safety == "flagged":
            total_flagged += max(1, len(issues) if isinstance(issues, list) else 1)

        with st.container(border=True):
            render_status_badge(
                f"Deliverable {d.get('id')} ({d.get('language')}) · safety={safety}",
                tone="warn" if safety == "flagged" else "ok",
            )
            if isinstance(meta, dict):
                if meta.get("title"):
                    render_text_preview(str(meta["title"]), direction="auto")
                if meta.get("description"):
                    render_text_preview(str(meta["description"]), direction="auto")
                if meta.get("tags"):
                    st.caption(f"Tags: {meta['tags']}")
                if issues:
                    st.warning(f"Safety issues: {issues}")

    if total_flagged > 0:
        st.caption("UX guard (non-policy): acknowledge flagged metadata issues before approving.")
        return True, f"I have read {total_flagged} flagged issue(s)"
    return False, None


def _render_g0_sheets(svc: Services, gate: GateView) -> None:
    st.subheader("G0 Character sheets")
    sheets = gate.payload.get("sheets") or []
    if not sheets:
        st.info("No character sheets found for this gate.")
        return
    max_mb = int(getattr(svc.settings.ui, "inline_video_max_mb", 250))

    by_char: dict[str, list[dict[str, Any]]] = {}
    for sh in sheets:
        by_char.setdefault(str(sh.get("character_id") or "char"), []).append(sh)

    all_sheet_ids: list[str] = []
    for char_id, rows in by_char.items():
        st.markdown(f"**Character `{char_id}`**")
        for sh in rows:
            sid = str(sh.get("id") or "")
            all_sheet_ids.append(sid)
            st.caption(
                f"Sheet `{sid}` · status={sh.get('status')} · role={sh.get('role', '-')}"
            )
            sha = sh.get("asset_id") or sh.get("asset_sha256")
            if sha:
                try:
                    render_media_ref(svc_media.media_ref(svc, str(sha)), max_video_mb=max_mb)
                except Exception as exc:
                    show_service_error(exc, home=svc.home)

    if gate.status == "pending" and all_sheet_ids:
        sel = st.multiselect(
            "Reject character sheets",
            options=all_sheet_ids,
            key=sanitize_widget_key(gate.id, prefix="g0_rej_sheets"),
        )
        reason = st.text_input(
            "Sheet rejection reason",
            value="character consistency needs improvement",
            key=sanitize_widget_key(gate.id, prefix="g0_rej_reason"),
        )
        if sel:
            render_confirm_step(
                scope=f"g0_reject_{gate.id}",
                button_label="Reject selected sheets",
                preview_fn=lambda: svc_gates.decision_preview(
                    open_services(), gate_id=gate.id, decision="reject"
                ),
                execute_fn=lambda ctx, prev: svc_gates.reject_gate(
                    open_services(),
                    ctx,
                    gate_id=gate.id,
                    snapshot_hash_shown=gate.snapshot_hash,
                    note=reason,
                    sheet_ids=list(sel),
                    preview=prev,
                ),
            )


def _render_g2_animatic(svc: Services, gate: GateView) -> None:
    st.subheader("G2 Animatic review")
    delivs = gate.payload.get("deliverables") or []
    max_mb = int(getattr(svc.settings.ui, "inline_video_max_mb", 250))

    for d in delivs:
        did = str(d["id"])
        try:
            anim = svc_media.animatic_view(svc, gate.run_id, did)
            ref = anim.get("media")
            if ref is not None:
                render_media_ref(
                    ref,
                    max_video_mb=max_mb,
                    label=f"Animatic ({d.get('language')})",
                )
        except Exception as exc:
            show_service_error(exc, home=svc.home)

    shots = svc_shots.list_shots(svc, episode_id=gate.episode_id)
    if shots:
        st.table(
            [
                {
                    "id": s.id,
                    "shot_no": s.seq_no,
                    "aspect": s.aspect,
                    "duration_ms": s.clip_duration_ms,
                    "frames": s.clip_frames,
                    "speed": s.speed_factor,
                    "hold": s.hold_frames,
                    "kf_qc": s.latest_keyframe.qc_status if s.latest_keyframe else "-",
                    "prompt": safe_label(s.prompt, max_len=50),
                }
                for s in shots
            ]
        )
        for s in shots:
            att = s.latest_keyframe
            if att and (att.conformed_asset_id or att.asset_id):
                sha = str(att.conformed_asset_id or att.asset_id)
                try:
                    render_media_ref(
                        svc_media.media_ref(svc, sha),
                        max_video_mb=max_mb,
                        label=f"Shot #{s.seq_no} ({s.id})",
                    )
                except Exception as exc:
                    show_service_error(exc, home=svc.home)

        if gate.status == "pending":
            shot_ids = [s.id for s in shots]
            reject_all = st.checkbox(
                "Reject all shots",
                value=False,
                key=sanitize_widget_key(gate.id, prefix="g2_rej_all"),
            )
            sel_shots = (
                shot_ids
                if reject_all
                else st.multiselect(
                    "Select shots to reject",
                    options=shot_ids,
                    key=sanitize_widget_key(gate.id, prefix="g2_rej_shots"),
                )
            )
            note = st.text_input(
                "Keyframe rejection reason",
                value="regenerate keyframe composition",
                key=sanitize_widget_key(gate.id, prefix="g2_rej_note"),
            )
            if sel_shots:
                render_confirm_step(
                    scope=f"g2_reject_{gate.id}",
                    button_label="Preview & reject selected shots",
                    preview_fn=lambda: svc_gates.decision_preview(
                        open_services(),
                        gate_id=gate.id,
                        decision="reject",
                        shot_ids=list(sel_shots),
                        all_shots=reject_all,
                    ),
                    execute_fn=lambda ctx, prev: svc_gates.reject_gate(
                        open_services(),
                        ctx,
                        gate_id=gate.id,
                        snapshot_hash_shown=gate.snapshot_hash,
                        note=note,
                        shot_ids=list(sel_shots),
                        preview=prev,
                    ),
                )


def _render_g3_final(svc: Services, gate: GateView) -> tuple[dict[str, Any], bool]:
    st.subheader("G3 Final render review")
    delivs = gate.payload.get("deliverables") or []
    max_mb = int(getattr(svc.settings.ui, "inline_video_max_mb", 250))

    if delivs:
        tabs = st.tabs([f"{d.get('language')} · {d.get('id')}" for d in delivs])
        for tab, d in zip(tabs, delivs, strict=True):
            did = str(d["id"])
            with tab:
                try:
                    rv = svc_media.render_view(svc, gate.run_id, did)
                    if rv.get("media") is not None:
                        render_media_ref(
                            rv["media"],
                            max_video_mb=max_mb,
                            label=f"Final render ({d.get('language')})",
                        )
                except Exception as exc:
                    show_service_error(exc, home=svc.home)

                try:
                    qc = svc_media.qc_view(svc, gate.run_id, did)
                    checks = qc.get("checks") or []
                    if checks:
                        st.markdown("**S12 Render QC**")
                        st.table(
                            [
                                {
                                    "check": c.get("name") or c.get("check"),
                                    "status": c.get("status"),
                                    "detail": c.get("detail") or c.get("message") or "-",
                                    "advice": c.get("advice") or "-",
                                }
                                for c in checks
                            ]
                        )
                except Exception as exc:
                    show_service_error(exc, home=svc.home)

                try:
                    pre = svc_export.export_preflight(svc, run_id=gate.run_id, deliverable_id=did)
                    st.info(
                        f"If you approve now, S13 ({pre.profile}) would: "
                        f"can_export_final={pre.can_export_final}, "
                        f"blockers={list(pre.blockers)}, draft_flags={list(pre.draft_flags)}"
                    )
                except Exception as exc:
                    show_service_error(exc, home=svc.home)

                if gate.status == "pending":
                    rej_reason = st.text_input(
                        f"Reject deliverable {did} reason (re-runs S11 free)",
                        value="audio/render adjustment requested",
                        key=sanitize_widget_key(f"{gate.id}_{did}", prefix="g3_rej_reason"),
                    )
                    def _rej_deliv(
                        ctx: ActionContext,
                        target: str = did,
                        rsn: str = rej_reason,
                    ) -> ActionResult:
                        return svc_gates.reject_gate(
                            open_services(),
                            ctx,
                            gate_id=gate.id,
                            snapshot_hash_shown=gate.snapshot_hash,
                            note=rsn,
                            deliverable_id=target,
                        )

                    render_free_confirm_step(
                        scope=f"g3_rej_{gate.id}_{did}",
                        button_label=f"Reject deliverable {did}",
                        summary=f"Re-run S11 assembly for deliverable {did} (free).",
                        execute_fn=_rej_deliv,
                    )

    st.markdown("**Release checklist**")
    st.caption(
        "reviewed_full_render is an operator attestation; the UI cannot verify video playback."
    )
    reviewed = st.checkbox(
        "I reviewed the full render (attestation)",
        value=False,
        key=sanitize_widget_key(gate.id, prefix="chk_reviewed"),
    )
    kids_choice = st.radio(
        "Audience: made for kids?",
        options=("No (general audience)", "Yes (made for kids)"),
        index=None,
        key=sanitize_widget_key(gate.id, prefix="chk_kids"),
    )
    ai_disc = st.checkbox(
        "AI-generated / synthetic content disclosure enabled",
        value=True,
        key=sanitize_widget_key(gate.id, prefix="chk_ai"),
    )
    third_party = st.checkbox(
        "Third-party IP cleared / confirmed",
        value=False,
        key=sanitize_widget_key(gate.id, prefix="chk_ip"),
    )
    licenses_ok = st.checkbox(
        "Asset & model licenses confirmed",
        value=False,
        key=sanitize_widget_key(gate.id, prefix="chk_lic"),
    )

    complete = (
        reviewed
        and kids_choice is not None
        and third_party
        and licenses_ok
    )
    checklist = {
        "reviewed_full_render": reviewed,
        "audience_made_for_kids": (kids_choice == "Yes (made for kids)")
        if kids_choice is not None
        else None,
        "ai_disclosure": ai_disc,
        "third_party_ip_confirmed": third_party,
        "licenses_confirmed": licenses_ok,
    }
    return checklist, complete


def render() -> None:
    """Render the Gate Review page."""
    inject_theme_once()
    inject_rtl_css_once()
    st.title("Gate Review")

    svc = open_services()
    pending = svc_gates.list_gates(svc, status="pending")
    all_gates = pending or svc_gates.list_gates(svc, status=None)
    if not all_gates:
        st.info("No gates recorded in this workspace yet.")
        return

    gate_ids = [g.id for g in all_gates]
    gate_map = {g.id: g for g in all_gates}
    cur_gid = selected_gate_id()
    if cur_gid not in gate_map:
        cur_gid = gate_ids[0]

    picked_id = st.selectbox(
        "Select gate",
        options=gate_ids,
        index=gate_ids.index(cur_gid),
        format_func=lambda gid: (
            f"{gate_map[gid].stage_label} ({gid}, {gate_map[gid].status})"
        ),
        key="review_gate_select",
    )
    set_selected_gate_id(str(picked_id))
    gate = svc_gates.get_gate(svc, str(picked_id))

    st.header(gate.stage_label)
    render_status_badge(
        f"Status: {gate.status}", tone="ok" if gate.status == "approved" else "info"
    )
    st.caption(
        f"Gate `{gate.id}` ({gate.gate}) · Run `{gate.run_id}` · "
        f"Snapshot `{gate.snapshot_hash[:12]}`"
    )

    render_drift_banner(gate.drift_fields)
    col_pres, col_live = st.columns(2)
    with col_pres:
        _render_panel_card("Presented panel (frozen)", gate.presented_panel)
    with col_live:
        _render_panel_card("Live panel (current)", gate.live_panel)

    stage_name = str(gate.payload.get("stage") or "")
    checklist_payload: dict[str, Any] | None = None
    approve_disabled = gate.status != "pending"
    approve_disabled_reason: str | None = (
        f"Gate is already {gate.status}." if gate.status != "pending" else None
    )
    extra_ack = _over_cap_ack_label(gate)

    if stage_name in ("shot_plan", "demo_script"):
        _render_g1_script(svc, gate)
    elif stage_name == "metadata_safety":
        need_ux, ux_label = _render_g1_metadata(gate)
        if need_ux and ux_label:
            extra_ack = extra_ack or ux_label
    elif gate.gate == GateKind.G0_CHARACTERS.value:
        _render_g0_sheets(svc, gate)
    elif gate.gate == GateKind.G2_KEYFRAMES.value:
        _render_g2_animatic(svc, gate)
    elif gate.gate == GateKind.G3_FINAL_CUT.value:
        checklist_payload, chk_ok = _render_g3_final(svc, gate)
        if gate.status == "pending" and not chk_ok:
            approve_disabled = True
            approve_disabled_reason = "Complete the release checklist above before approving."

    if gate.status == "pending":
        st.divider()
        approve_note = st.text_input(
            "Approval note (optional)",
            value="",
            key=sanitize_widget_key(gate.id, prefix="approve_note"),
        )
        render_confirm_step(
            scope=f"gate_approve_{gate.id}",
            button_label="Approve gate",
            preview_fn=lambda: svc_gates.decision_preview(
                open_services(), gate_id=gate.id, decision="approve"
            ),
            execute_fn=lambda ctx, prev: svc_gates.approve_gate(
                open_services(),
                ctx,
                gate_id=gate.id,
                snapshot_hash_shown=gate.snapshot_hash,
                note=approve_note or None,
                checklist=checklist_payload,
                preview=prev,
            ),
            disabled=approve_disabled,
            disabled_reason=approve_disabled_reason,
            extra_ack_label=extra_ack,
        )


if __name__ == "__main__":
    render()
