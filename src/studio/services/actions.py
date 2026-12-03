"""Idempotent, audited action execution wrapper (§E5, T-ACT-01..05)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from typing import Any

from studio.core.canonical import canonical_json
from studio.services.db import Services
from studio.services.dto import ActionContext, ActionResult, CostPreview
from studio.services.errors import (
    ConfirmationRequired,
    CostChanged,
    InDoubt,
    map_domain_error,
)
from studio.services.redact import redact_payload


def _insert_action(
    conn: sqlite3.Connection,
    *,
    oa_id: str,
    idempotency_key: str,
    action: str,
    subject_kind: str,
    subject_id: str,
    payload: dict[str, Any],
    now: str,
) -> None:
    conn.execute(
        "INSERT INTO operator_actions("
        "id, idempotency_key, action, subject_kind, subject_id, "
        "payload_json, result_json, status, consumed_at, created_at, finished_at"
        ") VALUES (?, ?, ?, ?, ?, ?, NULL, 'started', NULL, ?, NULL)",
        (
            oa_id,
            idempotency_key,
            action,
            subject_kind,
            subject_id,
            canonical_json(payload).decode("utf-8"),
            now,
        ),
    )


def execute_action(
    svc: Services,
    *,
    ctx: ActionContext,
    action: str,
    subject_kind: str,
    subject_id: str,
    preview: CostPreview | None = None,
    paid: bool = False,
    naturally_idempotent_free: bool = False,
    payload: dict[str, Any] | None = None,
    fn: Callable[[], dict[str, Any]],
) -> ActionResult:
    """Execute an operator command with idempotency, token/phrase verification, and audit."""
    if not ctx.idempotency_key or not ctx.idempotency_key.strip():
        raise ConfirmationRequired("idempotency_key is required")

    with svc.read.connect() as rconn:
        existing = rconn.execute(
            "SELECT id, status, result_json FROM operator_actions WHERE idempotency_key = ?",
            (ctx.idempotency_key,),
        ).fetchone()

    if existing is not None:
        status = str(existing["status"])
        if status == "succeeded":
            stored = json.loads(str(existing["result_json"] or "{}"))
            return ActionResult(
                action=action,
                subject_kind=subject_kind,
                subject_id=subject_id,
                status="succeeded",
                replayed=True,
                operator_action_id=str(existing["id"]),
                data=stored if isinstance(stored, dict) else {},
            )
        if status == "started":
            if paid or not naturally_idempotent_free:
                raise InDoubt(
                    f"action {action!r} with key {ctx.idempotency_key!r} is already started "
                    "and has not finished; inspect state before retrying",
                    remediation=(
                        "Refresh the page and verify whether the operation completed "
                        "before issuing a new action."
                    ),
                )
        # If previous attempt failed or is a naturally idempotent free action in-flight,
        # require a fresh key unless naturally_idempotent_free.
        if status == "failed" and not naturally_idempotent_free:
            raise InDoubt(
                f"action {action!r} with key {ctx.idempotency_key!r} previously failed; "
                "use a fresh confirmation to retry",
                remediation="Re-open the confirmation dialog to generate a fresh idempotency key.",
            )

    if preview is not None:
        if ctx.confirm_token != preview.confirm_token:
            raise CostChanged(
                "preview cost or snapshot changed before confirmation",
                remediation="Review the updated preview and confirm again.",
            )
        if preview.requires_typed_confirm:
            expected_phrase = (preview.typed_phrase or "").strip()
            actual_phrase = (ctx.typed_confirmation or "").strip()
            if not expected_phrase or actual_phrase != expected_phrase:
                raise ConfirmationRequired(
                    f"typed confirmation required: {expected_phrase!r}",
                    remediation=f"Type {expected_phrase!r} exactly to confirm this action.",
                )

    now = svc.clock.now_iso()
    oa_id = svc.ids.new()
    safe_payload = redact_payload(dict(payload or {}), home=svc.home)
    with svc.write.connect() as conn:
        if existing is not None and naturally_idempotent_free:
            conn.execute("DELETE FROM operator_actions WHERE id = ?", (str(existing["id"]),))
        _insert_action(
            conn,
            oa_id=oa_id,
            idempotency_key=ctx.idempotency_key,
            action=action,
            subject_kind=subject_kind,
            subject_id=subject_id,
            payload=safe_payload,
            now=now,
        )

    try:
        result_data = fn()
    except Exception as exc:
        finished = svc.clock.now_iso()
        err = map_domain_error(exc)
        err_payload = redact_payload({"error": err.message, "code": err.code}, home=svc.home)
        with svc.write.connect() as conn:
            conn.execute(
                "UPDATE operator_actions SET status = 'failed', result_json = ?, finished_at = ? "
                "WHERE id = ?",
                (canonical_json(err_payload).decode("utf-8"), finished, oa_id),
            )
        raise err from exc

    finished = svc.clock.now_iso()
    safe_result = redact_payload(dict(result_data or {}), home=svc.home)
    with svc.write.connect() as conn:
        conn.execute(
            "UPDATE operator_actions SET status = 'succeeded', result_json = ?, finished_at = ? "
            "WHERE id = ?",
            (canonical_json(safe_result).decode("utf-8"), finished, oa_id),
        )
    svc.write.repos.audit.append(
        actor=ctx.actor,
        entity=f"{subject_kind}:{subject_id}",
        event=f"ui_{action}",
        payload=redact_payload(
            {
                "action": action,
                "subject_kind": subject_kind,
                "subject_id": subject_id,
                "operator_action_id": oa_id,
                **safe_payload,
            },
            home=svc.home,
        ),
    )
    return ActionResult(
        action=action,
        subject_kind=subject_kind,
        subject_id=subject_id,
        status="succeeded",
        replayed=False,
        operator_action_id=oa_id,
        data=safe_result,
    )
