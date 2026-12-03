"""Phase 6 H6.9 worker single-instance lock & status probe tests (T-WRK-01..03)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time

import pytest
from conftest import CONFIGS_SRC
from typer.testing import CliRunner

from studio.cli import app
from studio.core.locks import (
    FileLock,
    is_lock_held,
    probe_worker_status,
    read_worker_info,
    worker_lock_paths,
    write_worker_info,
)
from studio.domain.errors import LockHeldError


def _wait_for(predicate, *, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("condition was not satisfied before timeout")


def test_wrk_01_second_acquirer_fails_while_first_alive_and_recovers_on_kill(
    tmp_path, monkeypatch
):
    """T-WRK-01: second acquirer fails while first subprocess holds lock; reacquires after kill."""
    home = tmp_path / "home"
    home.mkdir()
    shutil.copytree(CONFIGS_SRC, home / "configs")
    lock_path, info_path = worker_lock_paths(home)
    ready_file = tmp_path / "ready.flag"

    holder_code = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from studio.core.locks import FileLock, write_worker_info\n"
        "lock = FileLock(Path(sys.argv[1]))\n"
        "assert lock.try_acquire()\n"
        "write_worker_info(Path(sys.argv[2]), pid=999, started_at='2026-01-01T00:00:00Z', version='0.1.0')\n"
        "Path(sys.argv[3]).write_text('ok', encoding='utf-8')\n"
        "time.sleep(60)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", holder_code, str(lock_path), str(info_path), str(ready_file)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        _wait_for(ready_file.is_file)
        assert is_lock_held(lock_path) is True

        second = FileLock(lock_path)
        assert second.try_acquire() is False
        with pytest.raises(LockHeldError):
            with second:
                pass

        # `studio worker` exits with code 3 when the lock is held.
        monkeypatch.setenv("STUDIO_HOME", str(home))
        runner = CliRunner()
        runner.invoke(app, ["init"])
        res = runner.invoke(app, ["worker", "--until-idle"])
        assert res.exit_code == 3
        assert "worker lock" in res.output.lower()
    finally:
        proc.kill()
        proc.wait(timeout=5)

    # Once the first process is killed, the OS releases the lock and a new acquirer succeeds.
    assert is_lock_held(lock_path) is False
    reacquired = FileLock(lock_path)
    assert reacquired.try_acquire() is True
    reacquired.release()


def test_wrk_02_worker_status_from_probe(tmp_path):
    """T-WRK-02: probe_worker_status reports running when lock held and stopped when released."""
    home = tmp_path / "home"
    home.mkdir()
    lock_path, info_path = worker_lock_paths(home)

    assert probe_worker_status(home)["status"] == "stopped"

    holder_code = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from studio.core.locks import FileLock, write_worker_info\n"
        "lock = FileLock(Path(sys.argv[1]))\n"
        "assert lock.try_acquire()\n"
        "write_worker_info(Path(sys.argv[2]), pid=424242, started_at='2026-01-01T00:00:00Z', version='0.1.0')\n"
        "Path(sys.argv[3]).write_text('ok', encoding='utf-8')\n"
        "time.sleep(60)\n"
    )
    ready_file = tmp_path / "ready2.flag"
    proc = subprocess.Popen(
        [sys.executable, "-c", holder_code, str(lock_path), str(info_path), str(ready_file)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        _wait_for(ready_file.is_file)
        status = probe_worker_status(home)
        assert status["status"] == "running"
        assert status["pid"] == 424242
        assert status["version"] == "0.1.0"
        assert status["started_at"] == "2026-01-01T00:00:00Z"
    finally:
        proc.kill()
        proc.wait(timeout=5)

    assert probe_worker_status(home)["status"] == "stopped"


def test_wrk_03_stale_worker_json_of_dead_pid_is_stopped(tmp_path):
    """T-WRK-03: stale worker.json from a dead process is never reported as running."""
    home = tmp_path / "home"
    home.mkdir()
    lock_path, info_path = worker_lock_paths(home)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_bytes(b"\0")
    write_worker_info(
        info_path,
        pid=99999999,
        started_at="2026-01-01T00:00:00Z",
        version="0.1.0",
    )
    assert read_worker_info(info_path) is not None
    status = probe_worker_status(home)
    assert status["status"] == "stopped"
    assert status["pid"] is None

    # Corrupt worker.json while lock is held still reports running without crashing.
    with FileLock(lock_path):
        info_path.write_text("{corrupt", encoding="utf-8")
        assert read_worker_info(info_path) is None
        running = probe_worker_status(home)
        assert running["status"] == "running"
        assert running["pid"] is None
        assert os.getpid() > 0
