"""Phase 6 H6.1 GC and purge safety tests (T-GC-01..05)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path

import pytest
from conftest import CONFIGS_SRC
from typer.testing import CliRunner

from studio.cli import app
from studio.core.clock import FakeClock
from studio.core.locks import FileLock, worker_lock_paths
from studio.db import Database, migrate
from studio.db.repos import build_repos
from studio.domain.errors import GcRefused
from studio.retention.plan import build_plan, gc_plan
from studio.retention.protect import build_protection_index
from studio.retention.run import run_gc


class _Ids:
    def __init__(self) -> None:
        self._n = 0

    def new(self) -> str:
        self._n += 1
        return f"gc-{self._n:06d}"


def _setup(tmp_path: Path, name: str = "gc"):
    home = tmp_path / name
    home.mkdir(parents=True, exist_ok=True)
    shutil.copytree(CONFIGS_SRC, home / "configs")
    from studio.config.loader import load_all

    os.environ["STUDIO_HOME"] = str(home)
    config = load_all(home)
    db = Database(home / "data" / "studio.db")
    migrate(db)
    clock = FakeClock()
    repos = build_repos(db, clock, _Ids())
    return home, config, db, clock, repos


def _age(path: Path, seconds_ago: int = 7200) -> None:
    ts = time.time() - seconds_ago
    os.utime(path, (ts, ts))


def _seed_episode_run(db: Database, *, status: str, run_id: str, ep_id: str, asset_sha: str) -> str:
    conn = db.connect()
    ts = "2026-01-01T00:00:00.000Z"
    conn.execute(
        "INSERT OR IGNORE INTO series(id, name, slug, created_at) VALUES ('ser-1', 'S', 's', ?)",
        (ts,),
    )
    conn.execute(
        "INSERT INTO episodes(id, series_id, title, concept, status, languages_json, aspects_json, created_at) "
        "VALUES (?, 'ser-1', 'Ep', 'c', 'pending', '[\"ar\"]', '[\"9:16\"]', ?)",
        (ep_id, ts),
    )
    conn.execute(
        "INSERT INTO tracks(id, episode_id, aspect, created_at) VALUES (?, ?, '9:16', ?)",
        (f"trk-{ep_id}", ep_id, ts),
    )
    del_id = f"del-{ep_id}"
    conn.execute(
        "INSERT INTO deliverables(id, track_id, language, channel_id, created_at) "
        "VALUES (?, ?, 'ar', 'short_ar_tall', ?)",
        (del_id, f"trk-{ep_id}", ts),
    )
    conn.execute(
        "INSERT INTO pipeline_runs(id, episode_id, profile, status, auto_approve, config_snapshot_json, created_at, updated_at) "
        "VALUES (?, ?, 'sandbox', ?, 0, '{}', ?, ?)",
        (run_id, ep_id, status, ts, ts),
    )
    rel = f"{asset_sha[:2]}/{asset_sha}.mp4"
    conn.execute(
        "INSERT INTO assets(sha256, rel_path, kind, mime, size_bytes, retention, created_at) "
        "VALUES (?, ?, 'video', 'video/mp4', 123, 'intermediate', ?)",
        (asset_sha, rel, ts),
    )
    conn.execute(
        "INSERT INTO stage_runs(id, run_id, stage, subject_scope, subject_id, lineage_json, status, input_hash, output_json, created_at, updated_at) "
        "VALUES (?, ?, 's10_clips', 'deliverable', ?, '[]', 'succeeded', 'ih', ?, ?, ?)",
        (f"sr-{run_id}", run_id, del_id, json.dumps({"render_sha256": asset_sha}), ts, ts),
    )
    conn.commit()
    return del_id


def test_gc_01_orphan_younger_than_grace_is_kept_and_references_protected(tmp_path, monkeypatch):
    """T-GC-01: an orphan younger than grace is kept, and stage/cache refs block deletion."""
    home, config, db, clock, repos = _setup(tmp_path, "gc01")
    monkeypatch.setenv("STUDIO_HOME", str(home))
    settings = config.settings
    cas_root = Path(settings.paths.cas)

    fresh_sha = "a" * 64
    fresh_orphan = cas_root / "aa" / f"{fresh_sha}.bin"
    fresh_orphan.parent.mkdir(parents=True, exist_ok=True)
    fresh_orphan.write_bytes(b"fresh")

    old_sha = "b" * 64
    old_orphan = cas_root / "bb" / f"{old_sha}.bin"
    old_orphan.parent.mkdir(parents=True, exist_ok=True)
    old_orphan.write_bytes(b"old")
    _age(old_orphan)

    ref_sha = "c" * 64
    ref_orphan = cas_root / "cc" / f"{ref_sha}.bin"
    ref_orphan.parent.mkdir(parents=True, exist_ok=True)
    ref_orphan.write_bytes(b"referenced")
    _age(ref_orphan)
    db.connect().execute(
        "INSERT INTO cache_entries(cache_key, capability, model_key, assets_json, inline_json, cost_musd, created_at) "
        "VALUES ('ck-1', 'image', 'mock.image', ?, NULL, 0, '2026-01-01T00:00:00.000Z')",
        (json.dumps([{"sha256": ref_sha}]),),
    )
    db.connect().commit()

    plan = gc_plan(db, settings=settings, clock=clock)
    assert str(fresh_orphan) not in plan["cas_orphan"]
    assert str(ref_orphan) not in plan["cas_orphan"]
    assert str(old_orphan) in plan["cas_orphan"]

    res = run_gc(repos, db, settings=settings, clock=clock, dry_run=False)
    assert res["removed"]["cas_orphan"] == 1
    assert fresh_orphan.exists()
    assert ref_orphan.exists()
    assert not old_orphan.exists()


def test_gc_02_held_worker_lock_running_run_and_claimed_job_block_gc(tmp_path, monkeypatch):
    """T-GC-02: a held worker lock, running run, or claimed job blocks GC with GcRefused."""
    home, config, db, clock, repos = _setup(tmp_path, "gc02")
    monkeypatch.setenv("STUDIO_HOME", str(home))
    settings = config.settings
    lock_path, _ = worker_lock_paths(home)

    # 1. Worker lock held -> GcRefused and CLI non-zero exit
    with FileLock(lock_path):
        with pytest.raises(GcRefused):
            gc_plan(db, settings=settings, clock=clock)
        with pytest.raises(GcRefused):
            run_gc(repos, db, settings=settings, clock=clock, dry_run=False)
        cli_res = CliRunner().invoke(app, ["purge", "gc", "--yes"])
        assert cli_res.exit_code != 0
        assert "worker lock" in cli_res.output.lower()

    # 2. pipeline_runs.status = 'running' -> GcRefused
    _seed_episode_run(db, status="running", run_id="run-run", ep_id="ep-run", asset_sha="d" * 64)
    with pytest.raises(GcRefused, match="running"):
        gc_plan(db, settings=settings, clock=clock)
    db.connect().execute("UPDATE pipeline_runs SET status = 'completed' WHERE id = 'run-run'")
    db.connect().commit()

    # 3. Claimed/running job -> GcRefused
    db.connect().execute(
        "INSERT INTO jobs(id, kind, payload_json, status, attempt, max_attempts, run_after, worker_id, created_at, updated_at) "
        "VALUES ('job-1', 'advance_run', '{}', 'queued', 0, 3, '2026-01-01T00:00:00Z', 'w1', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
    )
    db.connect().commit()
    with pytest.raises(GcRefused, match="job"):
        gc_plan(db, settings=settings, clock=clock)


def test_gc_03_inflight_render_dir_is_kept(tmp_path, monkeypatch):
    """T-GC-03: a render dir under data/tmp belonging to an in-flight run is kept."""
    home, config, db, clock, repos = _setup(tmp_path, "gc03")
    monkeypatch.setenv("STUDIO_HOME", str(home))
    settings = config.settings
    del_id = _seed_episode_run(
        db, status="awaiting_approval", run_id="run-inflight", ep_id="ep-inflight", asset_sha="e" * 64
    )

    inflight_file = home / "data" / "tmp" / f"s11_{del_id}" / "seg_0001.mkv"
    inflight_file.parent.mkdir(parents=True, exist_ok=True)
    inflight_file.write_bytes(b"keep-me")
    _age(inflight_file)

    stale_file = home / "data" / "tmp" / "old_scratch.bin"
    stale_file.write_bytes(b"delete-me")
    _age(stale_file)

    plan = gc_plan(db, settings=settings, clock=clock)
    assert str(inflight_file) not in plan["scratch"]
    assert str(stale_file) in plan["scratch"]

    run_gc(repos, db, settings=settings, clock=clock, dry_run=False)
    assert inflight_file.exists()
    assert not stale_file.exists()


def test_gc_04_crash_mid_gc_is_idempotent_and_resumable(tmp_path, monkeypatch):
    """T-GC-04: crash mid-GC then re-run completes cleanly and stays idempotent."""
    home, config, db, clock, repos = _setup(tmp_path, "gc04")
    monkeypatch.setenv("STUDIO_HOME", str(home))
    settings = config.settings
    cas_root = Path(settings.paths.cas)

    files = []
    for ch in ("1", "2", "3"):
        p = cas_root / (ch * 2) / (ch * 64 + ".bin")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"orphan-" + ch.encode("ascii"))
        _age(p)
        files.append(p)

    calls = 0

    def crash_on_second(path: Path) -> bool:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("simulated mid-GC crash")
        path.unlink()
        return True

    with pytest.raises(RuntimeError, match="simulated mid-GC crash"):
        run_gc(repos, db, settings=settings, clock=clock, dry_run=False, unlink=crash_on_second)
    assert not files[0].exists()
    assert files[1].exists() and files[2].exists()

    resumed = run_gc(repos, db, settings=settings, clock=clock, dry_run=False)
    assert resumed["removed"]["cas_orphan"] == 2
    assert all(not p.exists() for p in files)

    again = run_gc(repos, db, settings=settings, clock=clock, dry_run=False)
    assert again["candidates"]["cas_orphan"] == 0
    assert again["removed"]["cas_orphan"] == 0


def test_gc_05_halted_budget_and_awaiting_approval_assets_are_protected(tmp_path, monkeypatch):
    """T-GC-05: halted_budget and awaiting_approval runs protect their assets via run:in_flight."""
    home, config, db, clock, repos = _setup(tmp_path, "gc05")
    monkeypatch.setenv("STUDIO_HOME", str(home))
    settings = config.settings

    sha_halt = hashlib.sha256(b"halted").hexdigest()
    sha_wait = hashlib.sha256(b"awaiting").hexdigest()
    _seed_episode_run(db, status="halted_budget", run_id="run-hb", ep_id="ep-hb", asset_sha=sha_halt)
    _seed_episode_run(db, status="awaiting_approval", run_id="run-aa", ep_id="ep-aa", asset_sha=sha_wait)

    # Mark episodes published so only run:in_flight protection saves them during plan.
    db.connect().execute("UPDATE episodes SET status = 'published'")
    db.connect().commit()

    idx = build_protection_index(db, purging_episode_id="ep-hb")
    assert idx.get(sha_halt) == "run:in_flight"
    assert idx.get(sha_wait) == "run:in_flight"

    plan_hb = build_plan(repos, db, episode_id="ep-hb", settings=settings, clock=clock)
    plan_aa = build_plan(repos, db, episode_id="ep-aa", settings=settings, clock=clock)
    assert sha_halt not in {item.sha256 for item in plan_hb.items}
    assert sha_wait not in {item.sha256 for item in plan_aa.items}
