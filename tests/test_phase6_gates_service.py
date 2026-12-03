"""Stage B gate & shot service tests: T-UIG-01..05."""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path

import pytest
from conftest import CONFIGS_SRC
from media_env import (
    CHAR_PRIMARY,
    CHAR_SECOND,
    add_music_and_scene,
    approve_parked,
    build_env,
    drain,
    pending_gates,
    preseed_approved_sheet,
    provider_calls,
)

from studio.core.clock import FakeClock
from studio.core.locks import worker_lock_paths
from studio.db import Database, migrate
from studio.pipeline.panel import keyframe_reject_cost
from studio.services import Services, gates, system
from studio.services.actions import ActionContext
from studio.services.errors import PolicyRefused


class _Ids:
    def __init__(self) -> None:
        self._n = 0

    def new(self) -> str:
        self._n += 1
        return f"uig-{self._n:06d}"


def _setup_minimal(tmp_path: Path, name: str, *, profile: str = "final") -> Services:
    home = tmp_path / name
    home.mkdir(parents=True, exist_ok=True)
    shutil.copytree(CONFIGS_SRC, home / "configs")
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
            "INSERT INTO deliverables(id, track_id, language, channel_id, created_at) "
            "VALUES ('del-1', 'trk-1', 'ar', 'short_ar_tall', ?)",
            (ts,),
        )
        conn.execute(
            "INSERT INTO pipeline_runs(id, episode_id, profile, status, auto_approve, "
            "config_snapshot_json, created_at, updated_at) "
            "VALUES ('run-1', 'ep-1', ?, 'awaiting_approval', 0, '{}', ?, ?)",
            (profile, ts, ts),
        )
        conn.execute(
            "INSERT INTO stage_runs(id, run_id, stage, subject_scope, subject_id, lineage_json, "
            "status, input_hash, output_json, created_at, updated_at) "
            "VALUES ('sr-meta', 'run-1', 'metadata_safety', 'episode', 'ep-1', '[]', 'succeeded', "
            "'ih', '{}', ?, ?)",
            (ts, ts),
        )
        conn.execute(
            "INSERT INTO stage_runs(id, run_id, stage, subject_scope, subject_id, lineage_json, "
            "status, input_hash, output_json, created_at, updated_at) "
            "VALUES ('sr-12', 'run-1', 's12_render_qc', 'deliverable', 'del-1', '[]', 'succeeded', "
            "'ih12', '{}', ?, ?)",
            (ts, ts),
        )
        conn.execute(
            "INSERT INTO approval_gates(id, run_id, gate, stage, scope, subject_id, round, "
            "status, snapshot_hash, note, created_at, decided_at) "
            "VALUES ('gat-bad-g3', 'run-1', 'G3_FINAL_CUT', 'metadata_safety', 'episode', "
            "'ep-1', 1, 'pending', 'snap-bad', NULL, ?, NULL)",
            (ts,),
        )
        conn.execute(
            "INSERT INTO approval_gates(id, run_id, gate, stage, scope, subject_id, round, "
            "status, snapshot_hash, note, created_at, decided_at) "
            "VALUES ('gat-g3', 'run-1', 'G3_FINAL_CUT', 's12_render_qc', 'deliverable', "
            "'del-1', 1, 'pending', 'snap-g3', NULL, ?, NULL)",
            (ts,),
        )
        conn.commit()
    return svc


