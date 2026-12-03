"""Service-driven end-to-end UI operator flow tests: T-UI-E2E-01..03."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

from conftest import CONFIGS_SRC, build_gateway
from media_env import (
    add_music_and_scene,
    build_env,
    drain,
    provider_calls,
)

from studio.core.cas import ContentStore
from studio.core.clock import FakeClock, no_op_sleep
from studio.db import Database, migrate
from studio.demo.stages import demo_specs
from studio.pipeline.dag import Dag
from studio.pipeline.engine import Engine
from studio.pipeline.worker import Worker
from studio.providers.mock.image import MockImageProvider
from studio.providers.mock.tts import MockTTSProvider
from studio.providers.mock.video import MockVideoProvider
from studio.services import Services, export, gates, retention, runs
from studio.services.dto import ActionContext


class _Ids:
    def __init__(self, prefix: str = "e2e") -> None:
        self._p = prefix
        self._n = 0

    def new(self) -> str:
        self._n += 1
        return f"{self._p}-{self._n:06d}"


_G3_CHECKLIST = {
    "reviewed_full_render": True,
    "audience_made_for_kids": False,
    "ai_disclosure": True,
    "third_party_ip_confirmed": True,
    "licenses_confirmed": True,
}


def test_ui_e2e_01_scripted_operator_walk_services_only(tmp_path, monkeypatch):
    """T-UI-E2E-01: create run, approve every gate in true order, export, publish mark, purge plan via services."""
    home = tmp_path / "e2e01"
    home.mkdir(parents=True, exist_ok=True)
    shutil.copytree(CONFIGS_SRC, home / "configs")
    monkeypatch.setenv("STUDIO_HOME", str(home))

    db = Database(home / "data" / "studio.db")
    migrate(db)
    clock = FakeClock()
    ids = _Ids("e2e01")
    svc = Services(home, clock=clock, ids=ids)

    started = runs.start_run(
        svc,
        ActionContext(actor="op", idempotency_key="e2e01-start"),
        mode="demo",
        profile="sandbox",
        languages=["ar"],
        aspects=["9:16"],
    )
    run_id = str(started.data["run_id"])
    ep_id = str(started.data["episode_id"])
    deliv_id = str(started.data["deliverables"][0])

    cas = ContentStore(Path(svc.settings.paths.cas), svc.write.db, clock)
    mock_dir = home / "data" / "mock"
    mock_dir.mkdir(parents=True, exist_ok=True)
    gateway = build_gateway(
        db=svc.write.db,
        config=svc.config,
        clock=clock,
        ids=ids,
        cas=cas,
        providers={
            "mock.image": MockImageProvider(
                ledger_path=mock_dir / "img.json", width_16x9=960, height_16x9=540, ids=ids, poll_ticks=1
            ),
            "mock.video": MockVideoProvider(
                ledger_path=mock_dir / "vid.json", width_16x9=960, height_16x9=540, fps=24, ids=ids, poll_ticks=1
            ),
            "mock.tts": MockTTSProvider(
                chars_per_second=int(svc.settings.mock.tts_chars_per_second),
                workdir=mock_dir / "tts",
                ids=ids,
            ),
        },
    )
    worker = Worker(
        svc.write.db,
        Engine(
            db=svc.write.db,
            repos=svc.write.repos,
            dag=Dag(demo_specs()),
            clock=clock,
            config=svc.config,
            ids=ids,
            gateway=gateway,
        ),
        svc.write.repos,
        svc.config,
        clock,
        worker_id="e2e01-worker",
        sleep=no_op_sleep,
    )

    seen_gates: list[str] = []
    for step in range(8):
        asyncio.run(worker.run(until_idle=True))
        pending = gates.list_gates(svc, status="pending", run_id=run_id)
        if not pending:
            break
        for g in pending:
            seen_gates.append(g.gate)
            prev = gates.decision_preview(svc, gate_id=g.id, decision="approve")
            chk = _G3_CHECKLIST if g.gate == "G3_FINAL_CUT" else None
            gates.approve_gate(
                svc,
                ActionContext(
                    actor="op",
                    idempotency_key=f"e2e01-app-{step}-{g.id}",
                    confirm_token=prev.confirm_token,
                    typed_confirmation=prev.typed_phrase,
                ),
                gate_id=g.id,
                snapshot_hash_shown=g.snapshot_hash,
                note="approved in e2e",
                checklist=chk,
                preview=prev,
            )

    assert seen_gates == ["G1_SCRIPT", "G2_KEYFRAMES", "G3_FINAL_CUT"]
    rv = runs.get_run(svc, run_id)
    assert rv.status == "completed"

    exp_res = export.export_run(
        svc,
        ActionContext(actor="op", idempotency_key="e2e01-export"),
        run_id=run_id,
    )
    assert exp_res.status == "succeeded"
    assert len(export.list_exports(svc, deliverable_id=deliv_id)) == 1

    pub_res = retention.publish_mark(
        svc,
        ActionContext(
            actor="op",
            idempotency_key="e2e01-pub",
            typed_confirmation=ep_id,
        ),
        deliverable_id=deliv_id,
        url="https://example.test/watch/e2e01",
        allow_non_final=True,
        reason="draft e2e publication verification",
    )
    assert pub_res.status == "succeeded"

    plan = retention.purge_plan(svc, episode_id=ep_id)
    assert plan.episode_id == ep_id
    assert plan.total_count >= 1


def _run_production_through_services(
    tmp_path: Path,
    monkeypatch,
    *,
    name: str,
    languages: tuple[str, ...],
) -> tuple[object, Services, list[str]]:
    env = build_env(
        tmp_path,
        monkeypatch,
        filename=name,
        languages=languages,
        aspects=("9:16",),
        paid=True,
    )
    svc = Services(env.home, clock=env.clock, ids=env.ids)
    gate_order: list[str] = []

    async def _drive() -> None:
        # 1. Drain to G1_SCRIPT (shot_plan): zero TTS/image/video paid calls yet.
        await drain(env)
        assert provider_calls(env, capability="tts") == []
        assert provider_calls(env, capability="text_to_image") == []
        assert provider_calls(env, capability="image_to_video") == []

        g1 = gates.list_gates(svc, status="pending", run_id=env.run_row.id)
        assert [g.stage_label for g in g1] == ["Script · round 1"]
        gate_order.append(f"{g1[0].gate}:{g1[0].stage_label}")
        p1 = gates.decision_preview(svc, gate_id=g1[0].id, decision="approve")
        gates.approve_gate(
            svc,
            ActionContext(
                actor="op",
                idempotency_key=f"{name}-g1-script",
                confirm_token=p1.confirm_token,
                typed_confirmation=p1.typed_phrase,
            ),
            gate_id=g1[0].id,
            snapshot_hash_shown=g1[0].snapshot_hash,
            preview=p1,
        )

        # 2. Drain to metadata_safety (G1_SCRIPT): still zero image/video calls.
        await drain(env)
        add_music_and_scene(env)
        assert provider_calls(env, capability="text_to_image") == []
        assert provider_calls(env, capability="image_to_video") == []

        g1m = gates.list_gates(svc, status="pending", run_id=env.run_row.id)
        assert [g.stage_label for g in g1m] == ["Metadata & safety · round 1"]
        gate_order.append(f"{g1m[0].gate}:{g1m[0].stage_label}")
        p1m = gates.decision_preview(svc, gate_id=g1m[0].id, decision="approve")
        gates.approve_gate(
            svc,
            ActionContext(
                actor="op",
                idempotency_key=f"{name}-g1-meta",
                confirm_token=p1m.confirm_token,
                typed_confirmation=p1m.typed_phrase,
            ),
            gate_id=g1m[0].id,
            snapshot_hash_shown=g1m[0].snapshot_hash,
            preview=p1m,
        )

        # 3. Drain to G2_KEYFRAMES (or G0 if characters present): zero video calls before G2!
        for step in range(4):
            await drain(env)
            pending = gates.list_gates(svc, status="pending", run_id=env.run_row.id)
            if not pending:
                break
            g = pending[0]
            if g.gate == "G2_KEYFRAMES":
                assert provider_calls(env, capability="image_to_video") == []
            gate_order.append(f"{g.gate}:{g.stage_label}")
            if g.gate == "G3_FINAL_CUT":
                break
            pv = gates.decision_preview(svc, gate_id=g.id, decision="approve")
            gates.approve_gate(
                svc,
                ActionContext(
                    actor="op",
                    idempotency_key=f"{name}-gate-{step}-{g.id}",
                    confirm_token=pv.confirm_token,
                    typed_confirmation=pv.typed_phrase,
                ),
                gate_id=g.id,
                snapshot_hash_shown=g.snapshot_hash,
                preview=pv,
            )

    asyncio.run(_drive())
    return env, svc, gate_order


def test_ui_e2e_02_production_shaped_no_paid_call_before_gates(tmp_path, monkeypatch):
    """T-UI-E2E-02: production-shaped flow driven by services with zero paid call before gates."""
    env, svc, gate_order = _run_production_through_services(
        tmp_path, monkeypatch, name="e2e02", languages=("ar",)
    )
    assert gate_order[0] == "G1_SCRIPT:Script · round 1"
    assert gate_order[1] == "G1_SCRIPT:Metadata & safety · round 1"
    assert any(g.startswith("G2_KEYFRAMES:Animatic") for g in gate_order)
    assert any(g.startswith("G3_FINAL_CUT:Final render") for g in gate_order)

    g3 = gates.list_gates(svc, status="pending", run_id=env.run_row.id)[0]
    pv3 = gates.decision_preview(svc, gate_id=g3.id, decision="approve")
    gates.approve_gate(
        svc,
        ActionContext(
            actor="op",
            idempotency_key="e2e02-g3-app",
            confirm_token=pv3.confirm_token,
            typed_confirmation=pv3.typed_phrase,
        ),
        gate_id=g3.id,
        snapshot_hash_shown=g3.snapshot_hash,
        checklist=_G3_CHECKLIST,
        preview=pv3,
    )
    asyncio.run(drain(env))
    assert runs.get_run(svc, env.run_row.id).status == "completed"


def test_ui_e2e_03_bilingual_per_deliverable_g3_and_unchanged_media_counts(
    tmp_path, monkeypatch
):
    """T-UI-E2E-03: --languages ar,en shows both deliverables, per-deliverable G3 decisions, unchanged image/video counts."""
    env_single, _svc1, _ = _run_production_through_services(
        tmp_path, monkeypatch, name="e2e03_single", languages=("ar",)
    )
    env_dual, svc2, _ = _run_production_through_services(
        tmp_path, monkeypatch, name="e2e03_dual", languages=("ar", "en")
    )

    assert len(env_dual.image.requests) == len(env_single.image.requests)
    assert len(env_dual.video.requests) == len(env_single.video.requests)

    delivs = runs.episode_deliverables(svc2, episode_id=env_dual.seeded.episode_id)
    assert sorted(d["language"] for d in delivs) == ["ar", "en"]

    g3 = gates.list_gates(svc2, status="pending", run_id=env_dual.run_row.id)[0]
    g3_detail = gates.get_gate(svc2, g3.id)
    assert len(g3_detail.payload["deliverables"]) == 2

    # Per-deliverable G3 reject on the first deliverable re-runs S11 (zero paid image/video calls).
    img_before = len(env_dual.image.requests)
    vid_before = len(env_dual.video.requests)
    gates.reject_gate(
        svc2,
        ActionContext(actor="op", idempotency_key="e2e03-rej-one"),
        gate_id=g3.id,
        snapshot_hash_shown=g3.snapshot_hash,
        note="re-render ar deliverable only",
        deliverable_id=delivs[0]["id"],
    )
    asyncio.run(drain(env_dual))
    assert len(env_dual.image.requests) == img_before
    assert len(env_dual.video.requests) == vid_before

    # New G3 round is pending; approve it to finish.
    g3_r2 = gates.list_gates(svc2, status="pending", run_id=env_dual.run_row.id)[0]
    assert g3_r2.round == 2
    pv = gates.decision_preview(svc2, gate_id=g3_r2.id, decision="approve")
    gates.approve_gate(
        svc2,
        ActionContext(
            actor="op",
            idempotency_key="e2e03-app-r2",
            confirm_token=pv.confirm_token,
            typed_confirmation=pv.typed_phrase,
        ),
        gate_id=g3_r2.id,
        snapshot_hash_shown=g3_r2.snapshot_hash,
        checklist=_G3_CHECKLIST,
        preview=pv,
    )
    asyncio.run(drain(env_dual))
    assert runs.get_run(svc2, env_dual.run_row.id).status == "completed"
