"""Stage B security, layering, redaction, network, and language-neutrality tests:
T-SEC-01, T-SEC-03 (services), T-SEC-05 (services), T-SEC-06 (services).
"""

from __future__ import annotations

import ast
import json
import shutil
import socket
from pathlib import Path

from conftest import CONFIGS_SRC

from studio.core.clock import FakeClock
from studio.db import Database, migrate
from studio.domain.errors import StudioError
from studio.services import Services, budget, redact, runs, system
from studio.services.errors import map_domain_error


class _Ids:
    def __init__(self) -> None:
        self._n = 0

    def new(self) -> str:
        self._n += 1
        return f"sec-{self._n:06d}"


def test_sec_01_redaction_of_planted_secrets(tmp_path, monkeypatch):
    """T-SEC-01: secrets in env, .env, URLs, remote_handle_json, audit, errors, doctor are redacted."""
    home = tmp_path / "sec01"
    home.mkdir(parents=True, exist_ok=True)
    shutil.copytree(CONFIGS_SRC, home / "configs")
    (home / ".env").write_text("CUSTOM_API_KEY=dotenv_secret_99887766\n", encoding="utf-8")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "el_live_secret_12345678")
    monkeypatch.setenv("FAL_KEY", "fal_secret_token_87654321")
    monkeypatch.setenv("STUDIO_HOME", str(home))

    db = Database(home / "data" / "studio.db")
    migrate(db)
    svc = Services(home, clock=FakeClock(), ids=_Ids())

    with svc.write.connect() as conn:
        ts = "2026-01-01T00:00:00Z"
        conn.execute(
            "INSERT INTO series(id, name, slug, created_at) VALUES ('ser-1', 'S', 's', ?)",
            (ts,),
        )
        conn.execute(
            "INSERT INTO episodes(id, series_id, title, concept, status, languages_json, "
            "aspects_json, created_at) VALUES ('ep-1', 'ser-1', 'Ep', 'c', 'failed', "
            "'[\"ar\"]', '[\"9:16\"]', ?)",
            (ts,),
        )
        conn.execute(
            "INSERT INTO pipeline_runs(id, episode_id, profile, status, auto_approve, "
            "config_snapshot_json, created_at, updated_at) "
            "VALUES ('run-1', 'ep-1', 'sandbox', 'failed', 0, '{}', ?, ?)",
            (ts, ts),
        )
        conn.execute(
            "INSERT INTO stage_runs(id, run_id, stage, subject_scope, subject_id, lineage_json, "
            "status, input_hash, output_json, created_at, updated_at) "
            "VALUES ('sr-1', 'run-1', 's5_tts', 'episode', 'ep-1', '[]', 'failed', 'ih', "
            "NULL, ?, ?)",
            (ts, ts),
        )
        conn.execute(
            "INSERT INTO audit_events(id, ts, actor, entity, event, payload_json) "
            "VALUES ('aud-sr', ?, 'sys', 'run:run-1', 'stage_run_failed', ?)",
            (
                ts,
                json.dumps(
                    {
                        "stage_run_id": "sr-1",
                        "error_type": "ProviderError",
                        "error": (
                            f"failed at {home}/data/secret using el_live_secret_12345678 "
                            "https://cdn.example.test/v.mp4?token=abc123&sig=xyz"
                        ),
                    }
                ),
            ),
        )
        conn.execute(
            "INSERT INTO jobs(id, kind, payload_json, status, attempt, max_attempts, "
            "run_after, created_at, updated_at) "
            "VALUES ('job-1', 'advance_run', ?, 'failed', 1, 3, ?, ?, ?)",
            (json.dumps({"run_id": "run-1"}), ts, ts, ts),
        )
        conn.execute(
            "INSERT INTO audit_events(id, ts, actor, entity, event, payload_json) "
            "VALUES ('aud-1', ?, 'sys', 'run:run-1', 'fail', ?)",
            (
                ts,
                json.dumps(
                    {
                        "remote_handle_json": "{\"signed_url\":\"https://x.test/a?key=secret999\"}",
                        "secret": "fal_secret_token_87654321",
                        "dotenv": "dotenv_secret_99887766",
                        "path": str(home / "data" / "cas"),
                    }
                ),
            ),
        )
        conn.execute(
            "INSERT INTO provider_calls(id, episode_id, stage_run_id, capability, provider, "
            "model_key, purpose, cache_key, status, est_cost_musd, actual_cost_musd, "
            "error_class, error_message, created_at, updated_at) "
            "VALUES ('pc-1', 'ep-1', 'sr-1', 'tts', 'el', 'tts.el', 'narration', 'ck-1', "
            "'failed', 100, 100, 'transient', ?, ?, ?)",
            ("err with el_live_secret_12345678", ts, ts),
        )
        conn.commit()

    # Check redaction across runs, budget ledger, audit, doctor, and error sanitization
    rv = runs.get_run(svc, "run-1")
    err_str = rv.stages[0].error_message or ""
    assert "el_live_secret_12345678" not in err_str
    assert "token=abc123" not in err_str
    assert str(home) not in err_str

    aud_rows = runs.audit_events(svc)
    aud_dump = json.dumps(aud_rows)
    assert "fal_secret_token_87654321" not in aud_dump
    assert "dotenv_secret_99887766" not in aud_dump
    assert "remote_handle_json" in aud_dump
    assert "secret999" not in aud_dump
    assert str(home) not in aud_dump

    led, _ = budget.ledger(svc)
    assert "el_live_secret_12345678" not in (led[0].error_class or "")

    doc = system.doctor_rows(svc)
    doc_dump = " ".join(r.detail for r in doc)
    assert "el_live_secret_12345678" not in doc_dump
    assert "fal_secret_token_87654321" not in doc_dump
    assert "dotenv_secret_99887766" not in doc_dump

    mapped = map_domain_error(
        StudioError(f"failed reading {home}/x with fal_secret_token_87654321"),
        home=home,
    )
    assert "fal_secret_token_87654321" not in str(mapped)
    assert str(home) not in str(mapped)
    assert mapped.remediation

    # Also verify redact_payload masks remote_handle_json directly
    masked = redact.redact_payload({"remote_handle_json": {"url": "https://a.test?token=1"}}, home=home)
    assert masked["remote_handle_json"] == "<redacted>"


