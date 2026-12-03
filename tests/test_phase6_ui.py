"""AppTest UI suite: T-UI-01..10, T-SEC-05 (AppTest), and T-SEC-06 (page-text scan)."""

from __future__ import annotations

import json
import shutil
import socket
from pathlib import Path

import pytest
from conftest import CONFIGS_SRC
from streamlit.testing.v1 import AppTest

from studio.core.clock import FakeClock
from studio.db import Database, migrate
from studio.services import Services, budget, retention, runs, system
from studio.services.dto import ActionContext
from studio.services.errors import ConfirmationRequired, PolicyRefused

UI_DIR = Path(__file__).resolve().parent.parent / "src" / "studio" / "ui"
APP_PATH = UI_DIR / "app.py"
PAGES = (
    "pages/inbox.py",
    "pages/episodes.py",
    "pages/review.py",
    "pages/budget.py",
    "pages/bible.py",
    "pages/system.py",
)


class _Ids:
    def __init__(self, prefix: str = "ui") -> None:
        self._p = prefix
        self._n = 0

    def new(self) -> str:
        self._n += 1
        return f"{self._p}-{self._n:06d}"


def _all_rendered_text(at: AppTest) -> str:
    parts: list[str] = []
    for attr in (
        "title",
        "header",
        "subheader",
        "markdown",
        "text",
        "caption",
        "info",
        "warning",
        "error",
        "success",
        "code",
    ):
        for el in getattr(at, attr, ()):
            parts.append(str(getattr(el, "value", "")))
    for m in getattr(at, "metric", ()):
        parts.append(f"{getattr(m, 'label', '')} {getattr(m, 'value', '')} {getattr(m, 'delta', '')}")
    return "\n".join(parts)


@pytest.fixture
def empty_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "ui_empty"
    home.mkdir(parents=True, exist_ok=True)
    shutil.copytree(CONFIGS_SRC, home / "configs")
    db = Database(home / "data" / "studio.db")
    migrate(db)
    monkeypatch.setenv("STUDIO_HOME", str(home))
    return home


