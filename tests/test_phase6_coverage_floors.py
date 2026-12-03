"""Phase 6 H6.3 / T-COV-02 / T-CI-03 coverage floor & CI wiring tests."""

from __future__ import annotations

import asyncio
import json
import struct
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from conftest import PAID_MOCK_PRICES, make_home

from studio.config.loader import load_all
from studio.config.registry import MediaSpec, ModelEntry, Per1mTokens
from studio.core.clock import FakeClock
from studio.db import Database, migrate
from studio.domain.errors import ConfigError, PermanentProviderError, TransientProviderError
from studio.pipeline import qc_render
from studio.providers.base import LLMRequest
from studio.providers.factory import build_provider
from studio.providers.openai_llm import OpenAILLMProvider
from studio.services import (
    Services,
    bible,
    budget,
    export,
    media,
    narration,
    redact,
    retention,
    runs,
    shots,
    system,
)
from studio.services._runtime import run_coro
from studio.services.dto import ActionContext
from studio.services.errors import (
    ConfirmationRequired,
    NotFound,
    PolicyRefused,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class _Ids:
    def __init__(self, prefix: str = "cov") -> None:
        self._p = prefix
        self._n = 0

    def new(self) -> str:
        self._n += 1
        return f"{self._p}-{self._n:06d}"


def test_cov_02_floors_include_all_phase6_targets():
    """T-COV-02: coverage_floors.json includes H6.3 targets, services/*, and ui/* floors."""
    floors_data = json.loads((REPO_ROOT / "coverage_floors.json").read_text(encoding="utf-8"))
    by_glob = {rule["glob"]: rule["floor"] for rule in floors_data["floors"]}
    assert by_glob["src/studio/pipeline/qc_render.py"] >= 88.0
    assert by_glob["src/studio/providers/factory.py"] >= 85.0
    assert by_glob["src/studio/db/migrate.py"] >= 85.0
    assert by_glob["src/studio/providers/openai_llm.py"] >= 85.0
    assert by_glob["src/studio/services/*.py"] >= 90.0
    for helper in ("rtl", "redact", "format", "media", "theme"):
        assert by_glob[f"src/studio/ui/{helper}.py"] >= 90.0
    assert by_glob["src/studio/ui/pages/*.py"] >= 75.0


def test_ci_03_workflow_installs_ui_and_enforces_phase6_roots():
    """T-CI-03: CI installs .[dev,providers,ui], checks all mandatory test IDs, and covers studio.services + studio.ui."""
    ci = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    steps = ci["jobs"]["test"]["steps"]
    runs_str = "\n".join(str(s.get("run", "")) for s in steps)
    assert ".[dev,providers,ui]" in runs_str
    assert "check_test_ids.py" in runs_str
    assert "--phase phase5" not in runs_str
    assert "--cov=studio.services" in runs_str
    assert "--cov=studio.ui" in runs_str
    assert "--cov-fail-under=91" in runs_str
    assert "check_coverage_floors.py" in runs_str


def test_provider_factory_and_openai_llm_branches(tmp_path, monkeypatch):
    """Cover providers/factory.py and providers/openai_llm.py branches for H6.3 floors."""
    home = make_home(tmp_path, filename="prov_cov")
    monkeypatch.setenv("STUDIO_HOME", str(home))
    cfg = load_all(home)

    # Real bindings + capability mismatch + unknown provider + bad mock capability
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-12345678")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ak-test-12345678")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "el-test-12345678")
    monkeypatch.setenv("FAL_KEY", "fal-test-12345678")

    openai_entry = ModelEntry(
        provider="openai",
        capability="llm",
        model_id="gpt-4o-mini",
        pricing=Per1mTokens(unit="per_1m_tokens", in_usd=Decimal("0.1"), out_usd=Decimal("0.2")),
    )
    assert isinstance(build_provider(openai_entry, settings=cfg.settings), OpenAILLMProvider)

    bad_openai = openai_entry.model_copy(update={"capability": "tts"})
    with pytest.raises(ConfigError, match="only supports capability 'llm'"):
        build_provider(bad_openai, settings=cfg.settings)

    tts_entry = ModelEntry(
        provider="elevenlabs",
        capability="tts",
        model_id="eleven_multilingual_v2",
        pricing=Per1mTokens(unit="per_1m_tokens", in_usd=Decimal("0.1"), out_usd=Decimal("0.2")),
    )
    tts_bad = tts_entry.model_copy(update={"capability": "llm"})
    with pytest.raises(ConfigError, match="only supports capability 'tts'"):
        build_provider(tts_bad, settings=cfg.settings)
    assert build_provider(tts_entry, settings=cfg.settings) is not None

    fal_img = ModelEntry(
        provider="fal",
        capability="image_reference_generate",
        model_id="fal-ai/flux/dev",
        endpoint_id="fal-ai/flux/dev",
        media=MediaSpec(),
        pricing=Per1mTokens(unit="per_1m_tokens", in_usd=Decimal("0.1"), out_usd=Decimal("0.2")),
    )
    fal_vid = fal_img.model_copy(update={"capability": "image_to_video"})
    fal_bad = fal_img.model_copy(update={"capability": "tts"})
    assert build_provider(fal_img, settings=cfg.settings) is not None
    assert build_provider(fal_vid, settings=cfg.settings) is not None
    with pytest.raises(ConfigError, match="image/video"):
        build_provider(fal_bad, settings=cfg.settings)

    # Also cover _build_mock across all 4 mock capabilities
    for cap in ("llm", "tts", "image_reference_generate", "image_to_video"):
        mock_entry = ModelEntry(
            provider="mock",
            capability=cap,
            simulated=True,
            pricing=Per1mTokens(unit="per_1m_tokens", in_usd=Decimal("0"), out_usd=Decimal("0")),
        )
        assert build_provider(mock_entry, settings=cfg.settings) is not None

    unknown = fal_img.model_copy(update={"provider": "nonexistent"})
    with pytest.raises(ConfigError, match="unknown provider"):
        build_provider(unknown, settings=cfg.settings)

    bad_mock = fal_img.model_copy(update={"provider": "mock", "capability": "bogus"})
    with pytest.raises(ConfigError, match="no mock provider"):
        build_provider(bad_mock, settings=cfg.settings)

    # OpenAI adapter error mapping & client construction branches
    no_model = ModelEntry(
        provider="openai",
        capability="llm",
        model_id=None,
        pricing=Per1mTokens(unit="per_1m_tokens", in_usd=Decimal("0.1"), out_usd=Decimal("0.2")),
    )
    with pytest.raises(ConfigError, match="model_id"):
        OpenAILLMProvider(no_model)

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    prov_no_key = OpenAILLMProvider(openai_entry)
    with pytest.raises(ConfigError, match="OPENAI_API_KEY"):
        prov_no_key._get_client()

    class _FakeCompletions:
        def __init__(self, mode: str) -> None:
            self.mode = mode

        async def create(self, **kwargs):
            if self.mode == "timeout":
                class APITimeoutError(Exception):
                    pass
                raise APITimeoutError("timed out")
            if self.mode == "rate":
                class RateLimitErr(Exception):
                    status_code = 429
                raise RateLimitErr("429")
            if self.mode == "perm":
                class BadReqErr(Exception):
                    status_code = 400
                raise BadReqErr("400")
            if self.mode == "teapot":
                class TeapotErr(Exception):
                    status_code = 418
                raise TeapotErr("418")
            if self.mode == "redir":
                class RedirErr(Exception):
                    status_code = 302
                raise RedirErr("302")
            if self.mode == "goodjson":
                msg = SimpleNamespace(content='{"ok": true}')
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=msg)],
                    usage=SimpleNamespace(prompt_tokens=2, completion_tokens=3),
                    id="id2",
                    model="gpt-4o-mini",
                )
            if self.mode == "empty":
                return SimpleNamespace(choices=[], usage=None, id="1", model="m")
            if self.mode == "badjson":
                msg = SimpleNamespace(content="not-json")
                return SimpleNamespace(choices=[SimpleNamespace(message=msg)], usage=None, id="1", model="m")
            msg = SimpleNamespace(content="plain text ok")
            return SimpleNamespace(
                choices=[SimpleNamespace(message=msg)],
                usage=SimpleNamespace(prompt_tokens=3, completion_tokens=4),
                id="id1",
                model="gpt-4o-mini",
            )

    def _client(mode: str) -> Any:
        return SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions(mode)))

    req_txt = LLMRequest(system="s", prompt="p", expect_json=False)
    res_txt = asyncio.run(OpenAILLMProvider(openai_entry, client=_client("ok")).complete(req_txt))
    assert res_txt.text == "plain text ok"
    assert res_txt.parsed_json is None

    with pytest.raises(TransientProviderError):
        asyncio.run(OpenAILLMProvider(openai_entry, client=_client("timeout")).complete(req_txt))
    with pytest.raises(TransientProviderError):
        asyncio.run(OpenAILLMProvider(openai_entry, client=_client("rate")).complete(req_txt))
    with pytest.raises(PermanentProviderError):
        asyncio.run(OpenAILLMProvider(openai_entry, client=_client("perm")).complete(req_txt))
    with pytest.raises(PermanentProviderError):
        asyncio.run(OpenAILLMProvider(openai_entry, client=_client("teapot")).complete(req_txt))
    with pytest.raises(TransientProviderError):
        asyncio.run(OpenAILLMProvider(openai_entry, client=_client("redir")).complete(req_txt))
    json_res = asyncio.run(
        OpenAILLMProvider(openai_entry, client=_client("goodjson")).complete(
            LLMRequest(system="s", prompt="p", expect_json=True)
        )
    )
    assert json_res.parsed_json == {"ok": True}
    with pytest.raises(TransientProviderError, match="empty"):
        asyncio.run(OpenAILLMProvider(openai_entry, client=_client("empty")).complete(req_txt))
    with pytest.raises(PermanentProviderError):
        asyncio.run(
            OpenAILLMProvider(openai_entry, client=_client("badjson")).complete(
                LLMRequest(system="s", prompt="p", expect_json=True)
            )
        )


