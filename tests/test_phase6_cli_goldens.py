"""T-SVC-01: Golden CLI output characterization snapshots (Step 0, pre-extraction)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path

from conftest import CONFIGS_SRC
from typer.testing import CliRunner

from studio.cli import app
from studio.db import Database, migrate

GOLDENS_PATH = Path(__file__).resolve().parent / "fixtures" / "cli_goldens.json"

_ULID_RE = re.compile(r"\b01[0-9A-HJKMNP-TV-Z]{24}\b")
_ISO_NOW_RE = re.compile(r"\b20\d{2}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z\b")


def _normalize(text: str, home: Path) -> str:
    home_str = str(home)
    resolved_str = str(home.resolve())
    out = text.replace(resolved_str, "<STUDIO_HOME>").replace(home_str, "<STUDIO_HOME>")
    out = out.replace("\\", "/")
    seen_ulids: dict[str, str] = {}

    def _repl_ulid(match: re.Match[str]) -> str:
        val = match.group(0)
        if val not in seen_ulids:
            seen_ulids[val] = f"<ULID_{len(seen_ulids) + 1}>"
        return seen_ulids[val]

    out = _ULID_RE.sub(_repl_ulid, out)

    def _repl_ts(match: re.Match[str]) -> str:
        val = match.group(0)
        if val.startswith("2026-01-"):
            return val
        return "<NOW_UTC>"

    out = _ISO_NOW_RE.sub(_repl_ts, out)
    out = out.replace(datetime.now(UTC).strftime("%Y-%m"), "<CURRENT_MONTH>")
    return out


def _setup_home(tmp_path: Path, name: str) -> Path:
    home = tmp_path / name
    home.mkdir(parents=True, exist_ok=True)
    shutil.copytree(CONFIGS_SRC, home / "configs")
    return home


def _seed_rich_db(home: Path) -> None:
    db = Database(home / "data" / "studio.db")
    migrate(db)
    conn = db.connect()
    ts = "2026-01-01T00:00:00.000Z"

    conn.execute(
        "INSERT INTO series(id, name, slug, created_at) VALUES ('ser-1', 'Golden Series', 'golden-series', ?)",
        (ts,),
    )
    bible_json = json.dumps(
        {
            "title": "Golden Series",
            "premise": "Lighthouse tale",
            "world": "Coastal",
            "characters": [
                {"name": "Tariq", "description": "keeper", "visual_tokens": ["coat"], "arc": "steady"}
            ],
            "style_tokens": [],
            "tone": [],
            "continuity_notes": "",
        },
        sort_keys=True,
    )
    conn.execute(
        "INSERT INTO series_bible(id, series_id, version, content_json, content_sha256, created_by, created_at) "
        "VALUES ('bv-1', 'ser-1', 1, ?, ?, 's1', ?)",
        (bible_json, hashlib.sha256(bible_json.encode("utf-8")).hexdigest(), ts),
    )
    conn.execute(
        "INSERT INTO episodes(id, series_id, title, concept, status, languages_json, aspects_json, created_at) "
        "VALUES ('ep-1', 'ser-1', 'Golden Ep', 'lighthouse', 'awaiting_approval', '[\"ar\"]', '[\"9:16\"]', ?)",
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
        "INSERT INTO scenes(id, track_id, scene_no, shot_from, shot_to, music_mood, intensity, created_at) "
        "VALUES ('scn-1', 'trk-1', 1, 1, 1, 'calm', 3, ?)",
        (ts,),
    )
    conn.execute(
        "INSERT INTO shots(id, track_id, shot_no, prompt, created_at, clip_duration_ms, speed_factor, hold_frames, timing_status) "
        "VALUES ('sht-1', 'trk-1', 1, 'lighthouse beam over dark sea', ?, 5000, 1.0, 0, 'locked')",
        (ts,),
    )
    conn.execute(
        "INSERT INTO narration_lines(id, deliverable_id, shot_id, line_no, text, created_at, text_final, status, tts_nonce, conformed_samples) "
        "VALUES ('lin-1', 'del-1', 'sht-1', 1, 'hello world', ?, NULL, 'voiced', 'n-1', 96000)",
        (ts,),
    )
    conn.execute(
        "INSERT INTO shot_attempts(id, shot_id, attempt_no, nonce, prompt_used, created_at, kind, qc_status, sanitize_level, cost_musd, qc_json) "
        "VALUES ('att-1', 'sht-1', 1, 'n-k1', 'lighthouse beam', ?, 'keyframe', 'pass', 0, 20000, '[]')",
        (ts,),
    )
    snap = json.dumps(
        {
            "profile": "sandbox",
            "models": {
                "llm_light": {"key": "mock.llm", "model_id": "mock-llm"},
                "llm_creative": {"key": "mock.llm", "model_id": "mock-llm"},
                "tts": {"key": "mock.tts", "model_id": "mock-tts"},
                "keyframe": {"key": "mock.image", "model_id": "mock-image"},
                "video": {"key": "mock.video", "model_id": "mock-video"},
            },
        }
    )
    conn.execute(
        "INSERT INTO pipeline_runs(id, episode_id, profile, status, auto_approve, config_snapshot_json, created_at, updated_at) "
        "VALUES ('run-1', 'ep-1', 'sandbox', 'awaiting_approval', 0, ?, ?, ?)",
        (snap, ts, ts),
    )
    conn.execute(
        "INSERT INTO pipeline_runs(id, episode_id, profile, status, auto_approve, config_snapshot_json, created_at, updated_at) "
        "VALUES ('run-halt', 'ep-1', 'sandbox', 'halted_budget', 0, ?, ?, ?)",
        (snap, ts, ts),
    )
    conn.execute(
        "INSERT INTO stage_runs(id, run_id, stage, subject_scope, subject_id, lineage_json, status, input_hash, output_json, created_at, updated_at) "
        "VALUES ('sr-s11', 'run-1', 's11_assemble', 'deliverable', 'del-1', '[]', 'succeeded', 'ih-11', ?, ?, ?)",
        (json.dumps({"render_sha256": "a" * 64, "frames": 120, "fps": 24}), ts, ts),
    )
    conn.execute(
        "INSERT INTO stage_runs(id, run_id, stage, subject_scope, subject_id, lineage_json, status, input_hash, output_json, created_at, updated_at) "
        "VALUES ('sr-s12', 'run-1', 's12_render_qc', 'deliverable', 'del-1', '[]', 'succeeded', 'ih-12', ?, ?, ?)",
        (json.dumps({"render_sha256": "a" * 64, "qc_status": "pass"}), ts, ts),
    )
    conn.execute(
        "INSERT INTO stage_runs(id, run_id, stage, subject_scope, subject_id, lineage_json, status, input_hash, output_json, created_at, updated_at) "
        "VALUES ('sr-s8', 'run-1', 's8_keyframes', 'shot', 'sht-1', '[]', 'succeeded', 'ih-8', ?, ?, ?)",
        (json.dumps({"shot_id": "sht-1", "qc_status": "pass"}), ts, ts),
    )
    conn.execute(
        "INSERT INTO stage_runs(id, run_id, stage, subject_scope, subject_id, lineage_json, status, input_hash, output_json, created_at, updated_at) "
        "VALUES ('sr-s9', 'run-1', 's9_animatic', 'deliverable', 'del-1', '[]', 'succeeded', 'ih-9', ?, ?, ?)",
        (json.dumps({"deliverable_id": "del-1", "frames": 120}), ts, ts),
    )
    conn.execute(
        "INSERT INTO stage_runs(id, run_id, stage, subject_scope, subject_id, lineage_json, status, input_hash, output_json, created_at, updated_at) "
        "VALUES ('sr-script', 'run-1', 'demo_script', 'episode', 'ep-1', '[]', 'succeeded', 'ih-1', '{}', ?, ?)",
        (ts, ts),
    )
    conn.execute(
        "INSERT INTO approval_gates(id, run_id, gate, stage, scope, subject_id, round, status, snapshot_hash, note, created_at, decided_at) "
        "VALUES ('gat-1', 'run-1', 'G1_SCRIPT', 'demo_script', 'episode', 'ep-1', 1, 'pending', 'sh-1', NULL, ?, NULL)",
        (ts,),
    )
    conn.execute(
        "INSERT INTO approval_gates(id, run_id, gate, stage, scope, subject_id, round, status, snapshot_hash, note, created_at, decided_at) "
        "VALUES ('gat-g2', 'run-1', 'G2_KEYFRAMES', 's9_animatic', 'deliverable', 'del-1', 1, 'pending', 'sh-2', NULL, ?, NULL)",
        (ts,),
    )
    conn.execute(
        "INSERT INTO approval_gates(id, run_id, gate, stage, scope, subject_id, round, status, snapshot_hash, note, created_at, decided_at) "
        "VALUES ('gat-g3', 'run-1', 'G3_FINAL_CUT', 's12_render_qc', 'deliverable', 'del-1', 1, 'pending', 'sh-3', NULL, ?, NULL)",
        (ts,),
    )
    conn.execute(
        "INSERT INTO budgets(id, scope, scope_ref, cap_musd, kill_switch_tripped, tripped_at, created_at, updated_at) "
        "VALUES ('bgt-1', 'month', '2026-01', 50000000, 1, ?, ?, ?)",
        (ts, ts, ts),
    )
    conn.execute(
        "INSERT INTO cost_ledger(id, ts, scope, scope_ref, entry_type, amount_musd, call_id) "
        "VALUES ('led-1', ?, 'month', '2026-01', 'settle', 1250000, NULL)",
        (ts,),
    )
    prop_payload = json.dumps(
        {
            "new_characters": [],
            "character_changes": [],
            "locations": [],
            "plot_events": [{"summary": "Beacon lit", "evidence": [{"scene_id": "scn-1"}]}],
            "unresolved_threads": [],
            "continuity_notes": [],
        }
    )
    conn.execute(
        "INSERT INTO bible_proposals(id, episode_id, series_id, base_bible_version, status, proposal_json, provider_call_id, created_at, decided_at) "
        "VALUES ('prp-1', 'ep-1', 'ser-1', 1, 'pending', ?, NULL, ?, NULL)",
        (prop_payload, ts),
    )
    conn.execute(
        "INSERT INTO bible_proposals(id, episode_id, series_id, base_bible_version, status, proposal_json, provider_call_id, created_at, decided_at) "
        "VALUES ('prp-2', 'ep-1', 'ser-1', 1, 'pending', ?, NULL, ?, NULL)",
        (prop_payload, ts),
    )

    render_bytes = b"fake-mp4-bytes"
    render_sha = hashlib.sha256(render_bytes).hexdigest()
    rel_path = f"{render_sha[:2]}/{render_sha}.mp4"
    cas_file = home / "data" / "cas" / rel_path
    cas_file.parent.mkdir(parents=True, exist_ok=True)
    cas_file.write_bytes(render_bytes)
    conn.execute(
        "INSERT INTO assets(sha256, rel_path, kind, mime, size_bytes, duration_ms, width, height, retention, created_at) "
        "VALUES (?, ?, 'video', 'video/mp4', ?, 5000, 1080, 1920, 'permanent', ?)",
        (render_sha, rel_path, len(render_bytes), ts),
    )
    export_dir = home / "exports" / "short_ar_tall" / "20260101_golden-ep"
    export_dir.mkdir(parents=True, exist_ok=True)
    (export_dir / "metadata.json").write_text("{}", encoding="utf-8")
    conn.execute(
        "INSERT INTO exports(id, deliverable_id, render_asset_id, dir_path, profile, status, created_at) "
        "VALUES ('exp-1', 'del-1', ?, ?, 'final', 'written', ?)",
        (render_sha, str(export_dir), ts),
    )
    conn.commit()


def _capture_commands(tmp_path: Path, monkeypatch) -> dict[str, dict[str, object]]:
    runner = CliRunner()
    out: dict[str, dict[str, object]] = {}

    def run_cmd(home: Path, key: str, args: list[str]) -> None:
        monkeypatch.setenv("STUDIO_HOME", str(home))
        monkeypatch.setenv("COLUMNS", "140")
        monkeypatch.setenv("NO_COLOR", "1")
        res = runner.invoke(app, args)
        if res.exception is not None and not isinstance(res.exception, SystemExit):
            raise AssertionError(f"{key} crashed unexpectedly: {res.exception!r}\n{res.output}") from res.exception
        out[key] = {
            "exit_code": res.exit_code,
            "output": _normalize(res.output, home),
        }

    # 1. Empty home -> init + budget status empty + purge gc dry + run --demo
    home_empty = _setup_home(tmp_path, "empty")
    run_cmd(home_empty, "init", ["init"])
    run_cmd(home_empty, "budget_status_empty", ["budget", "status"])
    run_cmd(home_empty, "purge_gc_dry", ["purge", "gc"])
    run_cmd(home_empty, "run_demo", ["run", "--demo", "--profile", "sandbox", "--languages", "ar"])

    # 2. Seeded home -> all operator commands
    home = _setup_home(tmp_path, "seeded")
    _seed_rich_db(home)

    run_cmd(home, "budget_status_seeded", ["budget", "status"])
    run_cmd(home, "budget_reset", ["budget", "reset", "month", "2026-01", "--cap", "100"])
    run_cmd(home, "gates_list", ["gates", "list", "--run", "run-1"])
    run_cmd(home, "gates_show", ["gates", "show", "gat-1"])
    run_cmd(home, "gates_show_json", ["gates", "show", "gat-1", "--json"])
    run_cmd(home, "gates_approve", ["gates", "approve", "gat-1", "--note", "ok"])
    run_cmd(home, "gates_reject_g2_dry", ["gates", "reject", "gat-g2", "--shots", "1", "--reason", "fix"])
    run_cmd(home, "gates_reject_g2_yes", ["gates", "reject", "gat-g2", "--shots", "1", "--reason", "fix", "--yes"])
    run_cmd(home, "gates_reject_g3", ["gates", "reject", "gat-g3", "--deliverable", "del-1", "--reason", "resync"])
    run_cmd(home, "shot_list", ["shot", "list", "run-1"])
    run_cmd(home, "shot_regenerate_dry", ["shot", "regenerate", "run-1", "sht-1", "--stage", "keyframe", "--reason", "test"])
    run_cmd(home, "shot_regenerate_yes", ["shot", "regenerate", "run-1", "sht-1", "--stage", "keyframe", "--reason", "test", "--yes"])
    run_cmd(home, "narration_show", ["narration", "show", "ep-1"])
    run_cmd(home, "narration_edit", ["narration", "edit", "lin-1", "--text", "updated narration"])
    run_cmd(home, "bible_proposals", ["bible", "proposals"])
    run_cmd(home, "bible_show", ["bible", "show", "prp-1"])
    run_cmd(home, "bible_accept", ["bible", "accept", "prp-1"])
    run_cmd(home, "bible_reject", ["bible", "reject", "prp-2"])
    run_cmd(home, "bible_propose_dry", ["bible", "propose", "ep-1"])
    run_cmd(home, "bible_propose_yes", ["bible", "propose", "ep-1", "--yes"])
    run_cmd(home, "render_rebuild", ["render", "rebuild", "run-1", "--deliverable", "del-1"])
    run_cmd(home, "resume_cmd", ["resume", "run-halt"])
    run_cmd(home, "publish_mark_dry", ["publish", "mark", "del-1", "--url", "https://example.test/v1"])
    run_cmd(home, "publish_mark_yes", ["publish", "mark", "del-1", "--url", "https://example.test/v1", "--published-at", "2026-01-02T00:00:00Z", "--yes"])
    run_cmd(home, "purge_plan", ["purge", "plan", "--episode", "ep-1"])
    run_cmd(home, "purge_run_dry", ["purge", "run", "--episode", "ep-1"])
    return out


def test_svc_01_cli_golden_characterization(tmp_path, monkeypatch):
    """T-SVC-01: golden CLI output for every extracted command matches pre-extraction snapshots."""
    actual = _capture_commands(tmp_path, monkeypatch)
    if os.environ.get("STUDIO_RECORD_GOLDENS") == "1":
        GOLDENS_PATH.parent.mkdir(parents=True, exist_ok=True)
        GOLDENS_PATH.write_text(
            json.dumps(actual, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return
    expected = json.loads(GOLDENS_PATH.read_text(encoding="utf-8"))
    assert set(actual.keys()) == set(expected.keys())
    for key in expected:
        assert actual[key] == expected[key], f"golden mismatch for {key}"
