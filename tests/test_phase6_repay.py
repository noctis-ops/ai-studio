"""Phase 6 H6.2 repay-purged flow tests (T-PUR-08..10)."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import PAID_MOCK_PRICES, build_gateway, make_home
from typer.testing import CliRunner

from studio.cli import app
from studio.config.loader import load_all
from studio.core.budget import LedgerService
from studio.core.cas import ContentStore
from studio.core.clock import FakeClock
from studio.core.gateway import CallContext
from studio.db import Database, migrate
from studio.db.repos import build_repos
from studio.domain.enums import Aspect
from studio.domain.errors import AssetPurged, EpisodeClosed
from studio.providers.base import MediaRequest
from studio.providers.mock.image import MockImageProvider
from studio.services.retention import authorize_repay, repay_preview


class _Ids:
    def __init__(self) -> None:
        self._n = 0

    def new(self) -> str:
        self._n += 1
        return f"rp-{self._n:06d}"


def _setup(tmp_path: Path, monkeypatch, name: str = "repay"):
    home = make_home(tmp_path, registry_overrides=PAID_MOCK_PRICES, filename=name)
    monkeypatch.setenv("STUDIO_HOME", str(home))
    config = load_all(home)
    db = Database(home / "data" / "studio.db")
    migrate(db)
    clock = FakeClock()
    ids = _Ids()
    repos = build_repos(db, clock, ids)
    ledger = LedgerService(db, clock, config.settings, ids)
    cas = ContentStore(Path(config.settings.paths.cas), db, clock)
    provider = MockImageProvider(
        ledger_path=tmp_path / f"{name}_img_jobs.json",
        width_16x9=480,
        height_16x9=270,
        ids=ids,
    )
    gw = build_gateway(
        db=db,
        config=config,
        clock=clock,
        ids=ids,
        ledger=ledger,
        providers={"mock.image": provider},
    )
    return home, config, db, clock, ids, repos, cas, provider, gw


def _seed_stage_run(db, *, ep_status: str = "failed") -> tuple[str, str, str, str]:
    conn = db.connect()
    ts = "2026-01-01T00:00:00.000Z"
    conn.execute(
        "INSERT INTO series(id, name, slug, created_at) VALUES ('ser-1', 'S', 's', ?)",
        (ts,),
    )
    conn.execute(
        "INSERT INTO episodes(id, series_id, title, concept, status, languages_json, aspects_json, created_at) "
        "VALUES ('ep-1', 'ser-1', 'Ep', 'c', ?, '[\"ar\"]', '[\"9:16\"]', ?)",
        (ep_status, ts),
    )
    conn.execute(
        "INSERT INTO pipeline_runs(id, episode_id, profile, status, auto_approve, config_snapshot_json, created_at, updated_at) "
        "VALUES ('run-1', 'ep-1', 'sandbox', 'failed', 0, '{}', ?, ?)",
        (ts, ts),
    )
    conn.execute(
        "INSERT INTO stage_runs(id, run_id, stage, subject_scope, subject_id, lineage_json, status, input_hash, output_json, created_at, updated_at) "
        "VALUES ('sr-1', 'run-1', 's8_keyframes', 'shot', 'sht-1', '[]', 'failed', 'ih', NULL, ?, ?)",
        (ts, ts),
    )
    conn.commit()
    return "ep-1", "run-1", "sr-1", "sht-1"


@pytest.mark.ffmpeg
@pytest.mark.asyncio
async def test_pur_08_authorization_is_scoped_to_exact_cache_key(tmp_path, monkeypatch):
    """T-PUR-08: scoped. Authorizing one cache key leaves another purged key blocked."""
    _home, _cfg, db, clock, ids, _repos, cas, provider, gw = _setup(tmp_path, monkeypatch, "pur08")
    req_a = MediaRequest(
        capability="image_reference_generate",
        params={"prompt": "prompt A"},
        aspect=Aspect.TALL,
        seed=1,
    )
    req_b = MediaRequest(
        capability="image_reference_generate",
        params={"prompt": "prompt B"},
        aspect=Aspect.TALL,
        seed=2,
    )
    ctx = CallContext(episode_id=None, stage_run_id=None, nonce="n1", purpose="kf")
    res_a = await gw.image("mock.image", req_a, ctx)
    res_b = await gw.image("mock.image", req_b, ctx)
    cas.mark_purged(res_a.assets[0].sha256, reason="test")
    cas.mark_purged(res_b.assets[0].sha256, reason="test")

    with pytest.raises(AssetPurged) as exc_a:
        await gw.image("mock.image", req_a, ctx)
    with pytest.raises(AssetPurged) as exc_b:
        await gw.image("mock.image", req_b, ctx)
    assert exc_a.value.cache_key != exc_b.value.cache_key
    calls_before = provider.submit_count

    authorize_repay(
        db,
        clock,
        ids,
        cache_key=exc_a.value.cache_key,
        sha=exc_a.value.sha,
        kind=exc_a.value.kind,
        estimated_repay_musd=exc_a.value.estimated_repay_musd,
    )

    # Authorized key A succeeds; key B remains blocked with 0 provider calls.
    repaid_a = await gw.image("mock.image", req_a, ctx)
    assert repaid_a.cache_hit is False
    assert provider.submit_count == calls_before + 1

    with pytest.raises(AssetPurged):
        await gw.image("mock.image", req_b, ctx)
    assert provider.submit_count == calls_before + 1


@pytest.mark.ffmpeg
@pytest.mark.asyncio
async def test_pur_09_authorization_is_one_shot_and_audited(tmp_path, monkeypatch):
    """T-PUR-09: one-shot, and audited."""
    _home, _cfg, db, clock, ids, _repos, cas, provider, gw = _setup(tmp_path, monkeypatch, "pur09")
    req = MediaRequest(
        capability="image_reference_generate",
        params={"prompt": "lighthouse"},
        aspect=Aspect.TALL,
        seed=7,
    )
    ctx = CallContext(episode_id=None, stage_run_id=None, nonce="n1", purpose="kf")
    first = await gw.image("mock.image", req, ctx)
    cas.mark_purged(first.assets[0].sha256, reason="test")

    with pytest.raises(AssetPurged) as exc:
        await gw.image("mock.image", req, ctx)

    auth = authorize_repay(
        db,
        clock,
        ids,
        cache_key=exc.value.cache_key,
        sha=exc.value.sha,
        kind=exc.value.kind,
        estimated_repay_musd=exc.value.estimated_repay_musd,
    )
    row_before = db.connect().execute(
        "SELECT status, consumed_at FROM operator_actions WHERE id = ?",
        (auth["operator_action_id"],),
    ).fetchone()
    assert row_before["status"] == "succeeded"
    assert row_before["consumed_at"] is None
    assert (
        db.connect().execute(
            "SELECT 1 FROM audit_events WHERE event = 'repay_authorized'"
        ).fetchone()
        is not None
    )

    repaid = await gw.image("mock.image", req, ctx)
    assert repaid.cache_hit is False
    row_after = db.connect().execute(
        "SELECT consumed_at FROM operator_actions WHERE id = ?",
        (auth["operator_action_id"],),
    ).fetchone()
    assert row_after["consumed_at"] is not None
    assert (
        db.connect().execute(
            "SELECT 1 FROM audit_events WHERE event = 'repay_purged_allowed'"
        ).fetchone()
        is not None
    )

    # Purge again: the consumed authorization cannot be reused.
    cas.mark_purged(repaid.assets[0].sha256, reason="test2")
    calls_before = provider.submit_count
    with pytest.raises(AssetPurged):
        await gw.image("mock.image", req, ctx)
    assert provider.submit_count == calls_before


@pytest.mark.ffmpeg
@pytest.mark.asyncio
async def test_pur_10_preview_before_authorization_and_cli_resume_and_episode_closed(
    tmp_path, monkeypatch
):
    """T-PUR-10: a preview is shown, no provider call occurs before authorization, and closed episodes refuse."""
    home, config, db, clock, ids, _repos, cas, provider, gw = _setup(tmp_path, monkeypatch, "pur10")
    _ep_id, run_id, sr_id, subject_id = _seed_stage_run(db)
    req = MediaRequest(
        capability="image_reference_generate",
        params={"prompt": "desert"},
        aspect=Aspect.TALL,
        seed=9,
    )
    ctx = CallContext(episode_id="ep-1", stage_run_id=sr_id, nonce="n1", purpose="kf")
    first = await gw.image("mock.image", req, ctx)
    cas.mark_purged(first.assets[0].sha256, reason="test")
    calls_after_first = provider.submit_count

    with pytest.raises(AssetPurged) as exc:
        await gw.image("mock.image", req, ctx)
    assert exc.value.sha == first.assets[0].sha256
    assert exc.value.kind == "image"
    assert exc.value.stage == "s8_keyframes"
    assert exc.value.subject == subject_id
    assert exc.value.estimated_repay_musd > 0

    # Preview via service makes 0 provider calls and writes 0 authorizations.
    preview = repay_preview(
        db, settings=config.settings, run_id=run_id, stage="s8_keyframes", subject=subject_id
    )
    assert preview.estimate_musd == exc.value.estimated_repay_musd
    assert preview.details["sha"] == first.assets[0].sha256
    assert provider.submit_count == calls_after_first
    assert (
        db.connect().execute("SELECT COUNT(*) FROM operator_actions").fetchone()[0] == 0
    )

    # CLI dry-run shows preview and writes nothing.
    monkeypatch.setenv("STUDIO_HOME", str(home))
    runner = CliRunner()
    dry = runner.invoke(
        app,
        ["resume", run_id, "--allow-repay-purged", "--stage", "s8_keyframes", "--subject", subject_id],
    )
    assert dry.exit_code == 0, dry.output
    assert "repay preview:" in dry.output
    assert "dry run:" in dry.output
    assert provider.submit_count == calls_after_first
    assert (
        db.connect().execute("SELECT COUNT(*) FROM operator_actions").fetchone()[0] == 0
    )

    # Published / archived episodes stay EpisodeClosed.
    for closed in ("published", "archived"):
        db.connect().execute("UPDATE episodes SET status = ? WHERE id = 'ep-1'", (closed,))
        db.connect().commit()
        with pytest.raises(EpisodeClosed):
            repay_preview(db, settings=config.settings, run_id=run_id, stage="s8_keyframes")
        with pytest.raises(EpisodeClosed):
            authorize_repay(
                db, clock, ids, settings=config.settings, run_id=run_id, stage="s8_keyframes"
            )
    db.connect().execute("UPDATE episodes SET status = 'failed' WHERE id = 'ep-1'")
    db.connect().commit()

    # CLI with --yes authorizes repay and resumes the run.
    yes_res = runner.invoke(
        app,
        [
            "resume",
            run_id,
            "--allow-repay-purged",
            "--stage",
            "s8_keyframes",
            "--subject",
            subject_id,
            "--yes",
        ],
    )
    assert yes_res.exit_code == 0, yes_res.output
    assert "repay preview:" in yes_res.output
    assert f"run {run_id} resumed" in yes_res.output
    assert (
        db.connect()
        .execute(
            "SELECT COUNT(*) FROM operator_actions WHERE action = 'authorize_repay' AND consumed_at IS NULL"
        )
        .fetchone()[0]
        == 1
    )
    assert (
        db.connect().execute("SELECT status FROM pipeline_runs WHERE id = ?", (run_id,)).fetchone()[
            0
        ]
        == "running"
    )
    # Still 0 provider calls until worker actually executes the resumed job.
    assert provider.submit_count == calls_after_first

    # Now executing the gateway call consumes the authorization and runs the provider.
    repaid = await gw.image("mock.image", req, ctx)
    assert repaid.cache_hit is False
    assert provider.submit_count == calls_after_first + 1
