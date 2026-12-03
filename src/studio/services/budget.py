"""Budget, ledger, potential_orphans, and kill-switch services (§H, §I)."""

from __future__ import annotations

from typing import Any

from studio.core.budget import LedgerService
from studio.domain.enums import GLOBAL_SCOPE_REF, BudgetScope
from studio.domain.money import usd_to_musd
from studio.services.actions import execute_action
from studio.services.db import Services
from studio.services.dto import (
    ActionContext,
    ActionResult,
    BudgetView,
    CostPreview,
    LedgerEntryView,
    make_confirm_token,
)
from studio.services.errors import ConfirmationRequired, PolicyRefused
from studio.services.redact import redact_text


def _held_musd(conn: Any, scope: str, scope_ref: str) -> int:
    row = conn.execute(
        """
        SELECT COALESCE(SUM(
            CASE
                WHEN entry_type = 'reserve' THEN amount_musd
                WHEN entry_type = 'settle'  THEN amount_musd
                WHEN entry_type = 'adjust'  THEN amount_musd
                WHEN entry_type = 'release' THEN -amount_musd
                ELSE 0
            END
        ), 0) AS held
        FROM cost_ledger
        WHERE scope = ? AND scope_ref = ?
        """,
        (scope, scope_ref),
    ).fetchone()
    return max(0, int(row["held"]) if row is not None else 0)


def _cap_and_ks(
    conn: Any, scope: str, scope_ref: str, default_musd: int | None
) -> tuple[int | None, bool]:
    row = conn.execute(
        "SELECT cap_musd, kill_switch_tripped FROM budgets WHERE scope = ? AND scope_ref = ?",
        (scope, scope_ref),
    ).fetchone()
    if row is None:
        return default_musd, False
    cap = int(row["cap_musd"]) if row["cap_musd"] is not None else default_musd
    return cap, bool(row["kill_switch_tripped"])


def budget_view(svc: Services, *, episode_id: str | None = None) -> BudgetView:
    """Return current budget summary with integer micro-USD fields (T-SVC-03)."""
    settings = svc.settings
    month_ref = svc.clock.month_tag()
    ep_default = usd_to_musd(str(settings.budgets.default_episode_cap_usd))
    month_default = usd_to_musd(str(settings.budgets.monthly_cap_usd))
    global_default = (
        usd_to_musd(str(settings.budgets.global_cap_usd))
        if settings.budgets.global_cap_usd is not None
        else None
    )

    with svc.read.connect() as conn:
        ep_spent = _held_musd(conn, BudgetScope.EPISODE.value, episode_id) if episode_id else 0
        ep_cap, ep_ks = (
            _cap_and_ks(conn, BudgetScope.EPISODE.value, episode_id, ep_default)
            if episode_id
            else (None, False)
        )
        ep_rem = None if ep_cap is None else max(ep_cap - ep_spent, 0)

        m_spent = _held_musd(conn, BudgetScope.MONTH.value, month_ref)
        m_cap, m_ks = _cap_and_ks(conn, BudgetScope.MONTH.value, month_ref, month_default)
        m_rem = None if m_cap is None else max(m_cap - m_spent, 0)

        g_spent = _held_musd(conn, BudgetScope.GLOBAL.value, GLOBAL_SCOPE_REF)
        g_cap, g_ks = _cap_and_ks(conn, BudgetScope.GLOBAL.value, GLOBAL_SCOPE_REF, global_default)

        any_ks = bool(
            conn.execute("SELECT 1 FROM budgets WHERE kill_switch_tripped = 1 LIMIT 1").fetchone()
        )
        model_rows = conn.execute(
            "SELECT model_key, COALESCE(SUM(actual_cost_musd), 0) AS total_musd "
            "FROM provider_calls "
            + ("WHERE episode_id = ? " if episode_id else "")
            + "GROUP BY model_key ORDER BY total_musd DESC, model_key",
            ((episode_id,) if episode_id else ()),
        ).fetchall()
        by_model = {str(r["model_key"]): int(r["total_musd"]) for r in model_rows}

    return BudgetView(
        episode_id=episode_id,
        episode_spent_musd=ep_spent,
        episode_cap_musd=ep_cap,
        episode_remaining_musd=ep_rem,
        month_ref=month_ref,
        month_spent_musd=m_spent,
        month_cap_musd=m_cap,
        month_remaining_musd=m_rem,
        global_spent_musd=g_spent,
        global_cap_musd=g_cap,
        kill_switch_tripped=ep_ks or m_ks or g_ks or any_ks,
        by_model=by_model,
    )


