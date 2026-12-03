"""Series Bible page: version viewer, diff, proposals, and regeneration (§M, T-UI-05)."""

from __future__ import annotations

from typing import Any

import streamlit as st

from studio.services import bible as svc_bible
from studio.services import runs as svc_runs
from studio.services.dto import ActionContext, ActionResult, CostPreview
from studio.ui.confirm import render_confirm_step, render_free_confirm_step
from studio.ui.format import format_ts_short
from studio.ui.rtl import inject_rtl_css_once, render_text_preview, sanitize_widget_key
from studio.ui.state import open_services
from studio.ui.theme import inject_theme_once, render_status_badge


def _render_bible_sections(content: dict[str, Any]) -> None:
    if content.get("premise"):
        st.markdown("**Premise**")
        render_text_preview(str(content["premise"]), direction="auto")
    if content.get("world"):
        st.markdown("**World**")
        render_text_preview(str(content["world"]), direction="auto")
    chars = content.get("characters") or []
    st.markdown(f"**Characters** ({len(chars)})")
    if chars:
        for ch in chars:
            render_text_preview(str(ch), direction="auto")
    else:
        st.caption("None")
    for label, key in (("Style tokens", "style_tokens"), ("Tone", "tone")):
        items = content.get(key) or []
        if items:
            st.markdown(f"**{label}** ({len(items)})")
            st.write(", ".join(str(x) for x in items))
    notes = content.get("continuity_notes")
    st.markdown("**Continuity notes**")
    if notes:
        render_text_preview(str(notes), direction="auto")
    else:
        st.caption("None")