def test_qc_render_edge_branches(tmp_path, monkeypatch):
    """Cover qc_render.py box parsing, rational fps, upstream QC parsing, and error branches."""
    # 64-bit box size, size==0 box, invalid box, empty file
    box_file = tmp_path / "boxes.mp4"
    # ftyp (16 bytes), then 64-bit box (size=1 -> 16 bytes), then size=0 box (8 bytes)
    ftyp = struct.pack(">I4s", 16, b"ftyp") + (b"\x00" * 8)
    wide = struct.pack(">I4sQ", 1, b"mdat", 16)
    tail = struct.pack(">I4s", 0, b"free")
    box_file.write_bytes(ftyp + wide + tail)
    boxes = qc_render.top_level_boxes(box_file)
    assert [b[0] for b in boxes] == ["ftyp", "mdat", "free"]
    assert qc_render.faststart_ok(boxes) is False

    # Non-mp4 file fails container check early without probing
    mkv = tmp_path / "wrong.mkv"
    mkv.write_bytes(b"not-an-mp4")
    from conftest import make_home

    from studio.config.loader import load_all
    from studio.config.presets import ExportPreset

    q_home = make_home(tmp_path, filename="qcr_home")
    monkeypatch.setenv("STUDIO_HOME", str(q_home))
    q_cfg = load_all(q_home)
    preset = ExportPreset.model_validate(
        {
            "aspect": "9:16",
            "width": 1080,
            "height": 1920,
            "fps": 24,
            "video": {"maxrate_k": 8000, "bufsize_k": 12000},
            "audio": {"codec": "aac", "bitrate_k": 192, "sample_rate": 48000, "channels": 2},
            "limits": {"max_duration_s": 60},
        }
    )
    rep = asyncio.run(
        qc_render.run_render_qc(mkv, settings=q_cfg.settings, preset=preset, expected_frames=24)
    )
    assert rep.status == "fail"

    bad_box = tmp_path / "bad.mp4"
    bad_box.write_bytes(struct.pack(">I4s", 4, b"ftyp"))
    with pytest.raises(Exception, match="invalid box"):
        qc_render.top_level_boxes(bad_box)

    trunc_box = tmp_path / "trunc.mp4"
    trunc_box.write_bytes(struct.pack(">I4s", 1, b"ftyp") + b"\x00")
    with pytest.raises(Exception, match="truncated"):
        qc_render.top_level_boxes(trunc_box)

    empty_box = tmp_path / "empty.mp4"
    empty_box.write_bytes(b"")
    with pytest.raises(Exception, match="no ISO-BMFF"):
        qc_render.top_level_boxes(empty_box)

    assert qc_render._parse_rational(None) is None
    assert qc_render._parse_rational("bad/val") is None
    assert qc_render._parse_rational("24000/1001") == pytest.approx(23.976, abs=0.01)
    assert qc_render._stream_qc_status({"qc_status": "pass"}) == "pass"
    assert qc_render._stream_qc_status({"qc": {"status": "warn"}}) == "warn"
    assert qc_render._stream_qc_status({}) is None


