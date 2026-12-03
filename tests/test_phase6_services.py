"""Stage B service-layer contract tests: T-SVC-02..05."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from pathlib import Path

import pytest
from conftest import CONFIGS_SRC

from studio.core.clock import FakeClock
from studio.core.gateway import ProviderGateway
from studio.db import Database, migrate
from studio.domain.errors import (
    AssetPurged,
    BudgetExceeded,
    CommercialUseNotVerified,
    EpisodeClosed,
    GcRefused,
    KillSwitchTripped,
    LockHeldError,
    PreflightError,
    StudioError,
)
from studio.services import Services, bible, budget, gates, runs, shots
from studio.services.actions import ActionContext
from studio.services.dto import (
    BudgetView,
    CostPreview,
    GatePanelView,
    RunView,
)
from studio.services.errors import (
    Conflict,
    NotFound,
    PolicyRefused,
    ServiceError,
    map_domain_error,
)


class _Ids:
    def __init__(self) -> None:
        self._n = 0

    def new(self) -> str:
        self._n += 1
        return f"svc-{self._n:06d}"


def _setup_home(tmp_path: Path, name: str = "svc") -> tuple[Path, Services]:
    home = tmp_path / name
    home.mkdir(parents=True, exist_ok=True)
    shutil.copytree(CONFIGS_SRC, home / "configs")
    os.environ["STUDIO_HOME"] = str(home)
    db = Database(home / "data" / "studio.db")
    migrate(db)
    svc = Services(home, clock=FakeClock(), ids=_Ids())
    return home, svc


def _seed_episode_and_run(svc: Services) -> tuple[str, str, str, str]:
    with svc.write.connect() as conn:
        ts = "2026-01-01T00:00:00.000Z"
        conn.execute(
            "INSERT INTO series(id, name, slug, created_at) VALUES ('ser-1', 'S', 's', ?)",
            (ts,),
        )
        bible_json = json.dumps(
            {
                "title": "S",
                "premise": "p",
                "world": "w",
                "characters": [],
                "style_tokens": [],
                "tone": [],
                "continuity_notes": "",
            }
        )
        bible_sha = hashlib.sha256(bible_json.encode("utf-8")).hexdigest()
        conn.execute(
            "INSERT INTO series_bible(id, series_id, version, content_json, content_sha256, "
            "created_by, created_at) VALUES ('bv-1', 'ser-1', 1, ?, ?, 's1', ?)",
            (bible_json, bible_sha, ts),
        )
        conn.execute(
            "INSERT INTO episodes(id, series_id, title, concept, status, languages_json, "
            "aspects_json, created_at) VALUES ('ep-1', 'ser-1', 'Ep', 'c', 'running', "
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
            "INSERT INTO shots(id, track_id, shot_no, prompt, created_at, clip_duration_ms, "
            "speed_factor, hold_frames, timing_status) "
            "VALUES ('sht-1', 'trk-1', 1, 'lighthouse', ?, 5000, 1.0, 0, 'locked')",
            (ts,),
        )
        conn.execute(
            "INSERT INTO pipeline_runs(id, episode_id, profile, status, auto_approve, "
            "config_snapshot_json, created_at, updated_at) "
            "VALUES ('run-1', 'ep-1', 'sandbox', 'running', 0, '{}', ?, ?)",
            (ts, ts),
        )
        conn.commit()
    return "ser-1", "ep-1", "trk-1", "run-1"


def test_svc_02_services_never_call_providers_or_gateway(tmp_path, monkeypatch):
    """T-SVC-02: services never instantiate providers or call ProviderGateway; paid work enqueues."""
    _home, svc = _setup_home(tmp_path, "svc02")
    _ser_id, ep_id, _trk_id, run_id = _seed_episode_and_run(svc)

    called: list[str] = []

    async def _bomb(*args, **kwargs):  # pragma: no cover - must never fire
        called.append("gateway")
        raise AssertionError("ProviderGateway must never be called from services")

    monkeypatch.setattr(ProviderGateway, "_run", _bomb)
    monkeypatch.setattr(ProviderGateway, "llm", _bomb)
    monkeypatch.setattr(ProviderGateway, "tts", _bomb)
    monkeypatch.setattr(ProviderGateway, "image", _bomb)
    monkeypatch.setattr(ProviderGateway, "video", _bomb)

    # 1. Start run only enqueues advance_run
    res_run = runs.start_run(
        svc,
        ActionContext(actor="op", idempotency_key="k-start"),
        mode="demo",
        profile="sandbox",
        concept="lighthouse tale",
        languages=["ar"],
        aspects=["9:16"],
    )
    assert res_run.status == "succeeded"
    assert res_run.data["run_id"]
    with svc.read.connect() as conn:
        jobs = conn.execute("SELECT kind FROM jobs").fetchall()
    assert [str(j["kind"]) for j in jobs] == ["advance_run"]

    # 2. Shot regenerate preview + enqueue
    prev = shots.regenerate_preview(svc, run_id=run_id, shot_ids=["sht-1"], kind="keyframe")
    res_regen = shots.regenerate(
        svc,
        ActionContext(
            actor="op",
            idempotency_key="k-regen",
            confirm_token=prev.confirm_token,
            typed_confirmation=prev.typed_phrase,
        ),
        run_id=run_id,
        shot_ids=["sht-1"],
        kind="keyframe",
        reason="re-roll",
        preview=prev,
    )
    assert res_regen.status == "succeeded"
    assert len(res_regen.data["attempts"]) == 1

    # 3. Paid bible propose only enqueues
    b_prev = bible.propose_preview(svc, episode_id=ep_id)
    res_prop = bible.propose(
        svc,
        ActionContext(
            actor="op",
            idempotency_key="k-prop",
            confirm_token=b_prev.confirm_token,
            typed_confirmation=b_prev.typed_phrase,
        ),
        episode_id=ep_id,
        preview=b_prev,
    )
    assert res_prop.status == "succeeded"
    assert res_prop.data["enqueued"] is True
    assert called == []


def test_svc_03_dto_money_fields_are_ints(tmp_path):
    """T-SVC-03: every money field returned by service DTOs is an int (micro-USD)."""
    _home, svc = _setup_home(tmp_path, "svc03")
    _ser_id, ep_id, _trk_id, run_id = _seed_episode_and_run(svc)

    b_view: BudgetView = budget.budget_view(svc, episode_id=ep_id)
    assert type(b_view.episode_spent_musd) is int
    assert type(b_view.month_spent_musd) is int
    assert type(b_view.global_spent_musd) is int

    run_views: list[RunView] = runs.list_runs(svc)
    assert run_views
    assert type(run_views[0].spent_musd) is int

    prev: CostPreview = shots.regenerate_preview(
        svc, run_id=run_id, shot_ids=["sht-1"], kind="keyframe"
    )
    assert type(prev.estimate_musd) is int

    panel = GatePanelView(
        spent_musd=100,
        reserved_musd=50,
        estimate_musd=200,
        estimate_by_bucket={"keyframe": 200},
        episode_cap_musd=1000,
        episode_remaining_musd=900,
        month_cap_musd=5000,
        month_remaining_musd=4900,
        verdict="ok",
    )
    assert type(panel.spent_musd) is int
    assert type(panel.reserved_musd) is int
    assert type(panel.estimate_musd) is int


def test_svc_04_read_handle_rejects_writes(tmp_path):
    """T-SVC-04: svc.read enforces PRAGMA query_only = ON and rejects any write."""
    _home, svc = _setup_home(tmp_path, "svc04")
    _seed_episode_and_run(svc)

    with svc.read.connect() as conn:
        mode = conn.execute("PRAGMA query_only").fetchone()[0]
        assert int(mode) == 1
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM series")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute(
                "INSERT INTO series(id, name, slug, created_at) "
                "VALUES ('bad', 'Bad', 'bad', '2026-01-01T00:00:00Z')"
            )


def test_svc_05_error_mapping_and_remediation(tmp_path):
    """T-SVC-05: map_domain_error produces typed ServiceError subclasses with remediation."""
    cases: list[tuple[Exception, type[ServiceError], str]] = [
        (KeyError("missing"), NotFound, "not_found"),
        (LockHeldError("lock held"), Conflict, "conflict"),
        (GcRefused("active run"), Conflict, "conflict"),
        (
            KillSwitchTripped(
                "tripped",
                scope="episode",
                scope_ref="ep-1",
                cap_musd=100,
                held_musd=100,
                requested_musd=10,
            ),
            PolicyRefused,
            "kill_switch_tripped",
        ),
        (
            BudgetExceeded(
                "over cap",
                scope="episode",
                scope_ref="ep-1",
                cap_musd=100,
                held_musd=90,
                requested_musd=20,
            ),
            PolicyRefused,
            "budget_exceeded",
        ),
        (EpisodeClosed("published"), PolicyRefused, "episode_closed"),
        (CommercialUseNotVerified("unverified"), PolicyRefused, "commercial_use_not_verified"),
        (PreflightError("missing shot"), PolicyRefused, "policy_refused"),
        (
            AssetPurged(
                "purged",
                sha="a" * 64,
                kind="video",
                stage="s10_clips",
                subject="sht-1",
            ),
            Conflict,
            "asset_purged",
        ),
        (StudioError("generic error"), PolicyRefused, "studio_error"),
    ]
    for err, expected_cls, expected_code in cases:
        mapped = map_domain_error(err)
        assert isinstance(mapped, expected_cls)
        assert mapped.code == expected_code
        assert mapped.remediation

    # Unknown gate raises NotFound from service boundary
    _home, svc = _setup_home(tmp_path, "svc05")
    with pytest.raises(NotFound):
        gates.get_gate(svc, "nonexistent-gate")
