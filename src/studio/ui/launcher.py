"""Streamlit + worker process launcher (`studio ui`, §E2, T-LCH-01..02, T-SEC-04)."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from collections.abc import Callable
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from studio.services.db import Services
from studio.services.redact import redact_text
from studio.services.system import pending_migrations

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class _RedactingFilter(logging.Filter):
    def __init__(self, home: Path) -> None:
        super().__init__()
        self._home = home

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        record.msg = redact_text(msg, home=self._home)
        record.args = ()
        return True


def is_loopback_host(host: str) -> bool:
    """Return True when ``host`` is a local loopback address (B10, T-SEC-04)."""
    normalized = host.strip().lower()
    if normalized in LOOPBACK_HOSTS:
        return True
    return normalized.startswith("127.")


def validate_host(host: str, *, unauthenticated_ok: bool) -> str:
    """Refuse non-loopback bindings unless explicitly acknowledged (T-SEC-04)."""
    cleaned = host.strip()
    if not cleaned:
        raise ValueError("host must not be empty")
    if not is_loopback_host(cleaned) and not unauthenticated_ok:
        raise ValueError(
            f"refusing non-loopback host {cleaned!r}: bind to 127.0.0.1/localhost/::1 "
            "or pass --unauthenticated-ok-i-know"
        )
    return cleaned


def ensure_streamlit_installed(
    importer: Callable[[str], Any] | None = None,
) -> None:
    """Verify `streamlit` is importable, else fail with install instructions."""
    import importlib

    fn = importer or importlib.import_module
    try:
        fn("streamlit")
    except ImportError as exc:
        raise RuntimeError(
            'streamlit is not installed; install UI extras with: pip install -e ".[ui]"'
        ) from exc


def ui_app_path() -> Path:
    """Return the path to `studio/ui/app.py`."""
    return Path(__file__).resolve().with_name("app.py")


def build_streamlit_argv(app_path: Path, *, host: str, port: int) -> list[str]:
    """Build the Streamlit CLI command with loopback, headless, and telemetry flags (E2)."""
    return [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(app_path),
        "--server.address",
        host,
        "--server.port",
        str(int(port)),
        "--server.headless",
        "true",
        "--browser.gatherUsageStats",
        "false",
        "--server.fileWatcherType",
        "none",
        "--server.enableXsrfProtection",
        "true",
    ]


def build_worker_argv() -> list[str]:
    """Build the child worker process argv."""
    return [sys.executable, "-m", "studio.cli", "worker"]


def configure_ui_logging(home: Path) -> Path:
    """Attach a rotating, redacted file logger at `data/logs/ui.log`."""
    logs_dir = Path(home) / "data" / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "ui.log"
    logger = logging.getLogger("studio.ui")
    logger.setLevel(logging.INFO)
    has_target = any(
        isinstance(h, RotatingFileHandler) and Path(h.baseFilename) == log_path
        for h in logger.handlers
    )
    if not has_target:
        handler = RotatingFileHandler(
            log_path,
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
        )
        handler.addFilter(_RedactingFilter(Path(home).resolve()))
        logger.addHandler(handler)
    return log_path


def _stop_child(proc: Any, *, timeout_s: float = 10.0) -> None:
    if proc is None:
        return
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5.0)


def launch_ui(
    *,
    home: Path,
    host: str | None = None,
    port: int | None = None,
    no_worker: bool = False,
    unauthenticated_ok_i_know: bool = False,
    popen: Callable[..., Any] = subprocess.Popen,
    importer: Callable[[str], Any] | None = None,
    migration_checker: Callable[[Path], list[int]] | None = None,
) -> int:
    """Validate prerequisites, optionally spawn `studio worker`, and run Streamlit."""
    resolved_home = Path(home).resolve()
    if host is not None:
        validate_host(host, unauthenticated_ok=unauthenticated_ok_i_know)
    os.environ.setdefault("STUDIO_HOME", str(resolved_home))
    ensure_streamlit_installed(importer=importer)

    svc = Services(resolved_home)
    target_host = validate_host(
        host if host is not None else str(svc.settings.ui.host),
        unauthenticated_ok=unauthenticated_ok_i_know,
    )
    target_port = int(port if port is not None else svc.settings.ui.port)

    checker = migration_checker or pending_migrations
    behind = checker(resolved_home)
    if behind:
        versions = ", ".join(f"{v:03d}" for v in behind)
        raise RuntimeError(
            f"database migrations are behind (pending: {versions}); "
            "run `studio db migrate` before launching the UI"
        )

    configure_ui_logging(resolved_home)
    logs_dir = resolved_home / "data" / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    worker_log_path = logs_dir / "worker.log"
    ui_log_path = logs_dir / "ui.log"

    env = dict(os.environ)
    env["STUDIO_HOME"] = str(resolved_home)

    worker_proc: Any = None
    worker_log_fh: Any = None
    try:
        if not no_worker:
            worker_log_fh = worker_log_path.open("a", encoding="utf-8")
            worker_proc = popen(
                build_worker_argv(),
                cwd=str(resolved_home),
                env=env,
                stdout=worker_log_fh,
                stderr=subprocess.STDOUT,
            )
        st_argv = build_streamlit_argv(
            ui_app_path(),
            host=target_host,
            port=target_port,
        )
        with ui_log_path.open("a", encoding="utf-8") as ui_log_fh:
            ui_log_fh.write(
                redact_text(
                    f"launching ui host={target_host} port={target_port}\n",
                    home=resolved_home,
                )
            )
            ui_log_fh.flush()
            st_proc = popen(
                st_argv,
                cwd=str(resolved_home),
                env=env,
            )
            return int(st_proc.wait())
    finally:
        _stop_child(worker_proc, timeout_s=10.0)
        if worker_log_fh is not None:
            worker_log_fh.close()
