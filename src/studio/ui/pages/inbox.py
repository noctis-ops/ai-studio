"""Inbox ("Needs you") page (§I, T-UI-01, T-UI-02, T-UI-10, T-UIG-04)."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from studio.services import budget as svc_budget
from studio.services import gates as svc_gates
from studio.services import runs as svc_runs
from studio.services import system as svc_system
from studio.services.dto import ActionContext, ActionResult
from studio.ui.confirm import render_free_confirm_step
from studio.ui.format import format_ts_short, format_usd, format_usd_exact
from studio.ui.rtl import inject_rtl_css_once, render_text_preview, sanitize_widget_key
from studio.ui.state import (
    open_services,
    set_selected_episode_id,
    set_selected_gate_id,
    set_selected_run_id,
)
from studio.ui.theme import inject_theme_once, render_status_badge


def _render_status_strip() -> None:
    svc = open_services()
    worker = svc_system.worker_status(svc)
    bview = svc_budget.budget_view(svc)

    col_w, col_k, col_b, col_r = st.columns([2, 2, 3, 1])
    with col_w:
        if worker.status == "running":
            render_status_badge(f"Worker: running (pid {worker.pid or '?'})", tone="ok")
        else:
            render_status_badge("Worker: stopped", tone="warn")
    with col_k:
        if bview.kill_switch_tripped:
            render_status_badge("Kill-switch: ACTIVE", tone="error")
        else:
            render_status_badge("Kill-switch: clear", tone="ok")
    with col_b:
        cap_str = (
            format_usd(bview.month_cap_musd)
            if bview.month_cap_musd is not None
            else "uncapped"
        )
        rem_str = (
            format_usd(bview.month_remaining_musd)
            if bview.month_remaining_musd is not None
            else "uncapped"
        )
        st.metric(
            label=f"Monthly budget ({bview.month_ref})",
            value=f"{format_usd_exact(bview.month_spent_musd)} / {cap_str}",
            delta=f"Remaining: {rem_str}",
        )
    with col_r:
        st.button("Refresh", key="inbox_manual_refresh")

    if worker.status != "running":
        st.warning("worker stopped: approved work will not run")


def render() -> None:
    """Render the Inbox page."""
    inject_theme_once()
    inject_rtl_css_once()
    st.title("Inbox — Needs you")

    svc = open_services()
    refresh_s = max(1, int(getattr(svc.settings.ui, "refresh_s", 3)))

    @st.fragment(run_every=refresh_s)
    def _live_strip() -> None:
        _render_status_strip()

    _live_strip()

    pending_gates = svc_gates.list_gates(svc, status="pending")
    all_runs = svc_runs.list_runs(svc, limit=100)
    failed_runs = [r for r in all_runs if r.status == "failed"]
    halted_runs = [r for r in all_runs if r.status == "halted_budget"]
    orphans = svc_budget.potential_orphans(svc)

    st.subheader(f"Pending gates ({len(pending_gates)})")
    if not pending_gates:
        st.info("No pending gates waiting for review.")
    else:
        run_lookup = {r.id: r for r in all_runs}
        for gate in pending_gates:
            run_row = run_lookup.get(gate.run_id)
            ep_title = run_row.episode_title if run_row else gate.episode_id
            label = gate.stage_label
            with st.container(border=True):
                c1, c2, c3 = st.columns([3, 3, 2])
                with c1:
                    st.markdown(f"**{label}**")
                    st.caption(
                        f"Gate `{gate.id}` · run `{gate.run_id}` · "
                        f"{format_ts_short(gate.created_at)}"
                    )
                with c2:
                    render_text_preview(ep_title, direction="auto")
                with c3:
                    if st.button(
                        "Review gate",
                        key=sanitize_widget_key(gate.id, prefix="inbox_rev"),
                    ):
                        set_selected_gate_id(gate.id)
                        set_selected_run_id(gate.run_id)
                        set_selected_episode_id(gate.episode_id)
                        try:
                            st.switch_page(str(Path(__file__).with_name("review.py")))
                        except Exception:
                            st.info(f"Selected gate {gate.id}; open Review page.")

    if orphans:
        st.subheader(f"Potential orphan calls ({len(orphans)})")
        st.error("possible double charge, check the provider dashboard")
        st.table(
            [
                {
                    "id": o.id,
                    "ts": format_ts_short(o.ts),
                    "capability": o.capability,
                    "model": o.model_key,
                    "status": o.status,
                    "cost": format_usd_exact(o.cost_musd),
                    "episode": o.episode_id or "-",
                }
                for o in orphans
            ]
        )

    st.subheader(f"Failed runs ({len(failed_runs)})")
    if not failed_runs:
        st.caption("No failed runs.")
    else:
        for run in failed_runs:
            with st.container(border=True):
                st.markdown(f"**Run `{run.id}`** ({run.profile}) — failed")
                render_text_preview(run.episode_title, direction="auto")
                is_prod = any(s.stage == "s4p_media_preflight" for s in run.stages)

                def _resume_failed(
                    ctx: ActionContext,
                    rid: str = run.id,
                    prod: bool = is_prod,
                ) -> ActionResult:
                    return svc_runs.resume_run(
                        open_services(), ctx, run_id=rid, production=prod
                    )

                render_free_confirm_step(
                    scope=f"inbox_resume_{run.id}",
                    button_label="Resume run",
                    summary=f"Resume failed run {run.id} (re-queues from failed stage).",
                    execute_fn=_resume_failed,
                )

    st.subheader(f"Budget-halted runs ({len(halted_runs)})")
    if not halted_runs:
        st.caption("No halted_budget runs.")
    else:
        for run in halted_runs:
            with st.container(border=True):
                st.markdown(
                    f"**Run `{run.id}`** ({run.profile}) — halted_budget "
                    f"(spent {format_usd_exact(run.spent_musd)})"
                )
                render_text_preview(run.episode_title, direction="auto")
                is_prod = any(s.stage == "s4p_media_preflight" for s in run.stages)

                def _resume_halted(
                    ctx: ActionContext,
                    rid: str = run.id,
                    prod: bool = is_prod,
                ) -> ActionResult:
                    return svc_runs.resume_run(
                        open_services(), ctx, run_id=rid, production=prod
                    )

                render_free_confirm_step(
                    scope=f"inbox_resume_halted_{run.id}",
                    button_label="Resume halted run",
                    summary=f"Resume halted_budget run {run.id}.",
                    execute_fn=_resume_halted,
                )


if __name__ == "__main__":
    render()