def test_sec_03_services_layer_ast_imports():
    """T-SEC-03 (services): studio.services must never import providers or gateway."""
    svc_root = Path(__file__).resolve().parent.parent / "src" / "studio" / "services"
    forbidden = ("studio.providers", "studio.core.gateway")
    violations: list[str] = []
    for path in sorted(svc_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith(forbidden):
                        violations.append(f"{path.name}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.startswith(forbidden):
                    violations.append(f"{path.name}: from {node.module} import ...")
    assert violations == []


def test_sec_05_services_make_zero_outbound_network_calls(tmp_path, monkeypatch):
    """T-SEC-05 (services): service read and write operations never open outbound sockets."""
    home = tmp_path / "sec05"
    home.mkdir(parents=True, exist_ok=True)
    shutil.copytree(CONFIGS_SRC, home / "configs")
    monkeypatch.setenv("STUDIO_HOME", str(home))
    db = Database(home / "data" / "studio.db")
    migrate(db)
    svc = Services(home, clock=FakeClock(), ids=_Ids())

    def _no_net(*args, **kwargs):  # pragma: no cover - must never fire
        raise AssertionError("outbound network call attempted inside services")

    monkeypatch.setattr(socket, "create_connection", _no_net)
    monkeypatch.setattr(socket.socket, "connect", _no_net)

    runs.list_runs(svc)
    budget.budget_view(svc)
    system.worker_status(svc)
    system.config_summary(svc)


def test_sec_06_services_language_neutrality():
    """T-SEC-06 (services): no literal 'ar' or 'en' language codes in studio.services."""
    svc_root = Path(__file__).resolve().parent.parent / "src" / "studio" / "services"
    violations: list[str] = []
    for path in sorted(svc_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if node.value in ("ar", "en"):
                    violations.append(f"{path.name}:{node.lineno}: {node.value!r}")
    assert violations == []


def test_sec_02_unsafe_allow_html_and_banned_imports():
    """T-SEC-02: unsafe_allow_html=True is restricted to rtl.py/theme.py; no pandas/numpy/altair."""
    src_root = Path(__file__).resolve().parent.parent / "src" / "studio"
    ui_root = src_root / "ui"
    allowed_html_files = {"rtl.py", "theme.py"}
    html_violations: list[str] = []
    banned_imports: list[str] = []
    banned_pkgs = ("pandas", "numpy", "altair")

    for path in sorted(ui_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "unsafe_allow_html":
                if isinstance(node.value, ast.Constant) and node.value.value is True:
                    if path.name not in allowed_html_files:
                        html_violations.append(f"{path.relative_to(ui_root)}:{node.lineno}")
            elif isinstance(node, ast.Attribute) and node.attr == "html":
                if isinstance(node.value, ast.Name) and node.value.id == "st":
                    if path.name not in allowed_html_files:
                        html_violations.append(f"{path.relative_to(ui_root)}:{node.lineno}:st.html")

    for path in sorted(src_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in banned_pkgs:
                        banned_imports.append(f"{path.relative_to(src_root)}:{alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] in banned_pkgs:
                    banned_imports.append(f"{path.relative_to(src_root)}:{node.module}")

    assert html_violations == []
    assert banned_imports == []


def test_sec_03_ui_layer_ast_imports():
    """T-SEC-03 (ui): studio.ui never imports sqlite3, studio.db, providers, gateway, or subprocess (except launcher.py)."""
    ui_root = Path(__file__).resolve().parent.parent / "src" / "studio" / "ui"
    forbidden = ("sqlite3", "studio.db", "studio.providers", "studio.core.gateway")
    violations: list[str] = []
    for path in sorted(ui_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for mod in names:
                if mod == "subprocess" or mod.startswith("subprocess."):
                    if path.name != "launcher.py":
                        violations.append(f"{path.relative_to(ui_root)}: {mod}")
                elif mod == "sqlite3" or mod.startswith(forbidden):
                    violations.append(f"{path.relative_to(ui_root)}: {mod}")
    assert violations == []


def test_sec_04_launcher_refuses_non_loopback(tmp_path):
    """T-SEC-04: studio ui launcher refuses non-loopback host unless explicitly acknowledged."""
    import pytest

    from studio.ui.launcher import launch_ui, validate_host

    assert validate_host("127.0.0.1", unauthenticated_ok=False) == "127.0.0.1"
    assert validate_host("localhost", unauthenticated_ok=False) == "localhost"
    assert validate_host("::1", unauthenticated_ok=False) == "::1"

    with pytest.raises(ValueError, match="non-loopback"):
        validate_host("0.0.0.0", unauthenticated_ok=False)  # noqa: S104
    with pytest.raises(ValueError, match="non-loopback"):
        validate_host("192.168.1.50", unauthenticated_ok=False)
    assert validate_host("0.0.0.0", unauthenticated_ok=True) == "0.0.0.0"  # noqa: S104

    home = tmp_path / "lch_sec04"
    home.mkdir()
    shutil.copytree(CONFIGS_SRC, home / "configs")
    with pytest.raises(ValueError, match="non-loopback"):
        launch_ui(home=home, host="0.0.0.0", port=8501, no_worker=True)  # noqa: S104