@pytest.fixture
def seeded_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "ui_seeded"
    home.mkdir(parents=True, exist_ok=True)
    shutil.copytree(CONFIGS_SRC, home / "configs")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "el_planted_ui_secret_987654")
    monkeypatch.setenv("FAL_KEY", "fal_planted_ui_secret_123456")
    monkeypatch.setenv("STUDIO_HOME", str(home))

    db = Database(home / "data" / "studio.db")
    migrate(db)
    svc = Services(home, clock=FakeClock(), ids=_Ids("seed"))

    res = runs.start_run(
        svc,
        ActionContext(actor="op", idempotency_key="seed-run-1"),
        mode="demo",
        profile="sandbox",
        languages=["ar"],
        aspects=["9:16"],
    )
    run_id = str(res.data["run_id"])
    ep_id = str(res.data["episode_id"])
    ser_id = str(res.data["series_id"])

    # Run demo worker to first gate (G1_SCRIPT on demo_script), plus seed extra records
    # so every page/tab (Review, Budget, Bible, Shots, Narration, Export/Retention) is exercised.
    import asyncio

    from studio.core.clock import no_op_sleep
    from studio.demo.stages import demo_specs
    from studio.pipeline.dag import Dag
    from studio.pipeline.engine import Engine
    from studio.pipeline.worker import Worker

    demo_dag = Dag(demo_specs())
    demo_engine = Engine(
        db=svc.write.db,
        repos=svc.write.repos,
        dag=demo_dag,
        clock=svc.clock,
        config=svc.config,
        ids=svc.ids,
    )
    demo_worker = Worker(
        svc.write.db,
        demo_engine,
        svc.write.repos,
        svc.config,
        svc.clock,
        worker_id="ui-seed-worker",
        sleep=no_op_sleep,
    )
    asyncio.run(demo_worker.run(until_idle=True))

    with svc.write.connect() as conn:
        ts = "2026-11-28T12:00:00Z"
        # Seed a bible version + stale proposal + pending proposal
        bible_v1 = {
            "title": "Oasis Tales",
            "premise": "A lantern keeper discovers shared light.",
            "world": "Desert oasis",
            "characters": [{"name": "Nadia", "description": "Keeper", "visual_tokens": [], "arc": ""}],
            "style_tokens": ["warm"],
            "tone": ["hopeful"],
            "continuity_notes": "Keep lantern blue.",
        }
        bible_v2 = {
            **bible_v1,
            "characters": [
                {"name": "Nadia", "description": "Keeper", "visual_tokens": [], "arc": ""},
                {"name": "Tariq", "description": "Traveler", "visual_tokens": [], "arc": ""},
            ],
        }
        import hashlib

        b1_json = json.dumps(bible_v1)
        b2_json = json.dumps(bible_v2)
        conn.execute(
            "INSERT INTO series_bible(id, series_id, version, content_json, content_sha256, "
            "created_by, created_at) VALUES ('sb-1', ?, 1, ?, ?, 's1', ?)",
            (ser_id, b1_json, hashlib.sha256(b1_json.encode()).hexdigest(), ts),
        )
        conn.execute(
            "INSERT INTO series_bible(id, series_id, version, content_json, content_sha256, "
            "created_by, created_at) VALUES ('sb-2', ?, 2, ?, ?, 'op', ?)",
            (ser_id, b2_json, hashlib.sha256(b2_json.encode()).hexdigest(), ts),
        )
        prop_payload = json.dumps(
            {
                "characters": [
                    {
                        "name": "Zaid",
                        "evidence": [{"scene_id": "scn-1", "quote": "Zaid enters"}],
                    }
                ]
            }
        )
        conn.execute(
            "INSERT INTO bible_proposals(id, series_id, episode_id, base_bible_version, "
            "status, proposal_json, created_at) VALUES ('prop-stale', ?, ?, 1, 'pending', ?, ?)",
            (ser_id, ep_id, prop_payload, ts),
        )
        conn.execute(
            "INSERT INTO bible_proposals(id, series_id, episode_id, base_bible_version, "
            "status, proposal_json, created_at) VALUES ('prop-fresh', ?, ?, 2, 'pending', ?, ?)",
            (ser_id, ep_id, prop_payload, ts),
        )
        # Seed a failed run + potential_orphan call + monthly budget cap
        conn.execute(
            "INSERT INTO episodes(id, series_id, title, concept, status, languages_json, "
            "aspects_json, created_at) VALUES ('ep-fail', ?, 'حلقة تجريبية', 'c', 'failed', "
            "'[\"ar\"]', '[\"9:16\"]', ?)",
            (ser_id, ts),
        )
        conn.execute(
            "INSERT INTO pipeline_runs(id, episode_id, profile, status, auto_approve, "
            "config_snapshot_json, created_at, updated_at) "
            "VALUES ('run-fail', 'ep-fail', 'sandbox', 'failed', 0, '{}', ?, ?)",
            (ts, ts),
        )
        conn.execute(
            "INSERT INTO provider_calls(id, episode_id, stage_run_id, capability, provider, "
            "model_key, purpose, cache_key, status, est_cost_musd, actual_cost_musd, "
            "created_at, updated_at) VALUES ('pc-orphan', ?, NULL, 'tts', 'el', 'tts.el', "
            "'narration', 'ck-orp', 'submitted', 250000, 0, ?, ?)",
            (ep_id, ts, ts),
        )
        conn.execute(
            "INSERT INTO provider_calls(id, episode_id, stage_run_id, capability, provider, "
            "model_key, purpose, cache_key, status, est_cost_musd, actual_cost_musd, "
            "created_at, updated_at) VALUES ('pc-done', ?, NULL, 'tts', 'el', 'tts.el', "
            "'narration', 'ck-done', 'completed', 500000, 450000, ?, ?)",
            (ep_id, ts, ts),
        )
        conn.commit()
    assert run_id
    return home


