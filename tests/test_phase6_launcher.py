"""Launcher tests (T-LCH-01, T-LCH-02) and UI helper unit tests (§H6.3, §E8, §E9)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import CONFIGS_SRC

from studio.db import Database, migrate
from studio.services.dto import MediaRef
from studio.services.errors import PolicyRefused
from studio.ui import format as ui_fmt
from studio.ui import media as ui_media
from studio.ui import redact as ui_redact
from studio.ui import theme as ui_theme
from studio.ui.launcher import (
    build_streamlit_argv,
    build_worker_argv,
    ensure_streamlit_installed,
    launch_ui,
)


def _init_home(tmp_path: Path, name: str, *, run_migrate: bool = True) -> Path:
    home = tmp_path / name
    home.mkdir(parents=True, exist_ok=True)
    shutil.copytree(CONFIGS_SRC, home / "configs")
    if run_migrate:
        db = Database(home / "data" / "studio.db")
        migrate(db)
    return home


def test_lch_01_launcher_argv_and_worker_lifecycle(tmp_path, monkeypatch):
    """T-LCH-01: launcher uses loopback/headless/telemetry-off flags and tears down worker."""
    home = _init_home(tmp_path, "lch01")
    monkeypatch.setenv("STUDIO_HOME", str(home))

    spawned: list[dict[str, object]] = []

    class _FakeProc:
        def __init__(self, argv: list[str], *, hang_on_wait: bool = False) -> None:
            self.argv = argv
            self.terminated = False
            self.killed = False
            self._hang = hang_on_wait
            self._exited = False

        def poll(self) -> int | None:
            return 0 if self._exited else None

        def terminate(self) -> None:
            self.terminated = True
            if not self._hang:
                self._exited = True

        def wait(self, timeout: float | None = None) -> int:
            if self._hang and not self.killed and timeout is not None and timeout >= 10.0:
                raise subprocess.TimeoutExpired(self.argv, timeout)
            self._exited = True
            return 0

        def kill(self) -> None:
            self.killed = True
            self._exited = True

    def _fake_popen(argv: list[str], **kwargs: object) -> _FakeProc:
        is_worker = "worker" in argv
        proc = _FakeProc(argv, hang_on_wait=is_worker)
        spawned.append({"argv": argv, "kwargs": kwargs, "proc": proc})
        return proc

    rc = launch_ui(home=home, popen=_fake_popen)
    assert rc == 0
    assert len(spawned) == 2

    worker_argv = spawned[0]["argv"]
    st_argv = spawned[1]["argv"]
    assert worker_argv == build_worker_argv()
    assert "--server.address" in st_argv and "127.0.0.1" in st_argv
    assert "--server.headless" in st_argv and "true" in st_argv
    assert "--browser.gatherUsageStats" in st_argv and "false" in st_argv
    assert "--server.fileWatcherType" in st_argv and "none" in st_argv
    assert "--server.enableXsrfProtection" in st_argv and "true" in st_argv
    assert st_argv == build_streamlit_argv(
        Path(str(st_argv[4])), host="127.0.0.1", port=8501
    )

    worker_proc = spawned[0]["proc"]
    assert isinstance(worker_proc, _FakeProc)
    assert worker_proc.terminated is True
    assert worker_proc.killed is True
    assert (home / "data" / "logs" / "ui.log").is_file()
    assert (home / "data" / "logs" / "worker.log").is_file()


def test_lch_02_launcher_refuses_behind_migrations(tmp_path):
    """T-LCH-02: launcher refuses to start when migrations are behind (no auto-migrate)."""
    home = _init_home(tmp_path, "lch02", run_migrate=False)

    called = False

    def _never_popen(*args: object, **kwargs: object) -> object:  # pragma: no cover
        nonlocal called
        called = True
        return object()

    with pytest.raises(RuntimeError, match="migrations are behind"):
        launch_ui(home=home, popen=_never_popen)
    assert called is False
    assert not (home / "data" / "studio.db").exists()

    with pytest.raises(RuntimeError, match="streamlit is not installed"):
        ensure_streamlit_installed(importer=lambda _name: (_ for _ in ()).throw(ImportError("missing")))


def test_ui_helpers_format_theme_redact_media(tmp_path, monkeypatch):
    """Cover ui/{format,theme,redact,media}.py helpers cleanly for H6.3 floors."""
    assert ui_fmt.format_usd(5_000_000) == "$5.00"
    assert ui_fmt.format_usd(-1_250_000) == "-$1.25"
    assert ui_fmt.format_usd(2_000_000, decimals=0) == "$2"
    assert ui_fmt.format_usd_exact(2_500) == "$0.0025"
    assert ui_fmt.format_delta_usd(250_000) == "+$0.25"
    assert ui_fmt.format_delta_usd(0) == "$0.00"
    assert ui_fmt.format_bytes(512) == "512 B"
    assert ui_fmt.format_bytes(2048) == "2.0 KB"
    assert ui_fmt.format_pct(0.5) == "50.0%"
    assert ui_fmt.format_ts_short("2026-11-28T10:20:30Z") == "2026-11-28 10:20:30Z"
    assert ui_fmt.format_ts_short(None) == "-"
    assert ui_fmt.safe_label("a " * 60, max_len=10).endswith("…")

    badge = ui_theme.status_badge_html("<ok>", tone="ok")
    assert "&lt;ok&gt;" in badge and "studio-badge-ok" in badge
    drift = ui_theme.drift_banner_html(["estimate_musd", "<tag>"])
    assert "&lt;tag&gt;" in drift

    monkeypatch.setenv("TEST_UI_SECRET_KEY", "secret_val_99887766")
    err_id, msg, _rem = ui_redact.format_service_error(
        PolicyRefused(f"bad token secret_val_99887766 at {tmp_path}"),
        home=tmp_path,
    )
    assert len(err_id) == 8
    assert "secret_val_99887766" not in msg
    assert str(tmp_path) not in msg
    assert ui_redact.ui_redact_text("secret_val_99887766") != "secret_val_99887766"
    assert ui_redact.ui_redact_payload({"k": "secret_val_99887766"})["k"] != "secret_val_99887766"

    _, msg2, rem2 = ui_redact.format_service_error(RuntimeError("boom secret_val_99887766"), home=tmp_path)
    assert "secret_val_99887766" not in msg2
    assert err_id or rem2

    assert ui_media.is_inline_video_allowed(1024, 1) is True
    assert ui_media.is_inline_video_allowed(2 * 1024 * 1024, 1) is False
    assert ui_media.is_inline_video_allowed(None, 1) is False

    purged = ui_media.describe_media_ref(
        MediaRef(sha256="a" * 64, kind="video", exists=False, purged=True, purge_reason="gc")
    )
    assert purged["status"] == "purged"
    missing = ui_media.describe_media_ref(
        MediaRef(sha256="b" * 64, kind="image", exists=False, purged=False)
    )
    assert missing["status"] == "missing"
    oversize = ui_media.describe_media_ref(
        MediaRef(
            sha256="c" * 64,
            kind="video",
            exists=True,
            abs_path="/tmp/x.mp4",
            size_bytes=300 * 1024 * 1024,
            too_large_inline=True,
            inline_limit_bytes=250 * 1024 * 1024,
        )
    )
    assert oversize["status"] == "oversize"
    live = ui_media.describe_media_ref(
        MediaRef(sha256="d" * 64, kind="image", exists=True, abs_path="/tmp/x.png", size_bytes=100)
    )
    assert live["status"] == "live"