def render() -> None:
    """Render the Series Bible page."""
    inject_theme_once()
    inject_rtl_css_once()
    st.title("Series Bible")

    svc = open_services()
    series_rows = svc_bible.list_series(svc)
    if not series_rows:
        st.info("No series found in this workspace yet.")
        return

    series_ids = [r["id"] for r in series_rows]
    series_labels = {
        r["id"]: f"{r['name']} ({r['id']}) · v{r['latest_version']}" for r in series_rows
    }
    selected_series = st.selectbox(
        "Series",
        options=series_ids,
        format_func=lambda sid: series_labels.get(sid, sid),
        key="bible_series_select",
    )

    vers = svc_bible.versions(svc, str(selected_series))
    if not vers:
        st.info("This series has no Series Bible versions yet.")
    else:
        v_nums = [v.version for v in vers]
        selected_ver = st.selectbox(
            "Bible version",
            options=v_nums,
            format_func=lambda v: f"Version {v}",
            key="bible_version_select",
        )
        current = svc_bible.bible_view(svc, str(selected_series), version=int(selected_ver))
        st.caption(
            f"v{current.version} · sha={current.sha256[:12]} · "
            f"created_by={current.created_by} · {format_ts_short(current.created_at)}"
        )
        _render_bible_sections(current.content)

        if len(v_nums) >= 2:
            st.subheader("Structural diff")
            c1, c2 = st.columns(2)
            with c1:
                v_left = st.selectbox(
                    "From version",
                    options=v_nums,
                    index=min(1, len(v_nums) - 1),
                    key="bible_diff_left",
                )
            with c2:
                v_right = st.selectbox(
                    "To version",
                    options=v_nums,
                    index=0,
                    key="bible_diff_right",
                )
            if v_left != v_right:
                diff_data = svc_bible.diff(
                    svc, str(selected_series), int(v_left), int(v_right)
                )
                st.json(diff_data)

    st.subheader("Proposals")
    props = [p for p in svc_bible.proposals(svc) if p.series_id == str(selected_series)]
    if not props:
        st.caption("No bible proposals for this series.")
    else:
        for prop in props:
            with st.container(border=True):
                tone = "warn" if prop.stale else ("ok" if prop.status == "accepted" else "info")
                status_text = "stale (base moved)" if prop.stale else prop.status
                render_status_badge(
                    f"Proposal {prop.id} · {status_text} · base v{prop.base_bible_version} "
                    f"(current v{prop.current_bible_version})",
                    tone=tone,
                )
                detail = svc_bible.proposal(svc, prop.id)
                by_type: dict[str, list[dict[str, Any]]] = {}
                for fact in detail.facts:
                    by_type.setdefault(str(fact.get("type") or "fact"), []).append(fact)

                for ftype, flist in sorted(by_type.items()):
                    st.markdown(f"**{ftype}** ({len(flist)})")
                    for fact in flist:
                        item = fact.get("item") or fact
                        render_text_preview(str(item), direction="auto")
                        ev_list = fact.get("evidence") or []
                        if ev_list:
                            with st.expander(
                                f"Evidence scenes ({len(ev_list)})",
                                expanded=False,
                            ):
                                for ev in ev_list:
                                    st.write(
                                        f"Scene `{ev.get('scene_id', '')}`: "
                                        f"{ev.get('scene_text') or ev.get('quote') or ''}"
                                    )

                is_pending = prop.status in ("pending", "stale")
                if is_pending:
                    col_acc, col_rej = st.columns(2)
                    with col_acc:

                        def _accept_prop(
                            ctx: ActionContext,
                            pid: str = prop.id,
                        ) -> ActionResult:
                            return svc_bible.accept(open_services(), ctx, proposal_id=pid)

                        render_free_confirm_step(
                            scope=f"bible_acc_{prop.id}",
                            button_label="Accept proposal",
                            summary=(
                                f"Accept whole proposal {prop.id} and bump Series Bible version."
                            ),
                            execute_fn=_accept_prop,
                            disabled=prop.stale,
                        )
                    with col_rej:
                        reason = st.text_input(
                            "Reject reason",
                            value="rejected by producer",
                            key=sanitize_widget_key(prop.id, prefix="bible_rej_reason"),
                        )

                        def _reject_prop(
                            ctx: ActionContext,
                            pid: str = prop.id,
                            rsn: str = reason,
                        ) -> ActionResult:
                            return svc_bible.reject(
                                open_services(), ctx, proposal_id=pid, reason=rsn
                            )

                        render_free_confirm_step(
                            scope=f"bible_rej_{prop.id}",
                            button_label="Reject proposal",
                            summary=f"Reject proposal {prop.id}.",
                            execute_fn=_reject_prop,
                        )

                    if prop.stale:
                        st.caption(
                            "Accept is disabled because the Series Bible version advanced. "
                            "Regenerate the proposal against the latest bible."
                        )

                        def _regen_preview(eid: str = prop.episode_id) -> CostPreview:
                            return svc_bible.propose_preview(open_services(), episode_id=eid)

                        def _regen_exec(
                            ctx: ActionContext,
                            prev: CostPreview,
                            eid: str = prop.episode_id,
                        ) -> ActionResult:
                            return svc_bible.propose(
                                open_services(), ctx, episode_id=eid, preview=prev
                            )

                        render_confirm_step(
                            scope=f"bible_regen_{prop.id}",
                            button_label="Regenerate proposal (paid)",
                            preview_fn=_regen_preview,
                            execute_fn=_regen_exec,
                        )

    # Also allow triggering a new proposal for any episode in this series
    ep_runs = [r for r in svc_runs.list_runs(svc, limit=100) if r.series_id == selected_series]
    if ep_runs:
        with st.expander("Generate new proposal for an episode"):
            ep_ids = list(dict.fromkeys(r.episode_id for r in ep_runs))
            ep_pick = st.selectbox("Episode", options=ep_ids, key="bible_new_prop_ep")

            def _new_prop_preview(eid: str = str(ep_pick)) -> CostPreview:
                return svc_bible.propose_preview(open_services(), episode_id=eid)

            def _new_prop_exec(
                ctx: ActionContext,
                prev: CostPreview,
                eid: str = str(ep_pick),
            ) -> ActionResult:
                return svc_bible.propose(open_services(), ctx, episode_id=eid, preview=prev)

            render_confirm_step(
                scope=f"bible_new_prop_{ep_pick}",
                button_label="Preview & propose bible update",
                preview_fn=_new_prop_preview,
                execute_fn=_new_prop_exec,
            )


if __name__ == "__main__":
    render()
