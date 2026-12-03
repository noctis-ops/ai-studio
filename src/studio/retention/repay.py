"""One-shot, cache-key-scoped repay authorizations for purged assets (§H6.2)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from studio.core.canonical import canonical_text
from studio.core.clock import Clock, format_ts
from studio.core.ids import Ids
from studio.db.connection import Database
from studio.domain.errors import EpisodeClosed, StudioError


@dataclass(frozen=True)
class PurgedFailureInfo:
    run_id: str
    episode_id: str | None
    stage: str
    subject: str
    stage_run_id: str
    sha: str
    kind: str
    cache_key: str
    estimated_repay_musd: int


def _check_episode_open(db: Database, episode_id: str | None) -> None:
    if not episode_id:
        return
    row = db.connect().execute(
        "SELECT status FROM episodes WHERE id = ?",
        (episode_id,),
    ).fetchone()
    if row is not None and str(row["status"]) in ("published", "archived"):
        raise EpisodeClosed(
            f"episode {episode_id} is {row['status']}; repay and resume are refused"
        )


def find_purged_failure(
    db: Database,
    *,
    run_id: str,
    stage: str,
    subject: str | None = None,
) -> PurgedFailureInfo:
    """Locate the purged-asset failure details for `(run_id, stage[, subject])`."""
    conn = db.connect()
    run_row = conn.execute(
        "SELECT id, episode_id, status FROM pipeline_runs WHERE id = ?",
        (run_id,),
    ).fetchone()
    if run_row is None:
        raise StudioError(f"unknown run {run_id}")
    episode_id = str(run_row["episode_id"]) if run_row["episode_id"] else None
    _check_episode_open(db, episode_id)

    params: list[Any] = [run_id, stage]
    sql = (
        "SELECT id, subject_id FROM stage_runs "
        "WHERE run_id = ? AND stage = ? AND status = 'failed'"
    )
    if subject is not None:
        sql += " AND subject_id = ?"
        params.append(subject)
    sql += " ORDER BY updated_at DESC, rowid DESC"
    sr_rows = conn.execute(sql, tuple(params)).fetchall()
    if not sr_rows:
        raise StudioError(
            f"no failed stage_run found for run {run_id}, stage {stage}"
            + (f", subject {subject}" if subject is not None else "")
        )

    for sr in sr_rows:
        sr_id = str(sr["id"])
        sr_subject = str(sr["subject_id"])
        events = conn.execute(
            "SELECT event, payload_json FROM audit_events "
            "WHERE event IN ('cache_hit_purged', 'stage_run_failed') "
            "ORDER BY rowid DESC LIMIT 200"
        ).fetchall()
        for ev in events:
            try:
                payload = json.loads(ev["payload_json"])
            except (json.JSONDecodeError, TypeError):
                continue
            if not isinstance(payload, dict):
                continue
            if payload.get("stage_run_id") != sr_id:
                continue
            if ev["event"] == "stage_run_failed" and payload.get("error_type") != "AssetPurged":
                continue
            cache_key = str(payload.get("cache_key") or "")
            if not cache_key:
                continue
            purged = payload.get("purged")
            fallback_sha = purged[0] if isinstance(purged, list) and purged else ""
            sha = str(payload.get("sha") or fallback_sha)
            kind = str(payload.get("kind") or "")
            est = int(payload.get("estimated_repay_musd") or 0)
            return PurgedFailureInfo(
                run_id=run_id,
                episode_id=episode_id,
                stage=stage,
                subject=str(payload.get("subject") or sr_subject),
                stage_run_id=sr_id,
                sha=sha,
                kind=kind,
                cache_key=cache_key,
                estimated_repay_musd=est,
            )

    raise StudioError(
        f"failed stage {stage} on run {run_id} has no recorded purged-asset cache hit"
    )


def record_repay_authorization(
    db: Database,
    clock: Clock,
    ids: Ids,
    *,
    cache_key: str,
    run_id: str | None = None,
    episode_id: str | None = None,
    stage: str = "",
    subject: str = "",
    sha: str = "",
    kind: str = "",
    estimated_repay_musd: int = 0,
    actor: str = "operator",
    idempotency_key: str | None = None,
) -> str:
    """Persist an unconsumed one-shot repay authorization in `operator_actions` and audit it."""
    if episode_id is None and run_id is not None:
        row = db.connect().execute(
            "SELECT episode_id FROM pipeline_runs WHERE id = ?",
            (run_id,),
        ).fetchone()
        if row is not None and row["episode_id"]:
            episode_id = str(row["episode_id"])
    _check_episode_open(db, episode_id)

    now = format_ts(clock.now())
    oa_id = ids.new()
    idem = idempotency_key or f"repay:{oa_id}"
    payload = {
        "run_id": run_id,
        "episode_id": episode_id,
        "stage": stage,
        "subject": subject,
        "sha": sha,
        "kind": kind,
        "cache_key": cache_key,
        "estimated_repay_musd": int(estimated_repay_musd),
    }
    result = {
        "authorized": True,
        "operator_action_id": oa_id,
        "cache_key": cache_key,
        "estimated_repay_musd": int(estimated_repay_musd),
    }
    with db.tx() as conn:
        existing = conn.execute(
            "SELECT id, status, result_json FROM operator_actions WHERE idempotency_key = ?",
            (idem,),
        ).fetchone()
        if existing is not None:
            return str(existing["id"])
        conn.execute(
            "INSERT INTO operator_actions("
            "id, idempotency_key, action, subject_kind, subject_id, "
            "payload_json, result_json, status, consumed_at, created_at, finished_at"
            ") VALUES (?, ?, 'authorize_repay', 'cache_key', ?, ?, ?, 'succeeded', NULL, ?, ?)",
            (
                oa_id,
                idem,
                cache_key,
                canonical_text(payload),
                canonical_text(result),
                now,
                now,
            ),
        )
        conn.execute(
            "INSERT INTO audit_events(id, ts, actor, entity, event, payload_json) "
            "VALUES (?, ?, ?, ?, 'repay_authorized', ?)",
            (
                ids.new(),
                now,
                actor,
                f"cache_key:{cache_key}",
                canonical_text({**payload, "operator_action_id": oa_id}),
            ),
        )
    return oa_id


def consume_repay_authorization(db: Database, clock: Clock, cache_key: str) -> str | None:
    """Atomically consume one unconsumed authorization matching `cache_key`, if present."""
    now = format_ts(clock.now())
    with db.tx(immediate=True) as conn:
        row = conn.execute(
            "UPDATE operator_actions SET consumed_at = ? "
            "WHERE id = ("
            "  SELECT id FROM operator_actions "
            "  WHERE action = 'authorize_repay' AND subject_kind = 'cache_key' "
            "    AND subject_id = ? AND status = 'succeeded' AND consumed_at IS NULL "
            "  ORDER BY created_at ASC, rowid ASC LIMIT 1"
            ") RETURNING id",
            (now, cache_key),
        ).fetchone()
    return str(row["id"]) if row is not None else None
