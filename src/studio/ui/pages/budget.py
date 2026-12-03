"""Budget page: caps, by-model breakdown, ledger, orphans, kill-switch (§I, T-UI-03)."""

from __future__ import annotations

import streamlit as st

from studio.services import budget as svc_budget
from studio.services import runs as svc_runs
from studio.ui.confirm import render_free_confirm_step
from studio.ui.format import format_ts_short, format_usd, format_usd_exact
from studio.ui.rtl import inject_rtl_css_once
from studio.ui.state import open_services
from studio.ui.theme import inject_theme_once, render_status_badge


def render() -> None:
    """Render the Budget & Ledger page."""
    inject_theme_once()
    inject_rtl_css_once()
    st.title("Budget & Ledger")

    svc = open_services()
    runs = svc_runs.list_runs(svc, limit=100)
    ep_options: list[tuple[str | None, str]] = [(None, "All episodes (workspace)")]
    seen_eps: set[str] = set()
    for r in runs:
        if r.episode_id not in seen_eps:
            seen_eps.add(r.episode_id)
            ep_options.append((r.episode_id, f"{r.episode_id} — {r.episode_title[:40]}"))

    selected_ep = st.selectbox(
        "Episode scope",
        options=[e[0] for e in ep_options],
        format_func=lambda eid: dict(ep_options).get(eid, str(eid)),
        key="budget_episode_filter",
    )

    bview = svc_budget.budget_view(svc, episode_id=selected_ep)
    if bview.kill_switch_tripped:
        render_status_badge("Kill-switch: ACTIVE", tone="error")
    else:
        render_status_badge("Kill-switch: clear", tone="ok")

    c1, c2, c3 = st.columns(3)
    with c1:
        m_cap = (
            format_usd(bview.month_cap_musd)
            if bview.month_cap_musd is not None
            else "uncapped"
        )
        m_rem = (
            format_usd(bview.month_remaining_musd)
            if bview.month_remaining_musd is not None
            else "uncapped"
        )
        st.metric(
            f"Monthly ({bview.month_ref})",
            f"{format_usd_exact(bview.month_spent_musd)} / {m_cap}",
            delta=f"Remaining: {m_rem}",
        )
    with c2:
        e_cap = (
            format_usd(bview.episode_cap_musd)
            if bview.episode_cap_musd is not None
            else "uncapped"
        )
        e_rem = (
            format_usd(bview.episode_remaining_musd)
            if bview.episode_remaining_musd is not None
            else "uncapped"
        )
        st.metric(
            "Episode",
            f"{format_usd_exact(bview.episode_spent_musd)} / {e_cap}",
            delta=f"Remaining: {e_rem}",
        )
    with c3:
        g_cap = (
            format_usd(bview.global_cap_musd)
            if bview.global_cap_musd is not None
            else "uncapped"
        )
        st.metric(
            "Global",
            f"{format_usd_exact(bview.global_spent_musd)} / {g_cap}",
        )

    st.subheader("Kill-switch controls")
    ks_rows = svc_budget.killswitch_status(svc)
    if ks_rows:
        st.table(ks_rows)

    col_trip, col_reset = st.columns(2)
    with col_trip:
        reason = st.text_input("Trip reason", value="operator_halt", key="ks_trip_reason")
        render_free_confirm_step(
            scope="ks_trip_global",
            button_label="Trip global kill-switch",
            summary="Immediately halt all new provider reservations globally.",
            execute_fn=lambda ctx: svc_budget.killswitch_trip(
                open_services(), ctx, scope="global", ref="global", reason=reason
            ),
        )
    with col_reset:
        render_free_confirm_step(
            scope="ks_reset_global",
            button_label="Reset global kill-switch",
            summary="Clear the global kill-switch and allow future provider reservations.",
            typed_phrase="reset global global",
            execute_fn=lambda ctx: svc_budget.killswitch_reset(
                open_services(), ctx, scope="global", ref="global"
            ),
            disabled=not bview.kill_switch_tripped,
        )

    orphans = svc_budget.potential_orphans(svc)
    st.subheader(f"Potential orphans ({len(orphans)})")
    if orphans:
        st.error("possible double charge, check the provider dashboard")
        st.table(
            [
                {
                    "id": o.id,
                    "ts": format_ts_short(o.ts),
                    "capability": o.capability,
                    "model_key": o.model_key,
                    "status": o.status,
                    "cost": format_usd_exact(o.cost_musd),
                    "episode_id": o.episode_id or "-",
                }
                for o in orphans
            ]
        )
    else:
        st.caption("No potential orphan calls recorded.")

    st.subheader("Spend by model")
    model_rows = svc_budget.by_model(svc, episode_id=selected_ep)
    if model_rows:
        st.table(
            [
                {
                    "capability": r["capability"],
                    "model_key": r["model_key"],
                    "calls": r["calls"],
                    "spent": format_usd_exact(int(r["spent_musd"])),
                }
                for r in model_rows
            ]
        )
    else:
        st.caption("No model spend recorded.")

    st.subheader("Provider calls ledger")
    page_size = int(getattr(svc.settings.ui, "table_page_size", 50))
    page = int(st.number_input("Page", min_value=1, value=1, step=1, key="ledger_page"))
    entries, total = svc_budget.ledger(
        svc, episode_id=selected_ep, page=page, page_size=page_size
    )
    st.caption(f"Showing {len(entries)} of {total} provider call(s).")
    if entries:
        st.table(
            [
                {
                    "id": e.id,
                    "ts": format_ts_short(e.ts),
                    "capability": e.capability,
                    "model": e.model_key,
                    "status": e.status,
                    "cache_hit": "yes" if e.cache_hit else "no",
                    "cost": format_usd_exact(e.cost_musd),
                    "episode": e.episode_id or "-",
                    "error": e.error_class or "-",
                }
                for e in entries
            ]
        )


if __name__ == "__main__":
    render()
