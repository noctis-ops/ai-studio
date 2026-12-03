"""Phase 6 migration 008 and db/migrate.py coverage tests (T-MIG-02)."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from studio.db import Database, migrate
from studio.db.migrate import MIGRATIONS_DIR, applied_versions
from studio.domain.errors import ConfigError, StudioError


def _seed_004_database(tmp_path: Path) -> Database:
    legacy = tmp_path / "m004"
    legacy.mkdir(parents=True, exist_ok=True)
    for path in sorted(MIGRATIONS_DIR.glob("00[1-4]_*.sql")):
        shutil.copy(path, legacy / path.name)
    db = Database(tmp_path / "seeded_004.db")
    assert migrate(db, migrations_dir=legacy) == [1, 2, 3, 4]
    conn = db.connect()
    ts = "2026-01-01T00:00:00.000Z"
    conn.execute(
        "INSERT INTO series(id, name, slug, created_at) VALUES ('ser-1', 'Series', 'series', ?)",
        (ts,),
    )
    conn.execute(
        "INSERT INTO episodes(id, series_id, title, concept, status, languages_json, aspects_json, created_at) "
        "VALUES ('ep-1', 'ser-1', 'Ep One', 'concept', 'completed', ?, ?, ?)",
        (json.dumps(["ar"]), json.dumps(["9:16"]), ts),
    )
    conn.execute(
        "INSERT INTO pipeline_runs(id, episode_id, profile, status, config_snapshot_json, created_at, updated_at) "
        "VALUES ('run-1', 'ep-1', 'draft', 'completed', '{}', ?, ?)",
        (ts, ts),
    )
    conn.execute(
        "INSERT INTO approval_gates(id, run_id, gate, stage, scope, subject_id, round, status, snapshot_hash, note, created_at, decided_at) "
        "VALUES ('gat-1', 'run-1', 'G3_FINAL_CUT', 'metadata_safety', NULL, NULL, 1, 'approved', NULL, NULL, ?, NULL)",
        (ts,),
    )
    conn.commit()
    return db


def test_mig_02_chain_001_to_008_over_seeded_004_database(tmp_path):
    """T-MIG-02: chain 001->008 over a seeded 004 database, foreign_key_check clean, and data preserved."""
    db = _seed_004_database(tmp_path)
    assert applied_versions(db) == {1, 2, 3, 4}

    assert migrate(db) == [5, 6, 7, 8]
    assert applied_versions(db) == {1, 2, 3, 4, 5, 6, 7, 8}

    conn = db.connect()
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert conn.execute("SELECT title, status FROM episodes WHERE id = 'ep-1'").fetchone()[:] == (
        "Ep One",
        "completed",
    )
    assert conn.execute("SELECT COUNT(*) FROM pipeline_runs WHERE id = 'run-1'").fetchone()[0] == 1
    assert (
        conn.execute("SELECT gate FROM approval_gates WHERE id = 'gat-1'").fetchone()[0]
        == "G1_SCRIPT"
    )

    # operator_actions constraints: valid insert succeeds, invalid JSON/status rejected.
    conn.execute(
        "INSERT INTO operator_actions(id, idempotency_key, action, subject_kind, subject_id, "
        "payload_json, result_json, status, consumed_at, created_at, finished_at) "
        "VALUES ('oa-1', 'key-1', 'repay', 'cache_key', 'ck-1', '{}', NULL, 'started', NULL, '2026-01-01T00:00:00Z', NULL)"
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO operator_actions(id, idempotency_key, action, subject_kind, subject_id, "
            "payload_json, result_json, status, consumed_at, created_at, finished_at) "
            "VALUES ('oa-2', 'key-2', 'repay', 'cache_key', 'ck-1', '{}', NULL, 'bogus', NULL, '2026-01-01T00:00:00Z', NULL)"
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO operator_actions(id, idempotency_key, action, subject_kind, subject_id, "
            "payload_json, result_json, status, consumed_at, created_at, finished_at) "
            "VALUES ('oa-3', 'key-3', 'repay', 'cache_key', 'ck-1', 'not-json', NULL, 'started', NULL, '2026-01-01T00:00:00Z', NULL)"
        )
    conn.rollback()
    # Idempotent second run.
    assert migrate(db) == []


def test_migrate_rollback_partial_db_and_errors(tmp_path, monkeypatch):
    """Cover migrate.py failure/rollback, empty dir, open txn with fk_off, and bad sqlite version."""
    empty_dir = tmp_path / "empty_migs"
    empty_dir.mkdir()
    db = Database(tmp_path / "err.db")
    with pytest.raises(ConfigError, match="no migration files"):
        migrate(db, migrations_dir=empty_dir)

    # Bad SQL in 002 rolls back without recording version 2 (partial DB stays at {1}).
    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()
    (mig_dir / "001_ok.sql").write_text("CREATE TABLE t1(id TEXT PRIMARY KEY);", encoding="utf-8")
    (mig_dir / "002_bad.sql").write_text(
        "CREATE TABLE t2(id TEXT PRIMARY KEY); INVALID SQL STATEMENT;", encoding="utf-8"
    )
    with pytest.raises(sqlite3.OperationalError):
        migrate(db, migrations_dir=mig_dir)
    assert applied_versions(db) == {1}
    conn = db.connect()
    assert conn.execute("SELECT name FROM sqlite_master WHERE name = 't2'").fetchall() == []

    # FK violation inside fk_off migration rolls back cleanly.
    mig_fk = tmp_path / "migs_fk"
    mig_fk.mkdir()
    (mig_fk / "001_base.sql").write_text(
        "CREATE TABLE p(id TEXT PRIMARY KEY);\n"
        "CREATE TABLE c(id TEXT PRIMARY KEY, pid TEXT NOT NULL REFERENCES p(id));",
        encoding="utf-8",
    )
    (mig_fk / "002_bad_fk.sql").write_text(
        "-- migrate: foreign_keys=off\n"
        "INSERT INTO c(id, pid) VALUES ('c1', 'missing');",
        encoding="utf-8",
    )
    db_fk = Database(tmp_path / "fk.db")
    with pytest.raises(StudioError, match="foreign key violations"):
        migrate(db_fk, migrations_dir=mig_fk)
    assert applied_versions(db_fk) == {1}
    assert db_fk.connect().execute("SELECT COUNT(*) FROM c").fetchone()[0] == 0

    # Open transaction with foreign_keys=off directive is refused.
    mig_pre = tmp_path / "migs_pre"
    mig_pre.mkdir()
    shutil.copy(mig_fk / "001_base.sql", mig_pre / "001_base.sql")
    db_tx = Database(tmp_path / "tx.db")
    assert migrate(db_tx, migrations_dir=mig_pre) == [1]
    db_tx.connect().execute("BEGIN")
    with pytest.raises(StudioError, match="transaction is open"):
        migrate(db_tx, migrations_dir=mig_fk)
    db_tx.connect().execute("ROLLBACK")

    # Unsupported SQLite version raises StudioError.
    import importlib

    mig_mod = importlib.import_module("studio.db.migrate")
    monkeypatch.setattr(mig_mod, "sqlite_supported", lambda: (False, "3.30.0"))
    with pytest.raises(StudioError, match=r"SQLite 3\.30\.0"):
        migrate(db)