def test_uig_01_and_03_gate_approve_and_reject_shots(tmp_path, monkeypatch):
    """T-UIG-01 & T-UIG-03: approve via service releases S10 (zero video calls before G2);
    rejecting shots 3 and 7 matches CLI cost and re-pays only those shots."""

    async def _run():
        env = build_env(tmp_path, monkeypatch, filename="uig01")
        preseed_approved_sheet(
            env,
            tmp_path,
            character_id=CHAR_PRIMARY,
            role="ref_full",
            name="c1",
            variant="testsrc2",
        )
        preseed_approved_sheet(
            env,
            tmp_path,
            character_id=CHAR_SECOND,
            role="ref_full",
            name="c2",
            variant="smptebars",
        )
        # First drain runs S1/S2/S3 and parks at G1_SCRIPT
        await drain(env)
        existing_shots = sorted(
            env.repos.content.list_shots(env.seeded.episode_id),
            key=lambda s: s.shot_no,
        )
        if len(existing_shots) < 7:
            track_id = existing_shots[0].track_id
            delivs = env.repos.content.list_deliverables(env.seeded.episode_id)
            for no in range(len(existing_shots) + 1, 8):
                new_shot = env.repos.content.create_shot(
                    track_id=track_id,
                    shot_no=no,
                    prompt=f"{CHAR_PRIMARY} stands by the lantern ({no})",
                )
                for deliv in delivs:
                    env.repos.content.upsert_narration_line(
                        deliverable_id=deliv.id,
                        shot_id=new_shot.id,
                        line_no=no,
                        text=f"سطر {no}",
                        asset_sha256=None,
                        duration_ms=None,
                    )
        approve_parked(env, "G1_SCRIPT", note="script approved")
        await drain(env)
        add_music_and_scene(env)
        approve_parked(env, "G1_SCRIPT", note="metadata approved")
        await drain(env)
        assert pending_gates(env, "G0_CHARACTERS") == []
        # Before G2 approval: S10 has made zero video calls
        assert provider_calls(env, capability="image_to_video") == []

        g2_rows = pending_gates(env, "G2_KEYFRAMES")
        assert g2_rows
        g2_id = str(g2_rows[0]["id"])
        svc = Services(env.home, clock=env.clock, ids=_Ids())
        g2 = gates.get_gate(svc, g2_id)
        all_shots = sorted(
            env.repos.content.list_shots(env.seeded.episode_id),
            key=lambda s: s.shot_no,
        )
        assert len(all_shots) >= 7
        target_shots = [all_shots[2].id, all_shots[6].id]  # shots 3 and 7

        # T-UIG-03: cost preview matches CLI keyframe_reject_cost
        cli_est = keyframe_reject_cost(
            env.worker.engine.context_for(env.run_row.id), target_shots
        )
        prev = gates.decision_preview(
            svc, gate_id=g2.id, decision="reject", shot_ids=target_shots
        )
        assert prev.estimate_musd == int(cli_est["with_retries_musd"])

        # Reject only shots 3 and 7 via service
        before_img_calls = len(provider_calls(env, capability="image_reference_generate"))
        rej_res = gates.reject_gate(
            svc,
            ActionContext(
                actor="op",
                idempotency_key="uig-rej-3-7",
                confirm_token=prev.confirm_token,
                typed_confirmation=prev.typed_phrase,
            ),
            gate_id=g2.id,
            snapshot_hash_shown=g2.snapshot_hash,
            note="fix shots 3 and 7",
            shot_ids=target_shots,
            preview=prev,
        )
        assert rej_res.status == "succeeded"
        await drain(env)
        after_img_calls = len(provider_calls(env, capability="image_reference_generate"))
        # Only shots 3 and 7 re-ran keyframe generation (2 new calls)
        assert after_img_calls - before_img_calls == 2

        # T-UIG-01: approve the new G2 round -> S10 runs and creates video calls
        g2_next_id = str(pending_gates(env, "G2_KEYFRAMES")[0]["id"])
        g2_next = gates.get_gate(svc, g2_next_id)
        app_prev = gates.decision_preview(svc, gate_id=g2_next.id, decision="approve")
        app_res = gates.approve_gate(
            svc,
            ActionContext(
                actor="op",
                idempotency_key="uig-app-g2",
                confirm_token=app_prev.confirm_token,
                typed_confirmation=app_prev.typed_phrase,
            ),
            gate_id=g2_next.id,
            snapshot_hash_shown=g2_next.snapshot_hash,
            note="keyframes good",
            preview=app_prev,
        )
        assert app_res.status == "succeeded"
        await drain(env)
        assert len(provider_calls(env, capability="image_to_video")) > 0

    asyncio.run(_run())


def test_uig_02_g3_incomplete_checklist_refused_in_final(tmp_path):
    """T-UIG-02: incomplete G3 checklist is refused by approve_gate in final profile."""
    svc = _setup_minimal(tmp_path, "uig02", profile="final")
    with pytest.raises(PolicyRefused):
        gates.approve_gate(
            svc,
            ActionContext(actor="op", idempotency_key="uig02-none"),
            gate_id="gat-g3",
            snapshot_hash_shown="snap-g3",
            checklist=None,
        )
    with pytest.raises(PolicyRefused):
        gates.approve_gate(
            svc,
            ActionContext(actor="op", idempotency_key="uig02-partial"),
            gate_id="gat-g3",
            snapshot_hash_shown="snap-g3",
            checklist={"reviewed_full_render": True},
        )


def test_uig_04_approval_with_worker_stopped_enqueues_and_shows_banner(tmp_path):
    """T-UIG-04: gate approval with stopped worker still succeeds/enqueues and worker_status reports stopped."""
    svc = _setup_minimal(tmp_path, "uig04", profile="sandbox")
    with svc.write.connect() as conn:
        conn.execute(
            "INSERT INTO approval_gates(id, run_id, gate, stage, scope, subject_id, round, "
            "status, snapshot_hash, note, created_at, decided_at) "
            "VALUES ('gat-g1', 'run-1', 'G1_SCRIPT', 'metadata_safety', 'episode', "
            "'ep-1', 1, 'pending', 'snap-g1', NULL, '2026-01-01T00:00:00Z', NULL)"
        )
        conn.commit()
    lock_path, _ = worker_lock_paths(svc.home)
    assert not lock_path.exists()
    ws = system.worker_status(svc)
    assert ws.status == "stopped"

    res = gates.approve_gate(
        svc,
        ActionContext(actor="op", idempotency_key="uig04-app"),
        gate_id="gat-g1",
        snapshot_hash_shown="snap-g1",
        note="approved while stopped",
    )
    assert res.status == "succeeded"
    with svc.read.connect() as conn:
        jobs = conn.execute("SELECT kind, status FROM jobs WHERE status = 'queued'").fetchall()
    assert len(jobs) == 1
    assert str(jobs[0]["kind"]) == "advance_run"


def test_uig_05_non_render_g3_round_never_unlocks_export(tmp_path):
    """T-UIG-05: a G3_FINAL_CUT gate whose stage is not s12_render_qc is refused."""
    svc = _setup_minimal(tmp_path, "uig05", profile="sandbox")
    with pytest.raises(PolicyRefused, match="non-render stage"):
        gates.approve_gate(
            svc,
            ActionContext(actor="op", idempotency_key="uig05-bad"),
            gate_id="gat-bad-g3",
            snapshot_hash_shown="snap-bad",
            checklist={
                "reviewed_full_render": True,
                "audience_made_for_kids": False,
                "ai_disclosure": True,
                "third_party_ip_confirmed": True,
                "licenses_confirmed": True,
            },
        )