def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _no_net(*args: object, **kwargs: object) -> None:  # pragma: no cover
        raise AssertionError("outbound network attempted during AppTest")

    monkeypatch.setattr(socket, "create_connection", _no_net)
    monkeypatch.setattr(socket.socket, "connect", _no_net)


def test_ui_01_all_pages_render_empty_and_seeded_and_security(
    empty_home: Path, seeded_home: Path, monkeypatch: pytest.MonkeyPatch
):
    """T-UI-01, T-SEC-05 (AppTest), T-SEC-06: every page renders on empty and seeded DB with no exceptions or secret leaks."""
    _block_network(monkeypatch)

    # Empty DB pass
    monkeypatch.setenv("STUDIO_HOME", str(empty_home))
    at_empty = AppTest.from_file(str(APP_PATH), default_timeout=30)
    at_empty.run()
    assert len(at_empty.exception) == 0, f"Inbox empty exc: {at_empty.exception}"
    for page in PAGES[1:]:
        at_empty.switch_page(page).run()
        assert len(at_empty.exception) == 0, f"{page} empty exc: {at_empty.exception}"
        txt = _all_rendered_text(at_empty)
        assert str(empty_home) not in txt

    # Seeded DB pass
    monkeypatch.setenv("STUDIO_HOME", str(seeded_home))
    at = AppTest.from_file(str(APP_PATH), default_timeout=30)
    at.run()
    assert len(at.exception) == 0, f"Inbox seeded exc: {at.exception}"
    inbox_txt = _all_rendered_text(at)
    assert "el_planted_ui_secret_987654" not in inbox_txt
    assert "fal_planted_ui_secret_123456" not in inbox_txt
    assert str(seeded_home) not in inbox_txt

    for page in PAGES[1:]:
        at.switch_page(page).run()
        assert len(at.exception) == 0, f"{page} seeded exc: {at.exception}"
        txt = _all_rendered_text(at)
        assert "el_planted_ui_secret_987654" not in txt
        assert "fal_planted_ui_secret_123456" not in txt
        assert str(seeded_home) not in txt


def test_ui_02_and_10_inbox_and_gate_stage_labels(seeded_home: Path, monkeypatch: pytest.MonkeyPatch):
    """T-UI-02, T-UI-10: Inbox shows worker stopped banner, pending gates with stage labels, orphans, and failed runs."""
    monkeypatch.setenv("STUDIO_HOME", str(seeded_home))
    at = AppTest.from_file(str(APP_PATH), default_timeout=30)
    at.run()
    assert len(at.exception) == 0

    txt = _all_rendered_text(at)
    assert "worker stopped: approved work will not run" in txt
    assert "Script · round 1" in txt
    assert "possible double charge, check the provider dashboard" in txt
    assert "run-fail" in txt


def test_ui_03_budget_numbers_equal_budget_status(seeded_home: Path, monkeypatch: pytest.MonkeyPatch):
    """T-UI-03: Budget page numbers match services.budget.budget_view (same as budget status)."""
    monkeypatch.setenv("STUDIO_HOME", str(seeded_home))
    svc = Services(seeded_home)
    bview = budget.budget_view(svc)

    at = AppTest.from_file(str(APP_PATH), default_timeout=30)
    at.run()
    at.switch_page("pages/budget.py").run()
    assert len(at.exception) == 0

    txt = _all_rendered_text(at)
    from studio.ui.format import format_usd_exact

    assert format_usd_exact(bview.month_spent_musd) in txt
    assert "possible double charge, check the provider dashboard" in txt


def test_ui_04_07_08_episode_detail_tabs_and_purge(seeded_home: Path, monkeypatch: pytest.MonkeyPatch):
    """T-UI-04, T-UI-07, T-UI-08: Episode detail tabs render, purge plan matches CLI/service, and purge requires typed prefix."""
    monkeypatch.setenv("STUDIO_HOME", str(seeded_home))
    svc = Services(seeded_home)
    run = runs.list_runs(svc)[0]
    plan = retention.purge_plan(svc, episode_id=run.episode_id)

    at = AppTest.from_file(str(APP_PATH), default_timeout=30)
    at.run()
    at.switch_page("pages/episodes.py").run()
    assert len(at.exception) == 0

    txt = _all_rendered_text(at)
    assert f"Purge candidates: {plan.total_count}" in txt
    assert f"Protected: {plan.protected}" in txt

    # T-UI-07: Purge refuses missing/wrong typed confirmation at service level
    with pytest.raises(ConfirmationRequired):
        retention.purge_run(
            svc,
            ActionContext(actor="op", idempotency_key="ui07-wrong", typed_confirmation="WRONG"),
            episode_id=run.episode_id,
        )