def test_services_edge_coverage_for_floors(tmp_path, monkeypatch):
    """Cover remaining branches across studio.services.* to clear the 90% floor."""
    home = make_home(
        tmp_path,
        registry_overrides=PAID_MOCK_PRICES,
        settings_overrides={"budgets": {"default_episode_cap_usd": 100.0}},
        filename="svc_cov",
    )
    monkeypatch.setenv("STUDIO_HOME", str(home))
    (home / ".env").write_text("EXTRA_SECRET_TOKEN=verysecret_token_9911\n", encoding="utf-8")
    db = Database(home / "data" / "studio.db")
    migrate(db)
    clock = FakeClock()
    ids = _Ids("scov")
    svc = Services(home, clock=clock, ids=ids)

    # _runtime.run_coro inside an already running event loop
    async def _inside_loop() -> int:
        async def _inner() -> int:
            return 42
        return run_coro(_inner())

    assert asyncio.run(_inside_loop()) == 42

    # redact extra branches
    red = redact.redact_text(
        f"secret verysecret_token_9911 at {home}/foo https://cdn.test/a?sig=xyz",
        home=home,
    )
    assert "verysecret_token_9911" not in red
    assert "sig=xyz" not in red
    assert str(home) not in red

    # runs: create_run_preview (demo + production) + start_run validation + episode_script + resume_run
    demo_prev = runs.create_run_preview(svc, mode="demo", profile="sandbox")
    assert demo_prev.estimate_musd == 0
    prod_prev = runs.create_run_preview(svc, mode="production", profile="draft", languages=["ar"], aspects=["9:16"])
    assert prod_prev.estimate_musd > 0

    with pytest.raises(PolicyRefused):
        runs.create_run_preview(svc, mode="bogus", profile="sandbox")
    with pytest.raises(PolicyRefused):
        runs.create_run_preview(svc, mode="production", profile="sandbox")
    with pytest.raises(PolicyRefused):
        runs.start_run(svc, ActionContext(actor="op", idempotency_key="r1"), mode="demo", profile="final", auto_approve=True)
    with pytest.raises(PolicyRefused):
        runs.start_run(svc, ActionContext(actor="op", idempotency_key="r2"), mode="demo", profile="sandbox", source_kind="adaptation")
    with pytest.raises(PolicyRefused):
        runs.start_run(svc, ActionContext(actor="op", idempotency_key="r3"), mode="production", profile="draft", allow_paid_llm=False, concept="c")

    assert retention.gc_plan(svc).blocked_reason is None
    gc_res = retention.gc_run(svc, ActionContext(actor="op", idempotency_key="gc-dry"), dry_run=True)
    assert gc_res.status == "succeeded"

    started = runs.start_run(
        svc,
        ActionContext(actor="op", idempotency_key="r-ok"),
        mode="demo",
        profile="sandbox",
        languages=["ar"],
        aspects=["9:16"],
    )
    run_id = str(started.data["run_id"])
    ep_id = str(started.data["episode_id"])
    deliv_id = str(started.data["deliverables"][0])
    ser_id = str(started.data["series_id"])

    assert runs.episode_script(svc, episode_id=ep_id)["deliverables"][0]["id"] == deliv_id
    with pytest.raises(NotFound):
        runs.resume_run(svc, ActionContext(actor="op", idempotency_key="res-missing"), run_id="missing")

    # media: missing stage_runs return missing dicts
    assert media.animatic_view(svc, run_id, deliv_id)["status"] == "missing"
    assert media.render_view(svc, run_id, deliv_id)["status"] == "missing"
    assert media.qc_view(svc, run_id, deliv_id)["status"] == "missing"

    # shots: list_shots, attempt_history, regenerate_preview (empty / unknown)
    assert shots.list_shots(svc, episode_id=ep_id) == []
    with pytest.raises(NotFound):
        shots.list_shots(svc, episode_id="nope")
    with pytest.raises(NotFound):
        shots.attempt_history(svc, shot_id="nope")
    with pytest.raises(PolicyRefused):
        shots.regenerate_preview(svc, run_id=run_id, shot_ids=[], kind="keyframe")

    # retention: validate_publish_url errors, gc_plan/gc_run dry_run, authorize_repay
    with pytest.raises(PolicyRefused):
        retention.validate_publish_url("ftp://bad.test/a")
    with pytest.raises(PolicyRefused):
        retention.validate_publish_url("https://bad.test/a b")
    with pytest.raises(PolicyRefused):
        retention.validate_publish_url("https://x.test/" + ("a" * 2050))
    assert retention.gc_plan(svc) is not None

    # budget: killswitch trip & reset preview/exec
    trip = budget.killswitch_trip(
        svc, ActionContext(actor="op", idempotency_key="ks-t"), scope="global", ref="global"
    )
    assert trip.data["tripped"] is True
    assert len(budget.killswitch_status(svc)) >= 1
    kprev = budget.killswitch_reset_preview(svc, scope="global", ref="global", cap_usd=50.0)
    kres = budget.killswitch_reset(
        svc,
        ActionContext(
            actor="op",
            idempotency_key="ks-r",
            confirm_token=kprev.confirm_token,
            typed_confirmation=kprev.typed_phrase,
        ),
        scope="global",
        ref="global",
        cap_usd=50.0,
    )
    assert kres.status == "succeeded"

    # narration: warnings on zero-width & tatweel + empty text refusal
    assert narration.validate_narration_text("كلمة\u200cثانية")
    assert narration.validate_narration_text("جمـــيل")
    with pytest.raises(PolicyRefused):
        narration.validate_narration_text("   ")

    # system: encoder_probe + pending_migrations + worker_status
    assert system.pending_migrations(home) == []
    assert system.worker_status(svc).status == "stopped"
    probe = system.encoder_probe(svc, refresh=False)
    assert "geometries" in probe

    # bible: list_series, versions, diff, propose_preview on missing/present
    assert len(bible.list_series(svc)) >= 1
    with pytest.raises(NotFound):
        bible.bible_view(svc, ser_id)
    with pytest.raises(NotFound):
        export.export_preflight(svc, run_id="no-such-run", deliverable_id=deliv_id)
    with pytest.raises(PolicyRefused, match="s12_render_qc"):
        export.export_run(
            svc,
            ActionContext(actor="op", idempotency_key="exp-no-deliv"),
            run_id=run_id,
            override_commercial_use=False,
        )


