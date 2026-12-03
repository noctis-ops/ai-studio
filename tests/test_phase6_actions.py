"""Stage B action idempotency, token, snapshot, and threshold tests: T-ACT-01..05."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from conftest import PAID_MOCK_PRICES, make_home

from studio.core.clock import FakeClock
from studio.db import Database, migrate
from studio.services import Services, gates, shots
from studio.services.actions import ActionContext, execute_action
from studio.services.errors import (
    ConfirmationRequired,
    CostChanged,
    InDoubt,
    StaleSnapshot,
)


class _Ids:
    def __init__(self) -> None:
        self._n = 0

    def new(self) -> str:
        self._n += 1
        return f"act-{self._n:06d}"


def _setup(tmp_path: Path, name: str = "act") -> Services:
    home = make_home(tmp_path, registry_overrides=PAID_MOCK_PRICES, filename=name)
    os.environ["STUDIO_HOME"] = str(home)
    db = Database(home / "data" / "studio.db")
    migrate(db)
    svc = Services(home, clock=FakeClock(), ids=_Ids())
    with svc.write.connect() as conn:
        ts = "2026-01-01T00:00:00.000Z"
        conn.execute(
            "INSERT INTO series(id, name, slug, created_at) VALUES ('ser-1', 'S', 's', ?)",
            (ts,),
        )
        conn.execute(
            "INSERT INTO episodes(id, series_id, title, concept, status, languages_json, "
            "aspects_json, created_at) VALUES ('ep-1', 'ser-1', 'Ep', 'c', 'awaiting_approval', "
            "'[\"ar\"]', '[\"9:16\"]', ?)",
            (ts,),
        )
        conn.execute(
            "INSERT INTO tracks(id, episode_id, aspect, created_at) "
            "VALUES ('trk-1', 'ep-1', '9:16', ?)",
            (ts,),
        )
        conn.execute(
            "INSERT INTO shots(id, track_id, shot_no, prompt, created_at, clip_duration_ms, "
            "speed_factor, hold_frames, timing_status) "
            "VALUES ('sht-1', 'trk-1', 1, 'lighthouse', ?, 5000, 1.0, 0, 'locked')",
            (ts,),
        )
        conn.execute(
            "INSERT INTO pipeline_runs(id, episode_id, profile, status, auto_approve, "
            "config_snapshot_json, created_at, updated_at) "
            "VALUES ('run-1', 'ep-1', 'sandbox', 'awaiting_approval', 0, '{}', ?, ?)",
            (ts, ts),
        )
        conn.execute(
            "INSERT INTO stage_runs(id, run_id, stage, subject_scope, subject_id, lineage_json, "
            "status, input_hash, output_json, created_at, updated_at) "
            "VALUES ('sr-1', 'run-1', 's9_animatic', 'episode', 'ep-1', '[]', 'succeeded', "
            "'ih', '{}', ?, ?)",
            (ts, ts),
        )
        conn.execute(
            "INSERT INTO approval_gates(id, run_id, gate, stage, scope, subject_id, round, "
            "status, snapshot_hash, note, created_at, decided_at) "
            "VALUES ('gat-1', 'run-1', 'G2_KEYFRAMES', 's9_animatic', 'episode', 'ep-1', 1, "
            "'pending', 'snap-live-1', NULL, ?, NULL)",
            (ts,),
        )
        conn.commit()
    return svc


def test_act_01_idempotent_replay(tmp_path):
    """T-ACT-01: re-submitting the same idempotency_key replays stored result without re-running."""
    svc = _setup(tmp_path, "act01")
    executions = 0

    def _op() -> dict[str, int]:
        nonlocal executions
        executions += 1
        return {"count": executions}

    ctx = ActionContext(actor="op", idempotency_key="idem-001")
    first = execute_action(
        svc,
        ctx=ctx,
        action="test_op",
        subject_kind="episode",
        subject_id="ep-1",
        fn=_op,
    )
    second = execute_action(
        svc,
        ctx=ctx,
        action="test_op",
        subject_kind="episode",
        subject_id="ep-1",
        fn=_op,
    )
    assert first.replayed is False
    assert second.replayed is True
    assert first.data == {"count": 1}
    assert second.data == {"count": 1}
    assert executions == 1


def test_act_02_in_doubt_paid_action_never_auto_reruns(tmp_path):
    """T-ACT-02: a paid action stuck in status='started' raises InDoubt and never re-runs."""
    svc = _setup(tmp_path, "act02")
    with svc.write.connect() as conn:
        conn.execute(
            "INSERT INTO operator_actions(id, idempotency_key, action, subject_kind, subject_id, "
            "payload_json, result_json, status, consumed_at, created_at, finished_at) "
            "VALUES ('oa-1', 'idem-stuck', 'shot_regenerate', 'shots', 'sht-1', '{}', NULL, "
            "'started', NULL, '2026-01-01T00:00:00Z', NULL)"
        )
        conn.commit()

    called = False

    def _paid() -> dict[str, str]:  # pragma: no cover - must never run
        nonlocal called
        called = True
        return {"ok": "yes"}

    with pytest.raises(InDoubt):
        execute_action(
            svc,
            ctx=ActionContext(actor="op", idempotency_key="idem-stuck"),
            action="shot_regenerate",
            subject_kind="shots",
            subject_id="sht-1",
            paid=True,
            fn=_paid,
        )
    assert called is False


def test_act_03_confirm_token_mismatch_raises_cost_changed(tmp_path):
    """T-ACT-03: submitting a stale/mismatched confirm_token fails with CostChanged."""
    svc = _setup(tmp_path, "act03")
    prev = shots.regenerate_preview(svc, run_id="run-1", shot_ids=["sht-1"], kind="keyframe")
    with pytest.raises(CostChanged):
        shots.regenerate(
            svc,
            ActionContext(
                actor="op",
                idempotency_key="idem-mismatch",
                confirm_token="wrong-token-value",  # noqa: S106
                typed_confirmation=prev.typed_phrase,
            ),
            run_id="run-1",
            shot_ids=["sht-1"],
            kind="keyframe",
            preview=prev,
        )


def test_act_04_stale_snapshot_refused_on_approve_and_reject(tmp_path):
    """T-ACT-04: stale snapshot_hash_shown raises StaleSnapshot on both approve and reject."""
    svc = _setup(tmp_path, "act04")

    with pytest.raises(StaleSnapshot):
        gates.approve_gate(
            svc,
            ActionContext(actor="op", idempotency_key="idem-app-stale"),
            gate_id="gat-1",
            snapshot_hash_shown="stale-hash",
            note="ok",
        )

    with pytest.raises(StaleSnapshot):
        gates.reject_gate(
            svc,
            ActionContext(actor="op", idempotency_key="idem-rej-stale"),
            gate_id="gat-1",
            snapshot_hash_shown="stale-hash",
            shot_ids=["sht-1"],
            note="fix",
        )


def test_act_05_typed_confirmation_above_threshold_enforced(tmp_path):
    """T-ACT-05: estimates above ui.typed_confirm_above_usd require exact typed phrase."""
    svc = _setup(tmp_path, "act05")
    # Set threshold to $0.00 so any positive estimate requires typed confirmation
    svc.config.settings.ui.typed_confirm_above_usd = 0.0
    prev = shots.regenerate_preview(svc, run_id="run-1", shot_ids=["sht-1"], kind="keyframe")
    assert prev.estimate_musd > 0
    assert prev.requires_typed_confirm is True
    assert prev.typed_phrase

    with pytest.raises(ConfirmationRequired):
        shots.regenerate(
            svc,
            ActionContext(
                actor="op",
                idempotency_key="idem-no-phrase",
                confirm_token=prev.confirm_token,
                typed_confirmation="wrong phrase",
            ),
            run_id="run-1",
            shot_ids=["sht-1"],
            kind="keyframe",
            preview=prev,
        )

    res = shots.regenerate(
        svc,
        ActionContext(
            actor="op",
            idempotency_key="idem-with-phrase",
            confirm_token=prev.confirm_token,
            typed_confirmation=prev.typed_phrase,
        ),
        run_id="run-1",
        shot_ids=["sht-1"],
        kind="keyframe",
        preview=prev,
    )
    assert res.status == "succeeded"