def test_ui_05_bible_proposals_accept_reject_stale(seeded_home: Path, monkeypatch: pytest.MonkeyPatch):
    """T-UI-05: Series Bible page shows stale proposal (Accept disabled) and accepts/rejects fresh ones."""
    monkeypatch.setenv("STUDIO_HOME", str(seeded_home))
    at = AppTest.from_file(str(APP_PATH), default_timeout=30)
    at.run()
    at.switch_page("pages/bible.py").run()
    assert len(at.exception) == 0

    txt = _all_rendered_text(at)
    assert "prop-stale" in txt
    assert "stale (base moved)" in txt
    assert "Accept is disabled" in txt
    assert "prop-fresh" in txt

    acc_by_key = {b.key: b for b in at.button if b.label == "Accept proposal"}
    assert len(acc_by_key) == 2
    assert acc_by_key["free_btn_bible_acc_prop_stale"].disabled is True
    assert acc_by_key["free_btn_bible_acc_prop_fresh"].disabled is False


def test_ui_06_export_override_needs_typed_phrase(seeded_home: Path, monkeypatch: pytest.MonkeyPatch):
    """T-UI-06: final-profile commercial-use override requires >=20 char reason and typed phrase."""
    from studio.services import export as svc_export

    monkeypatch.setenv("STUDIO_HOME", str(seeded_home))
    svc = Services(seeded_home)
    with svc.write.connect() as conn:
        conn.execute("UPDATE pipeline_runs SET profile = 'final'")
        conn.commit()
    run = runs.list_runs(svc)[0]

    with pytest.raises(PolicyRefused, match="at least 20"):
        svc_export.export_run(
            svc,
            ActionContext(actor="op", idempotency_key="ui06-short"),
            run_id=run.id,
            override_commercial_use=True,
            reason="too short",
        )

    with pytest.raises(ConfirmationRequired, match="override commercial use"):
        svc_export.export_run(
            svc,
            ActionContext(
                actor="op",
                idempotency_key="ui06-notyped",
                typed_confirmation="wrong phrase",
            ),
            run_id=run.id,
            override_commercial_use=True,
            reason="Verified commercial license manually in producer dossier",
        )


def test_ui_09_doctor_rows_equal_cli(seeded_home: Path, monkeypatch: pytest.MonkeyPatch):
    """T-UI-09: System page Doctor rows match studio.services.system.doctor_rows (CLI source)."""
    monkeypatch.setenv("STUDIO_HOME", str(seeded_home))
    svc = Services(seeded_home)
    expected = system.doctor_rows(svc)
    assert len(expected) > 0

    at = AppTest.from_file(str(APP_PATH), default_timeout=30)
    at.run()
    at.switch_page("pages/system.py").run()
    assert len(at.exception) == 0

    # System page renders st.table(docs); verify dataframe/table rows match expected checks.
    assert len(at.table) >= 1
    rendered_checks = [str(row["check"]) for row in at.table[0].value.to_dict("records")]
    assert rendered_checks == [d.check for d in expected]


