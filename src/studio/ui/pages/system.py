"""System page: doctor rows, worker status, encoder probe, config summary, GC (§I, T-UI-09)."""

from __future__ import annotations

import streamlit as st

from studio.services import retention as svc_retention
from studio.services import system as svc_system
from studio.ui.confirm import render_free_confirm_step
from studio.ui.format import format_bytes, format_ts_short
from studio.ui.rtl import inject_rtl_css_once
from studio.ui.state import open_services, show_service_error
from studio.ui.theme import inject_theme_once, render_status_badge


def render() -> None:
    """Render the System diagnostics & maintenance page."""
    inject_theme_once()
    inject_rtl_css_once()
    st.title("System")

    svc = open_services()

    st.subheader("Worker status")
    worker = svc_system.worker_status(svc)
    if worker.status == "running":
        render_status_badge(f"Worker: running (pid {worker.pid or '?'})", tone="ok")
    else:
        render_status_badge("Worker: stopped", tone="warn")
    st.caption(
        f"Lock: `{worker.lock_path}` · started: {format_ts_short(worker.started_at)} "
        f"· version: {worker.version or '-'}"
    )
    if worker.stale_info:
        st.warning("Stale worker.json detected for a dead process; lock is free.")

    st.subheader("Doctor")
    docs = svc_system.doctor_rows(svc)
    if docs:
        st.table(
            [{"check": d.check, "status": d.status, "detail": d.detail} for d in docs]
        )

    st.subheader("Encoder probe")
    refresh_probe = st.button("Re-probe encoders", key="sys_reprobe_btn")
    try:
        probe = svc_system.encoder_probe(svc, refresh=refresh_probe)
        st.json(probe)
    except Exception as exc:
        show_service_error(exc, home=svc.home)

    st.subheader("Garbage collection (GC)")
    try:
        plan = svc_retention.gc_plan(svc)
        if plan.blocked_reason:
            st.warning(f"GC blocked: {plan.blocked_reason}")
        st.write(
            f"CAS orphans: {len(plan.cas_orphans)} · "
            f"Scratch files: {len(plan.scratch_files)} · "
            f"Export tmp dirs: {len(plan.export_tmp_dirs)} · "
            f"Reclaimable: {format_bytes(plan.total_bytes)}"
        )
        render_free_confirm_step(
            scope="sys_gc_run",
            button_label="Run GC",
            summary=(
                f"Delete {len(plan.cas_orphans)} CAS orphan(s), "
                f"{len(plan.scratch_files)} scratch file(s), and "
                f"{len(plan.export_tmp_dirs)} temp dir(s)."
            ),
            execute_fn=lambda ctx: svc_retention.gc_run(open_services(), ctx, dry_run=False),
            disabled=bool(plan.blocked_reason),
        )
    except Exception as exc:
        show_service_error(exc, home=svc.home)

    st.subheader("Configuration summary (read-only, redacted)")
    with st.expander("Effective settings"):
        st.json(svc_system.config_summary(svc))

    st.subheader("CLI-only operations")
    st.info(
        "The following calibration and paid setup tools stay CLI-only by design: "
        "`studio tts audition`, `studio media audition`, `studio media smoke`, "
        "`studio audio calibrate`, `studio library scan`, and `studio voice set`."
    )


if __name__ == "__main__":
    render()