def test_services_remaining_floor_branches(tmp_path, monkeypatch):
    """Exercise remaining branches in export, media, redact, retention, runs, shots, and system."""
    import hashlib
    from types import SimpleNamespace

    from studio.config.registry import PerSecond

    rem_reg = {
        **PAID_MOCK_PRICES,
        "profiles": {"draft": {"keyframe": "mock.image", "video": "mock.video"}},
    }
    home = make_home(
        tmp_path,
        registry_overrides=rem_reg,
        settings_overrides={
            "budgets": {"default_episode_cap_usd": 500.0},
            "ui": {"typed_confirm_above_usd": 0.001, "inline_video_max_mb": 1},
        },
        filename="svc_rem",
    )
    monkeypatch.setenv("STUDIO_HOME", str(home))
    (home / ".env").write_text(
        "# comment line\n\nBAD\nSHORT=abc\nREAL_SECRET_VAL='top_secret_val_999'\n",
        encoding="utf-8",
    )
    db = Database(home / "data" / "studio.db")
    migrate(db)
    svc = Services(home, clock=FakeClock(), ids=_Ids("srem"))

    # --- redact ---
    assert redact.redact_text("", home=home) == ""
    assert redact.redact_text("https://example.com/path", home=home) == "https://example.com/path"
    assert redact.redact_text("top_secret_val_999", home=home) == "<redacted>"
    rp = redact.redact_payload(
        ("hello", {"api_key": "secret_xyz_123", "remote_handle_json": "foo"}),
        home=home,
        extra_secrets=("extra_secret_888",),
    )
    assert rp[1]["api_key"] == "<redacted>"
    assert rp[1]["remote_handle_json"] == "<redacted>"
    err_id, err_msg = redact.safe_error_id(RuntimeError("boom top_secret_val_999"), home=home)
    assert len(err_id) == 8 and "top_secret_val_999" not in err_msg

    # --- pending_migrations on uninitialized & table-less DB ---
    bare_home = make_home(tmp_path, filename="bare_mig")
    assert len(system.pending_migrations(bare_home)) >= 1
    bare_db = Database(bare_home / "data" / "studio.db")
    with bare_db.connect() as conn:
        conn.execute("CREATE TABLE dummy(x INT)")
    assert len(system.pending_migrations(bare_home)) >= 1

    # --- system doctor edge branches & encoder_probe/config_summary ---
    assert system.parse_ff_binary_version(None)[0] == "missing"
    assert system.parse_ff_binary_version("/nonexistent/ffmpeg-xyz")[0].startswith("error:")
    assert system.ffmpeg_ffprobe_version_row(None, None).status == "WARN"
    assert isinstance(system.config_summary(svc), dict)
    assert "geometries" in system.encoder_probe(svc, refresh=True)
    svc.write.repos.audio.upsert_library_entry(
        sha256="a" * 64,
        rel_path="music/a.wav",
        kind="music",
        title="A",
        moods_json='["hopeful"]',
        intensity=3,
        bpm=120,
        loopable=1,
        duration_ms=5000,
        loudness_lufs=-24.0,
        license="CC0",
        license_url=None,
        source="local",
        attribution_required=0,
        attribution_text=None,
        active=1,
        scan_error=None,
    )
    assert len(system.doctor_rows(svc)) > 5

    # --- start production run (adaptation) + shots/media/export/retention/resume ---
    prod = runs.start_run(
        svc,
        ActionContext(actor="op", idempotency_key="rem-prod"),
        mode="production",
        profile="draft",
        concept="A desert lantern story",
        languages=["ar"],
        aspects=["9:16"],
        allow_paid_llm=True,
        source_kind="adaptation",
        source_ref="Folk tale",
        source_license="CC-BY-4.0",
    )
    run_id = str(prod.data["run_id"])
    ep_id = str(prod.data["episode_id"])
    deliv_id = str(prod.data["deliverables"][0])

    # Seed CAS assets: qc report JSON + broken JSON + render MP4 + oversize + missing
    rep_bytes = json.dumps({"status": "pass", "checks": [{"name": "ok", "status": "pass"}]}).encode()
    rep_sha = hashlib.sha256(rep_bytes).hexdigest()
    rep_rel = f"{rep_sha[:2]}/{rep_sha[2:]}.json"
    (home / "data" / "cas" / rep_rel).parent.mkdir(parents=True, exist_ok=True)
    (home / "data" / "cas" / rep_rel).write_bytes(rep_bytes)

    bad_rep = b"{not-json"
    bad_sha = hashlib.sha256(bad_rep).hexdigest()
    bad_rel = f"{bad_sha[:2]}/{bad_sha[2:]}.json"
    (home / "data" / "cas" / bad_rel).parent.mkdir(parents=True, exist_ok=True)
    (home / "data" / "cas" / bad_rel).write_bytes(bad_rep)

    big_sha = hashlib.sha256(b"oversize").hexdigest()
    big_rel = f"{big_sha[:2]}/{big_sha[2:]}.mp4"
    (home / "data" / "cas" / big_rel).parent.mkdir(parents=True, exist_ok=True)
    (home / "data" / "cas" / big_rel).write_bytes(b"0")
    with (home / "data" / "cas" / big_rel).open("r+b") as fh:
        fh.truncate(2 * 1024 * 1024)

    miss_sha = hashlib.sha256(b"missing").hexdigest()
    miss_rel = f"{miss_sha[:2]}/{miss_sha[2:]}.png"

    with svc.write.connect() as conn:
        track_id = str(
            conn.execute("SELECT id FROM tracks WHERE episode_id = ?", (ep_id,)).fetchone()["id"]
        )
        for sha, rel, kind, mime, sz in (
            (rep_sha, rep_rel, "report", "application/json", len(rep_bytes)),
            (bad_sha, bad_rel, "report", "application/json", len(bad_rep)),
            (big_sha, big_rel, "video", "video/mp4", 2 * 1024 * 1024),
            (miss_sha, miss_rel, "image", "image/png", 10),
        ):
            conn.execute(
                "INSERT INTO assets(sha256, rel_path, kind, mime, size_bytes, retention, created_at) "
                "VALUES (?,?,?,?,?,'intermediate','2026-01-01T00:00:00Z')",
                (sha, rel, kind, mime, sz),
            )
        conn.execute(
            "INSERT INTO shots(id, track_id, shot_no, prompt, clip_duration_ms, created_at) "
            "VALUES ('sh-rem', ?, 1, 'Shot one', 3000, '2026-01-01T00:00:00Z')",
            (track_id,),
        )
        conn.execute(
            "INSERT INTO stage_runs(id, run_id, stage, subject_scope, subject_id, lineage_json, status, input_hash, output_json, created_at, updated_at) "
            "VALUES ('sr-s4p', ?, 's4p_media_preflight', 'episode', ?, '[]', 'succeeded', 'h4p', '{}', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (run_id, ep_id),
        )
        conn.execute(
            "INSERT INTO stage_runs(id, run_id, stage, subject_scope, subject_id, lineage_json, status, input_hash, output_json, created_at, updated_at) "
            "VALUES ('sr-s11', ?, 's11_assemble', 'deliverable', ?, '[]', 'succeeded', 'h11', ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (run_id, deliv_id, json.dumps({"render_sha256": big_sha})),
        )
        conn.execute(
            "INSERT INTO stage_runs(id, run_id, stage, subject_scope, subject_id, lineage_json, status, input_hash, output_json, created_at, updated_at) "
            "VALUES ('sr-s12', ?, 's12_render_qc', 'deliverable', ?, '[]', 'failed', 'h12', ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (run_id, deliv_id, json.dumps({"qc_report_sha256": rep_sha, "render_sha256": big_sha, "error": "purged asset"})),
        )
        conn.execute(
            "INSERT INTO audit_events(id, ts, actor, entity, event, payload_json) "
            "VALUES ('ev-fail', '2026-01-01T00:00:00Z', 'worker', 'stage', 'stage_run_failed', ?)",
            (json.dumps({"stage_run_id": "sr-s12", "attempt": 2, "error": "fail"}),),
        )
        # Export row with files dict + one with corrupt json
        exp1 = home / "exports" / "e1"
        exp1.mkdir(parents=True, exist_ok=True)
        (exp1 / "metadata.json").write_text(
            json.dumps({"files": {"video": {"sha256": big_sha, "size_bytes": 123}}}),
            encoding="utf-8",
        )
        conn.execute(
            "INSERT INTO exports(id, deliverable_id, render_asset_id, dir_path, profile, status, created_at) "
            "VALUES ('ex-1', ?, ?, ?, 'draft', 'written', '2026-01-01T00:00:00Z')",
            (deliv_id, big_sha, str(exp1)),
        )
        conn.execute(
            "UPDATE pipeline_runs SET status = 'completed' WHERE id = ?",
            (run_id,),
        )

    # runs.get_run covers audit fail event + jobs + production start
    rv = runs.get_run(svc, run_id)
    assert rv.id == run_id
    assert any(s.id == "sr-s12" and s.attempt == 2 for s in rv.stages)

    # media views
    with pytest.raises(NotFound):
        media.media_ref(svc, "0" * 64)
    assert media.media_ref(svc, miss_sha).exists is False
    assert media.media_ref(svc, big_sha).too_large_inline is True
    assert media.render_view(svc, run_id, deliv_id)["media"].sha256 == big_sha
    assert len(media.qc_view(svc, run_id, deliv_id)["checks"]) == 1

    with svc.write.connect() as conn:
        conn.execute(
            "UPDATE stage_runs SET output_json = ? WHERE id = 'sr-s12'",
            (json.dumps({"qc_report_sha256": bad_sha}),),
        )
    assert media.qc_view(svc, run_id, deliv_id)["checks"] == []

    # export list_exports + render_rebuild reopening completed run + errors
    assert len(export.list_exports(svc, episode_id=ep_id, deliverable_id=deliv_id)) == 1
    with pytest.raises(NotFound):
        export.render_rebuild(svc, ActionContext(actor="op", idempotency_key="rb-missing"), run_id="missing")
    with pytest.raises(NotFound):
        export.render_rebuild(svc, ActionContext(actor="op", idempotency_key="rb-bad-deliv"), run_id=run_id, deliverable="nope")
    rb = export.render_rebuild(
        svc,
        ActionContext(actor="op", idempotency_key="rb-ok"),
        run_id=run_id,
        deliverable=deliv_id,
    )
    assert rb.data["reopened"] is True

    # shots worst-case reserve & regenerate_preview & regenerate
    assert shots._worst_case_reserve_pure(
        SimpleNamespace(pricing=PerSecond(unit="per_second", usd=Decimal("0.1")), media=SimpleNamespace(supported_durations_s=[5])),
        kind="clip",
        aspect="9:16",
        clip_duration_ms=3000,
    ) == 500000
    assert shots._worst_case_reserve_pure(
        SimpleNamespace(pricing=PerSecond(unit="per_second", usd=Decimal("0.1")), media=None),
        kind="keyframe",
        aspect="9:16",
        clip_duration_ms=3000,
    ) is None
    with pytest.raises(PolicyRefused):
        shots.regenerate_preview(svc, run_id=run_id, shot_ids=["sh-rem"], kind="bogus")
    with pytest.raises(NotFound):
        shots.regenerate_preview(svc, run_id="missing", shot_ids=["sh-rem"], kind="keyframe")
    with pytest.raises(NotFound):
        shots.regenerate_preview(svc, run_id=run_id, shot_ids=["missing-shot"], kind="keyframe")

    sprev = shots.regenerate_preview(svc, run_id=run_id, shot_ids=["sh-rem"], kind="clip")
    sres = shots.regenerate(
        svc,
        ActionContext(
            actor="op",
            idempotency_key="shot-reg",
            confirm_token=sprev.confirm_token,
            typed_confirmation=sprev.typed_phrase,
        ),
        run_id=run_id,
        shot_ids=["sh-rem"],
        kind="clip",
        edited_prompt="Refined oasis shot",
        reason="fix motion",
        preview=sprev,
    )
    assert sres.status == "succeeded"

    # retention error branches
    assert retention.purge_plan(svc, episode_id=ep_id) is not None
    with pytest.raises(PolicyRefused):
        retention.purge_plan(svc, episode_id="missing-ep")
    with pytest.raises(ConfirmationRequired):
        retention.purge_run(svc, ActionContext(actor="op", idempotency_key="p-bad"), episode_id=ep_id)
    with pytest.raises(PolicyRefused):
        retention.purge_run(
            svc,
            ActionContext(actor="op", idempotency_key="p-unpub", typed_confirmation=ep_id[:8]),
            episode_id=ep_id,
        )
    with pytest.raises(PolicyRefused):
        retention.publish_mark(
            svc, ActionContext(actor="op", idempotency_key="pub-miss"), deliverable_id="missing", url="https://ok.test/v"
        )
    with pytest.raises(ConfirmationRequired):
        retention.publish_mark(
            svc, ActionContext(actor="op", idempotency_key="pub-notype"), deliverable_id=deliv_id, url="https://ok.test/v"
        )

    # resume_run on production run (mark failed first since render_rebuild reopened it)
    with svc.write.connect() as conn:
        conn.execute("UPDATE pipeline_runs SET status = 'failed' WHERE id = ?", (run_id,))
    svc.write.repos.audio.upsert_character_voice(
        series_id=str(runs.get_run(svc, run_id).series_id),
        character_slug="narrator",
        language="ar",
        voice_id="v1",
        settings_json="{}",
    )
    resumed = runs.resume_run(
        svc, ActionContext(actor="op", idempotency_key="rem-resume"), run_id=run_id, production=True
    )
    assert resumed.data["resumed"] is True

    # runs: final_profile_eligibility + create_run_preview(final) on verified registry
    assert runs.final_profile_eligibility(svc)[0] is False
    final_reg = {
        "models": {
            "tts.main": {
                "pricing": {"unit": "per_1k_chars", "usd": 0.3},
                "pricing_verified_on": "2026-11-01",
                "commercial_use_verified": True,
                "needs_confirmation": False,
            },
            "image.keyframe": {
                "endpoint_id": "fal-ai/flux/dev",
                "pricing": {"unit": "per_image", "usd": 0.05},
                "pricing_verified_on": "2026-11-01",
                "commercial_use_verified": True,
                "needs_confirmation": False,
            },
            "video.i2v.final": {
                "endpoint_id": "fal-ai/kling/v2",
                "pricing": {"unit": "per_second", "usd": 0.10},
                "pricing_verified_on": "2026-11-01",
                "commercial_use_verified": True,
                "needs_confirmation": False,
                "media": {"aspect_values": {"9:16": "9:16", "16:9": "16:9"}},
            },
        },
    }
    f_home = make_home(
        tmp_path,
        registry_overrides=final_reg,
        settings_overrides={"tts": {"keep_diacritics": False}, "retention": {"keep_raw_clips_days": 0}},
        filename="final_elig",
    )
    monkeypatch.setenv("STUDIO_HOME", str(f_home))
    f_db = Database(f_home / "data" / "studio.db")
    migrate(f_db)
    f_svc = Services(f_home, clock=FakeClock(), ids=_Ids("fel"))
    assert runs.final_profile_eligibility(f_svc) == (True, None)
    f_prev = runs.create_run_preview(f_svc, mode="production", profile="final")
    assert f_prev.estimate_musd > 0
    with pytest.raises(PolicyRefused):
        runs.create_run_preview(f_svc, mode="bogus", profile="draft")
    with pytest.raises(PolicyRefused):
        runs.create_run_preview(f_svc, mode="demo", profile="bogus")
    with pytest.raises(PolicyRefused):
        runs.create_run_preview(f_svc, mode="production", profile="sandbox")

    (f_home / "exports" / ".tmp-leftover").mkdir(parents=True, exist_ok=True)
    # doctor rows exercise keep_diacritics=False, zero retention WARN, .tmp-* WARN, verified TTS/LLM
    doc_f = system.doctor_rows(f_svc)
    assert any(r.status == "WARN" and ".tmp-*" in r.check for r in doc_f)
    assert system.ffmpeg_ffprobe_version_row("ffmpeg", "ffprobe").status in ("PASS", "WARN")
    assert system._cfg_fail_row(f_home, RuntimeError("bad"))[0].status == "FAIL"

    # --- extra coverage for export.export_preflight, export_run, runs.AssetPurged/demo-resume, system doctor rows ---
    with pytest.raises(NotFound):
        export.export_preflight(svc, run_id="missing", deliverable_id=deliv_id)
    with pytest.raises(PolicyRefused):
        export.export_run(
            svc,
            ActionContext(actor="op", idempotency_key="exp-none"),
            run_id=run_id,
            deliverable=deliv_id,
        )

    # Mark s12_render_qc succeeded with valid qc_report_sha256, then run export_preflight & export_run
    with svc.write.connect() as conn:
        conn.execute(
            "UPDATE stage_runs SET status = 'succeeded', output_json = ? WHERE id = 'sr-s12'",
            (json.dumps({"qc_report_sha256": rep_sha, "render_report_sha256": rep_sha, "render_sha256": big_sha}),),
        )
        conn.execute("UPDATE pipeline_runs SET status = 'completed' WHERE id = ?", (run_id,))
    pref_prod = export.export_preflight(svc, run_id=run_id, deliverable_id=deliv_id)
    assert pref_prod.deliverable_id == deliv_id
    with pytest.raises((PolicyRefused, Exception)):
        export.export_run(
            svc,
            ActionContext(actor="op", idempotency_key="exp-ok"),
            run_id=run_id,
            deliverable=deliv_id,
        )

    # 2. runs.get_run with AssetPurged cache_hit_purged + demo resume
    demo_r = runs.start_run(
        f_svc, ActionContext(actor="op", idempotency_key="f-demo"), mode="demo", profile="sandbox"
    )
    d_run_id = str(demo_r.data["run_id"])
    with f_svc.write.connect() as conn:
        conn.execute("UPDATE pipeline_runs SET status = 'failed' WHERE id = ?", (d_run_id,))
    assert runs.resume_run(f_svc, ActionContext(actor="op", idempotency_key="f-res"), run_id=d_run_id).data["resumed"] is True
    # Corrupt one export metadata.json + external dir_path to cover OSError/JSONDecodeError/ValueError branches
    bad_exp = tmp_path / "ext_exp_bad"
    bad_exp.mkdir(parents=True, exist_ok=True)
    (bad_exp / "metadata.json").write_text("{corrupt", encoding="utf-8")
    with svc.write.connect() as conn:
        conn.execute(
            "INSERT INTO exports(id, deliverable_id, render_asset_id, dir_path, profile, status, created_at) "
            "VALUES ('ex-bad', ?, ?, ?, 'draft', 'written', '2026-01-01T00:00:00Z')",
            (deliv_id, rep_sha, str(bad_exp)),
        )
        conn.execute("UPDATE stage_runs SET status = 'failed' WHERE id = 'sr-s12'")
        conn.execute(
            "INSERT INTO audit_events(id, ts, actor, entity, event, payload_json) "
            "VALUES ('ev-purged', '2026-01-01T00:00:00Z', 'worker', 'stage', 'cache_hit_purged', ?)",
            (json.dumps({"stage_run_id": "sr-s12", "error_type": "AssetPurged", "error": "purged"}),),
        )
    assert len(export.list_exports(svc, deliverable_id=deliv_id)) >= 2
    assert runs.get_run(svc, run_id).id == run_id

    # 3. system._tts_registry_rows / _llm_registry_rows / _phase5_doctor_rows / _media_doctor_rows problem branches
    bad_reg_home = make_home(
        tmp_path,
        registry_overrides={
            "models": {
                "llm.creative": {"provider": "openai", "model_id": "wrong", "needs_confirmation": True, "pricing_verified_on": None},
                "llm.light": {"commercial_use_verified": False},
                "tts.main": {"model_id": "<CONFIRM_TTS>", "needs_confirmation": True, "pricing_verified_on": None},
            }
        },
        filename="bad_reg_doc",
    )
    monkeypatch.setenv("STUDIO_HOME", str(bad_reg_home))
    monkeypatch.setenv("ELEVENLABS_API_KEY", "el-test-secret-123456")
    bad_rows = system.collect_doctor_rows(bad_reg_home)
    assert any(r.status == "FAIL" and "TTS registry" in r.check for r in bad_rows)
    assert any(r.status == "WARN" and "did not run" in r.detail for r in system._media_doctor_rows(bad_reg_home, missing_filters=None))
    assert any(r.status == "FAIL" and "missing: scale" in r.detail for r in system._media_doctor_rows(bad_reg_home, missing_filters=["scale"]))
    bad_chan_home = make_home(
        tmp_path,
        channels_overrides={"channels": {"extra_missing_preset": {"language": "en", "aspect": "16:9"}}},
        filename="bad_chan_doc",
    )
    assert any(r.status == "FAIL" and "Phase 5 config" in r.check for r in system._phase5_doctor_rows(bad_chan_home))
    # Remove llm.creative + set tts.main model_id non-placeholder unverified, then remove all tts models
    reg_p = bad_reg_home / "configs" / "model_registry.yaml"
    reg_d = yaml.safe_load(reg_p.read_text(encoding="utf-8"))
    reg_d["models"].pop("llm.creative", None)
    for prof in reg_d["profiles"].values():
        if prof.get("llm_creative") == "llm.creative":
            prof["llm_creative"] = "mock.llm"
    reg_d["models"]["tts.main"]["model_id"] = "eleven_multilingual_v2"
    reg_p.write_text(yaml.safe_dump(reg_d), encoding="utf-8")
    assert any("missing" in r.check for r in system._llm_registry_rows(bad_reg_home))
    assert any(r.status == "WARN" for r in system._tts_registry_rows(bad_reg_home))
    for k in [k for k, v in list(reg_d["models"].items()) if v.get("capability") == "tts"]:
        reg_d["models"].pop(k, None)
    for prof in reg_d["profiles"].values():
        prof["tts"] = "mock.tts"
    reg_d["models"]["mock.tts"] = {"provider": "mock", "capability": "tts", "model_id": "mock-tts", "simulated": True, "pricing": {"unit": "per_1k_chars", "usd": 0.0}, "commercial_use_verified": True}
    reg_p.write_text(yaml.safe_dump(reg_d), encoding="utf-8")
    assert any("no non-simulated" in r.detail for r in system._tts_registry_rows(bad_reg_home))

    # Exercise audio_library bad moods_json, unattested & attested character_voices, and missing-table DB
    svc.write.repos.audio.upsert_library_entry(
        sha256="b" * 64,
        rel_path="music/b.wav",
        kind="music",
        title="B",
            moods_json='["sad"]',
        intensity=2,
        bpm=100,
        loopable=1,
        duration_ms=5000,
        loudness_lufs=-24.0,
        license="CC0",
        license_url=None,
        source="local",
        attribution_required=0,
        attribution_text=None,
        active=1,
        scan_error=None,
    )
    doc_voices_unatt = system.doctor_rows(svc)
    assert any(r.check == "voice attestations" and r.status == "FAIL" for r in doc_voices_unatt)
    svc.write.repos.audio.upsert_character_voice(
        series_id=str(runs.get_run(svc, run_id).series_id),
        character_slug="narrator",
        language="ar",
        voice_id="v1",
        settings_json=json.dumps({"license_attested_at": "2026-11-01T00:00:00Z"}),
    )
    doc_voices_att = system.doctor_rows(svc)
    assert any(r.check == "voice attestations" and r.status == "PASS" for r in doc_voices_att)
    with bare_db.connect() as bconn:
        assert any(r.check == "audio library / voices" and r.status == "FAIL" for r in system._phase3_doctor_rows(home, bconn))

    # Exercise ffmpeg missing / capability_check failure in collect_doctor_rows
    import studio.video.ffmpeg as ff_mod
    monkeypatch.setattr(ff_mod, "find_binary", lambda _b: (_ for _ in ()).throw(FileNotFoundError("no bin")))
    async def _fail_cap():
        raise RuntimeError("cap boom")
    monkeypatch.setattr(ff_mod, "capability_check", _fail_cap)
    monkeypatch.setattr(ff_mod, "ffmpeg_version", _fail_cap)
    no_ff_rows = system.collect_doctor_rows(home)
    assert any(r.check == "ffmpeg capability check" and r.status == "FAIL" for r in no_ff_rows)
    monkeypatch.undo()

    # Broken config home covers _cfg_fail_row / _phase5_doctor_rows error branches
    broken_cfg_home = make_home(tmp_path, filename="broken_cfg")
    (broken_cfg_home / "configs" / "settings.yaml").write_text(":::invalid_yaml", encoding="utf-8")
    assert system._tts_registry_rows(broken_cfg_home)[0].status == "FAIL"
    assert system._phase3_doctor_rows(broken_cfg_home, None)[0].status == "FAIL"
    assert system._media_doctor_rows(broken_cfg_home, None)[0].status == "FAIL"
    assert system._llm_registry_rows(broken_cfg_home)[0].status == "FAIL"
    assert system._phase5_doctor_rows(broken_cfg_home)[0].status == "FAIL"

    # 4. system.parse_ff_binary_version fake scripts for exit != 0 and git-style version
    bad_bin = tmp_path / "bad_ff.sh"
    bad_bin.write_text("#!/bin/sh\nexit 2\n", encoding="utf-8")
    bad_bin.chmod(0o755)
    assert system.parse_ff_binary_version(str(bad_bin))[0] == "exit 2"
    git_bin = tmp_path / "git_ff.sh"
    git_bin.write_text("#!/bin/sh\necho 'ffmpeg version git-2026-abc Copyright'\n", encoding="utf-8")
    git_bin.chmod(0o755)
    assert system.parse_ff_binary_version(str(git_bin)) == ("git-2026-abc", None)
    assert system.ffmpeg_ffprobe_version_row(str(git_bin), str(git_bin)).status == "WARN"

    # 5. redact _redact_url invalid/weird URL & env handling
    assert redact._redact_url(type("M", (), {"group": lambda self, i: "http://[::1"})()) == "<url>"
    assert "sig=1" not in redact.redact_text("https://a.test/x?sig=1", home=f_home)
    monkeypatch.setenv("FAL_KEY", "fal_id_12345:fal_secret_67890")
    assert "fal_secret_67890" not in redact.redact_text("Authorization Key fal_id_12345:fal_secret_67890", home=f_home)
    assert "abc123456" not in redact.redact_text("fal_key=abc123456", home=f_home)

    # 6. narration & shots remaining floor branches (>=90% each)
    assert "tatweel" in " ".join(narration.validate_narration_text("س\u0640ل"))
    assert narration._diacritics_ratio("") == 0.0
    assert narration._diacritics_ratio("   ") == 0.0
    assert narration._line_tts_cost_musd(svc, text_to_send="hi", entry=None) == 0
    assert narration._line_tts_cost_musd(svc, text_to_send="hi", entry=SimpleNamespace(pricing=None)) == 0
    with pytest.raises(NotFound):
        narration.get_narration(svc, episode_id="missing-ep-nar")
    with svc.write.connect() as conn:
        conn.execute(
            "INSERT INTO narration_lines(id, deliverable_id, shot_id, line_no, text, text_final, status, created_at) "
            "VALUES ('nl-warn', ?, 'sh-rem', 1, 'hello', ?, 'pending', '2026-01-01T00:00:00Z')",
            (deliv_id, "س\u200bل\u0640ام"),
        )
    nl_views = narration.get_narration(svc, episode_id=ep_id)
    assert any("zero-width" in w for v in nl_views for w in v.warnings)
    assert any("tatweel" in w for v in nl_views for w in v.warnings)

    with pytest.raises(PolicyRefused):
        shots.regenerate_preview(svc, run_id=run_id, shot_ids=[], kind="keyframe")
    with svc.write.connect() as conn:
        conn.execute("UPDATE episodes SET status = 'published' WHERE id = ?", (ep_id,))
    with pytest.raises(PolicyRefused):
        shots.regenerate(
            svc,
            ActionContext(actor="op", idempotency_key="sh-pub"),
            run_id=run_id,
            shot_ids=["sh-rem"],
            kind="keyframe",
        )
    with svc.write.connect() as conn:
        conn.execute("UPDATE episodes SET status = 'running' WHERE id = ?", (ep_id,))
        conn.execute("UPDATE pipeline_runs SET status = 'completed' WHERE id = ?", (run_id,))
    sprev2 = shots.regenerate_preview(svc, run_id=run_id, shot_ids=["sh-rem"], kind="keyframe")
    sres2 = shots.regenerate(
        svc,
        ActionContext(
            actor="op",
            idempotency_key="shot-reg-reopen",
            confirm_token=sprev2.confirm_token,
            typed_confirmation=sprev2.typed_phrase,
        ),
        run_id=run_id,
        shot_ids=["sh-rem"],
        kind="keyframe",
        preview=sprev2,
    )
    assert sres2.status == "succeeded"