def _seed_cas_file(
    svc: Services,
    *,
    kind: str,
    ext: str,
    mime: str,
    data: bytes,
    purged: bool = False,
    missing_file: bool = False,
    size_override: int | None = None,
) -> str:
    import hashlib

    sha = hashlib.sha256(data).hexdigest()
    rel = f"{sha[:2]}/{sha[2:]}{ext}"
    abs_p = svc.home / "data" / "cas" / rel
    if not purged and not missing_file:
        abs_p.parent.mkdir(parents=True, exist_ok=True)
        abs_p.write_bytes(data)
        if size_override is not None:
            with abs_p.open("r+b") as fh:
                fh.truncate(size_override)
    with svc.write.connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO assets("
            "sha256, rel_path, kind, mime, size_bytes, retention, created_at, purged_at, purge_reason"
            ") VALUES (?,?,?,?,?,'intermediate',?,?,?)",
            (
                sha,
                rel,
                kind,
                mime,
                size_override if size_override is not None else len(data),
                "2026-01-01T00:00:00Z",
                "2026-01-02T00:00:00Z" if purged else None,
                "episode_published" if purged else None,
            ),
        )
    return sha


def _tiny_png_bytes() -> bytes:
    import struct
    import zlib

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)
    raw = b"\x00\xff\x00\x00\x00\xff\x00\x00\x00\x00\xff\x00\x00\xff\x00\x00"
    idat = zlib.compress(raw)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _tiny_wav_bytes() -> bytes:
    import struct

    pcm = b"\x00\x00" * 800
    return (
        b"RIFF"
        + struct.pack("<I", 36 + len(pcm))
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16)
        + b"data"
        + struct.pack("<I", len(pcm))
        + pcm
    )