def all_budget_rows(svc: Services) -> list[dict[str, Any]]:
    """Return every budget row matching `studio budget status`."""
    with svc.read.connect() as conn:
        rows = conn.execute(
            "SELECT scope, scope_ref, cap_musd, kill_switch_tripped "
            "FROM budgets ORDER BY scope, scope_ref"
        ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            scope = str(row["scope"])
            ref = str(row["scope_ref"])
            held = _held_musd(conn, scope, ref)
            cap = int(row["cap_musd"]) if row["cap_musd"] is not None else None
            out.append(
                {
                    "scope": scope,
                    "scope_ref": ref,
                    "cap_musd": cap,
                    "held_musd": held,
                    "kill_switch_tripped": bool(row["kill_switch_tripped"]),
                }
            )
        return out


def by_model(svc: Services, *, episode_id: str | None = None) -> list[dict[str, Any]]:
    with svc.read.connect() as conn:
        rows = conn.execute(
            "SELECT capability, model_key, COUNT(*) AS calls, "
            "COALESCE(SUM(actual_cost_musd), 0) AS spent_musd, "
            "COALESCE(SUM(est_cost_musd), 0) AS est_musd "
            "FROM provider_calls "
            + ("WHERE episode_id = ? " if episode_id else "")
            + "GROUP BY capability, model_key ORDER BY spent_musd DESC, capability, model_key",
            ((episode_id,) if episode_id else ()),
        ).fetchall()
    return [
        {
            "capability": str(r["capability"]),
            "model_key": str(r["model_key"]),
            "calls": int(r["calls"]),
            "spent_musd": int(r["spent_musd"]),
            "est_musd": int(r["est_musd"]),
        }
        for r in rows
    ]


def ledger(
    svc: Services,
    *,
    page: int = 1,
    page_size: int | None = None,
    episode_id: str | None = None,
) -> tuple[list[LedgerEntryView], int]:
    default_size = int(getattr(getattr(svc.settings, "ui", None), "table_page_size", 50))
    size = page_size if page_size is not None else default_size
    offset = max(0, (max(1, page) - 1) * size)
    with svc.read.connect() as conn:
        if episode_id:
            total = int(
                conn.execute(
                    "SELECT COUNT(*) FROM provider_calls WHERE episode_id = ?",
                    (episode_id,),
                ).fetchone()[0]
            )
            rows = conn.execute(
                "SELECT id, created_at, capability, model_key, status, "
                "actual_cost_musd, est_cost_musd, episode_id, error_class, error_message "
                "FROM provider_calls WHERE episode_id = ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                (episode_id, size, offset),
            ).fetchall()
        else:
            total = int(conn.execute("SELECT COUNT(*) FROM provider_calls").fetchone()[0])
            rows = conn.execute(
                "SELECT id, created_at, capability, model_key, status, "
                "actual_cost_musd, est_cost_musd, episode_id, error_class, error_message "
                "FROM provider_calls "
                "ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                (size, offset),
            ).fetchall()
    entries = []
    for r in rows:
        actual = r["actual_cost_musd"]
        raw_cost = actual if actual is not None else r["est_cost_musd"]
        raw_err = r["error_message"] or r["error_class"]
        err_cls = redact_text(str(raw_err), home=svc.home) if raw_err else None
        entries.append(
            LedgerEntryView(
                id=str(r["id"]),
                ts=str(r["created_at"]),
                capability=str(r["capability"]),
                model_key=str(r["model_key"]),
                status=str(r["status"]),
                cache_hit=False,
                cost_musd=int(raw_cost or 0),
                episode_id=str(r["episode_id"]) if r["episode_id"] else None,
                error_class=err_cls,
                potential_orphan=str(r["status"]) in ("reserved", "submitted"),
            )
        )
    return entries, total


def potential_orphans(svc: Services) -> list[LedgerEntryView]:
    with svc.read.connect() as conn:
        rows = conn.execute(
            "SELECT id, created_at, capability, model_key, status, "
            "actual_cost_musd, est_cost_musd, episode_id, error_class, error_message "
            "FROM provider_calls WHERE status IN ('reserved', 'submitted') "
            "ORDER BY created_at DESC, rowid DESC"
        ).fetchall()
    out: list[LedgerEntryView] = []
    for r in rows:
        actual = r["actual_cost_musd"]
        raw_cost = actual if actual is not None else r["est_cost_musd"]
        raw_err = r["error_message"] or r["error_class"]
        err_cls = redact_text(str(raw_err), home=svc.home) if raw_err else None
        out.append(
            LedgerEntryView(
                id=str(r["id"]),
                ts=str(r["created_at"]),
                capability=str(r["capability"]),
                model_key=str(r["model_key"]),
                status=str(r["status"]),
                cache_hit=False,
                cost_musd=int(raw_cost or 0),
                episode_id=str(r["episode_id"]) if r["episode_id"] else None,
                error_class=err_cls,
                potential_orphan=True,
            )
        )
    return out


def killswitch_status(svc: Services) -> list[dict[str, Any]]:
    return [row for row in all_budget_rows(svc) if row["kill_switch_tripped"]]


def killswitch_trip(
    svc: Services,
    ctx: ActionContext,
    *,
    scope: str,
    ref: str,
    reason: str = "operator tripped kill switch",
) -> ActionResult:
    try:
        scope_enum = BudgetScope(scope.strip().lower())
    except ValueError as exc:
        raise PolicyRefused(f"unknown scope {scope!r}") from exc

    def _run() -> dict[str, Any]:
        svc.write.repos.budgets.ensure(scope_enum.value, ref, None)
        svc.write.repos.budgets.trip(scope_enum.value, ref)
        return {"scope": scope_enum.value, "ref": ref, "tripped": True}

    return execute_action(
        svc,
        ctx=ctx,
        action="killswitch_trip",
        subject_kind="budget",
        subject_id=f"{scope_enum.value}:{ref}",
        naturally_idempotent_free=True,
        payload={"scope": scope_enum.value, "ref": ref, "reason": reason},
        fn=_run,
    )


def killswitch_reset_preview(
    svc: Services, *, scope: str, ref: str, cap_usd: float | None = None
) -> CostPreview:
    try:
        scope_enum = BudgetScope(scope.strip().lower())
    except ValueError as exc:
        raise PolicyRefused(f"unknown scope {scope!r}") from exc
    cap_musd = usd_to_musd(str(cap_usd)) if cap_usd is not None else None
    est = cap_musd or 0
    token = make_confirm_token(
        action="killswitch_reset",
        subject_kind="budget",
        subject_id=f"{scope_enum.value}:{ref}",
        estimate_musd=est,
    )
    return CostPreview(
        action="killswitch_reset",
        subject_kind="budget",
        subject_id=f"{scope_enum.value}:{ref}",
        estimate_musd=est,
        confirm_token=token,
        requires_typed_confirm=True,
        typed_phrase=f"reset {scope_enum.value} {ref}",
        details={"scope": scope_enum.value, "ref": ref, "cap_musd": cap_musd},
    )


def killswitch_reset(
    svc: Services,
    ctx: ActionContext,
    *,
    scope: str,
    ref: str,
    cap_usd: float | None = None,
) -> ActionResult:
    preview = killswitch_reset_preview(svc, scope=scope, ref=ref, cap_usd=cap_usd)
    if ctx.confirm_token is not None and ctx.confirm_token != preview.confirm_token:
        raise ConfirmationRequired("confirm token mismatch")
    cap_musd = usd_to_musd(str(cap_usd)) if cap_usd is not None else None

    def _run() -> dict[str, Any]:
        ledger_svc = LedgerService(svc.write.db, svc.clock, svc.settings, svc.ids)
        ledger_svc.reset_kill_switch(str(preview.details["scope"]), ref, cap_musd)
        return {"scope": preview.details["scope"], "ref": ref, "cap_musd": cap_musd}

    return execute_action(
        svc,
        ctx=ctx,
        action="killswitch_reset",
        subject_kind="budget",
        subject_id=preview.subject_id,
        preview=preview if ctx.confirm_token is not None else None,
        naturally_idempotent_free=True,
        payload={"scope": preview.details["scope"], "ref": ref, "cap_musd": cap_musd},
        fn=_run,
    )