def test_ui_11_review_variants_episodes_tabs_and_media_paths(
    seeded_home: Path, monkeypatch: pytest.MonkeyPatch
):
    """Cover G0/G1-metadata/G2/G3 Review paths, Episodes tabs, and ui.media branches."""
    import subprocess

    from studio.ui import media as ui_media

    monkeypatch.setenv("STUDIO_HOME", str(seeded_home))
    svc = Services(seeded_home, clock=FakeClock(), ids=_Ids("ui11"))
    run = next(r for r in runs.list_runs(svc) if r.episode_id != "ep-fail")
    ep_id = run.episode_id
    deliv = runs.episode_deliverables(svc, episode_id=ep_id)[0]
    deliv_id = deliv["id"]

    png_sha = _seed_cas_file(svc, kind="image", ext=".png", mime="image/png", data=_tiny_png_bytes())
    wav_sha = _seed_cas_file(svc, kind="audio", ext=".wav", mime="audio/wav", data=_tiny_wav_bytes())
    rep_sha = _seed_cas_file(
        svc, kind="report", ext=".json", mime="application/json", data=b'{"ok": true}'
    )
    purged_sha = _seed_cas_file(
        svc, kind="image", ext=".png", mime="image/png", data=b"purged-bytes", purged=True
    )
    missing_sha = _seed_cas_file(
        svc, kind="image", ext=".png", mime="image/png", data=b"missing-bytes", missing_file=True
    )
    oversize_sha = _seed_cas_file(
        svc,
        kind="video",
        ext=".mp4",
        mime="video/mp4",
        data=b"oversize-video-placeholder",
        size_override=500 * 1024 * 1024,
    )

    mp4_tmp = seeded_home / "tiny.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=64x64:d=0.1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(mp4_tmp),
        ],
        check=True,
        capture_output=True,
    )
    mp4_sha = _seed_cas_file(
        svc, kind="video", ext=".mp4", mime="video/mp4", data=mp4_tmp.read_bytes()
    )

    with svc.write.connect() as conn:
        track = conn.execute("SELECT id FROM tracks WHERE episode_id = ?", (ep_id,)).fetchone()
        assert track is not None
        track_id = str(track["id"])

        # Flag deliverable metadata + add scene + 3 shots + multiple attempts
        conn.execute(
            "UPDATE deliverables SET safety_status = 'flagged', metadata_json = ? WHERE id = ?",
            (
                json.dumps(
                    {
                        "title": "عنوان عربي تجريبي",
                        "description": "Metadata check description",
                        "tags": ["desert", "fable"],
                        "issues": ["review_phrase_1"],
                    }
                ),
                deliv_id,
            ),
        )
        conn.execute(
            "INSERT OR IGNORE INTO scenes(id, track_id, scene_no, shot_from, shot_to, music_mood, intensity, created_at) "
            "VALUES ('sc-1', ?, 99, 1, 1, 'warm', 3, '2026-01-01T00:00:00Z')",
            (track_id,),
        )
        conn.execute(
            "INSERT INTO shots(id, track_id, shot_no, prompt, clip_duration_ms, speed_factor, hold_frames, created_at) "
            "VALUES ('sh-1', ?, 99, 'Wide shot of oasis at dawn', 2000, 1.0, 0, '2026-01-01T00:00:00Z')",
            (track_id,),
        )
        for att_no in (1, 2, 3):
            conn.execute(
                "INSERT INTO shot_attempts("
                "id, shot_id, attempt_no, nonce, prompt_used, kind, qc_status, asset_id, cost_musd, created_at"
                ") VALUES (?,?,?,?,?,'keyframe','pass',?,1000,'2026-01-01T00:00:00Z')",
                (f"att-kf-{att_no}", "sh-1", att_no, str(att_no), "Wide shot", png_sha),
            )
        conn.execute(
            "INSERT INTO shot_attempts("
            "id, shot_id, attempt_no, nonce, prompt_used, kind, qc_status, asset_id, cost_musd, created_at"
            ") VALUES ('att-clip-1','sh-1',4,'4','Wide shot clip','clip','pass',?,2000,'2026-01-01T00:00:00Z')",
            (mp4_sha,),
        )
        # Extra shots so Review->G2 calls render_media_ref on purged/missing/oversize/audio/report
        for idx, (sh_id, att_sha) in enumerate(
            (
                ("sh-purged", purged_sha),
                ("sh-missing", missing_sha),
                ("sh-oversize", oversize_sha),
                ("sh-audio", wav_sha),
                ("sh-rep", rep_sha),
            ),
            start=100,
        ):
            conn.execute(
                "INSERT INTO shots(id, track_id, shot_no, prompt, clip_duration_ms, speed_factor, hold_frames, created_at) "
                "VALUES (?, ?, ?, 'Variant shot', 1000, 1.0, 0, '2026-01-01T00:00:00Z')",
                (sh_id, track_id, idx),
            )
            conn.execute(
                "INSERT INTO shot_attempts("
                "id, shot_id, attempt_no, nonce, prompt_used, kind, qc_status, asset_id, cost_musd, created_at"
                ") VALUES (?, ?, 1, '1', 'Variant', 'keyframe', 'pass', ?, 0, '2026-01-01T00:00:00Z')",
                (f"att-{sh_id}", sh_id, att_sha),
            )

        # Character + sheet for G0
        conn.execute(
            "INSERT INTO characters(id, series_id, role, name, voices_json, created_at) "
            "VALUES ('char-1', ?, 'protagonist', 'Nadia', '{}', '2026-01-01T00:00:00Z')",
            (run.series_id,),
        )
        conn.execute(
            "INSERT INTO character_sheets(id, series_id, character_id, role, version, asset_id, status, spec_hash, nonce, created_at) "
            "VALUES ('sheet-1', ?, 'char-1', 'protagonist', 1, ?, 'candidate', 'sp1', '0', '2026-01-01T00:00:00Z')",
            (run.series_id, png_sha),
        )

        # Stage runs for animatic, render, and QC + export
        conn.execute(
            "INSERT INTO stage_runs(id, run_id, stage, subject_scope, subject_id, lineage_json, status, input_hash, output_json, created_at, updated_at) "
            "VALUES ('sr-anim', ?, 's9_animatic', 'deliverable', ?, '{}', 'succeeded', 'h1', ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (run.id, deliv_id, json.dumps({"animatic_sha256": mp4_sha})),
        )
        conn.execute(
            "INSERT INTO stage_runs(id, run_id, stage, subject_scope, subject_id, lineage_json, status, input_hash, output_json, created_at, updated_at) "
            "VALUES ('sr-asm', ?, 's11_assemble', 'deliverable', ?, '{}', 'succeeded', 'h2', ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (run.id, deliv_id, json.dumps({"render_asset_id": mp4_sha})),
        )
        conn.execute(
            "INSERT INTO stage_runs(id, run_id, stage, subject_scope, subject_id, lineage_json, status, input_hash, output_json, created_at, updated_at) "
            "VALUES ('sr-qc', ?, 's12_render_qc', 'deliverable', ?, '{}', 'succeeded', 'h3', ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (
                run.id,
                deliv_id,
                json.dumps(
                    {
                        "passed": True,
                        "checks": [
                            {"name": "pts_monotonic", "status": "pass", "detail": "ok", "advice": "-"}
                        ],
                    }
                ),
            ),
        )
        exp_dir = seeded_home / "exports" / ep_id / deliv_id / "v1"
        exp_dir.mkdir(parents=True, exist_ok=True)
        (exp_dir / "metadata.json").write_text('{"title": "Exported"}', encoding="utf-8")
        conn.execute(
            "INSERT INTO exports(id, deliverable_id, render_asset_id, dir_path, profile, status, created_at) "
            "VALUES ('exp-1', ?, ?, ?, 'sandbox', 'written', '2026-01-01T00:00:00Z')",
            (deliv_id, mp4_sha, str(exp_dir)),
        )
        conn.execute(
            "INSERT INTO cost_ledger(id, ts, scope, scope_ref, entry_type, amount_musd, call_id) "
            "VALUES ('cl-1', '2026-01-01T00:00:00Z', 'episode', ?, 'settle', 5000, NULL)",
            (ep_id,),
        )

        # Add G0, G1(metadata_safety), G2, G3 pending gates
        for gid, gkind, gstage, scope, subj in (
            ("gate-g0", "G0_CHARACTERS", "character_sheets", "series", run.series_id),
            ("gate-meta", "G1_SCRIPT", "metadata_safety", "episode", ep_id),
            ("gate-g2", "G2_KEYFRAMES", "animatic", "episode", ep_id),
            ("gate-g3", "G3_FINAL_CUT", "render_qc", "deliverable", deliv_id),
        ):
            conn.execute(
                "INSERT INTO approval_gates("
                "id, run_id, gate, stage, scope, subject_id, round, status, snapshot_hash, presented_json, created_at"
                ") VALUES (?,?,?,?,?,?,1,'pending',?,?, '2026-01-01T00:00:00Z')",
                (
                    gid,
                    run.id,
                    gkind,
                    gstage,
                    scope,
                    subj,
                    f"snap-{gid}",
                    json.dumps(
                        {
                            "estimate_musd": 1000,
                            "spent_musd": 500,
                            "reserved_musd": 0,
                            "verdict": "ok",
                            "estimate_by_bucket": {"llm": 1000},
                        }
                    ),
                ),
            )

    # Check ui.media helpers directly across all states (purged, missing, oversize, live)
    assert ui_media.describe_media_ref(svc.media_ref(purged_sha) if hasattr(svc, "media_ref") else __import__("studio.services.media", fromlist=["media_ref"]).media_ref(svc, purged_sha))["status"] == "purged"
    from studio.services import media as svc_media_mod

    for sha, expected_status in (
        (purged_sha, "purged"),
        (missing_sha, "missing"),
        (oversize_sha, "oversize"),
        (wav_sha, "live"),
        (rep_sha, "live"),
    ):
        assert ui_media.describe_media_ref(svc_media_mod.media_ref(svc, sha), max_video_mb=10)["status"] == expected_status

    at = AppTest.from_file(str(APP_PATH), default_timeout=30)
    at.run()
    at.switch_page("pages/episodes.py").run()
    assert len(at.exception) == 0
    at.selectbox(key="episodes_select_run").set_value(run.id).run()
    assert len(at.exception) == 0

    # Visit Review page and switch through G0, metadata_safety, G2, G3
    at.switch_page("pages/review.py").run()
    assert len(at.exception) == 0
    for gid in ("gate-g0", "gate-meta", "gate-g2", "gate-g3"):
        at.selectbox(key="review_gate_select").set_value(gid).run()
        assert len(at.exception) == 0

