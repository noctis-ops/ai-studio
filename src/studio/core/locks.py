"""Cross-platform single-instance file lock and worker probe (Phase 6 H6.9).

Uses stdlib only: ``fcntl.flock`` on POSIX and ``msvcrt.locking`` on Windows.
"""

from __future__ import annotations

import json
import os
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any

from studio.domain.errors import LockHeldError

if sys.platform == "win32":
    import msvcrt  # pragma: no cover - Windows only
else:
    import fcntl


class FileLock:
    """Non-blocking advisory file lock backed by an open file descriptor."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fd: int | None = None

    @property
    def acquired(self) -> bool:
        return self._fd is not None

    def try_acquire(self) -> bool:
        if self._fd is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_CREAT | os.O_RDWR
        fd = os.open(self.path, flags, 0o600)
        try:
            # Ensure at least 1 byte exists so Windows msvcrt.locking locks byte 0.
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            if sys.platform == "win32":  # pragma: no cover - Windows only
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        return True

    def release(self) -> None:
        fd = self._fd
        if fd is None:
            return
        self._fd = None
        try:
            if sys.platform == "win32":  # pragma: no cover - Windows only
                with suppress(OSError):
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                with suppress(OSError):
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            with suppress(OSError):
                os.close(fd)

    def __enter__(self) -> FileLock:
        if not self.try_acquire():
            raise LockHeldError(f"lock is already held: {self.path}")
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


def worker_lock_paths(home: Path) -> tuple[Path, Path]:
    """Return ``(worker.lock, worker.json)`` under ``<home>/data/locks``."""
    locks_dir = home / "data" / "locks"
    return locks_dir / "worker.lock", locks_dir / "worker.json"


def is_lock_held(path: Path) -> bool:
    """Probe a lock file with a non-blocking try-lock without leaving a lock."""
    if not path.exists():
        return False
    probe = FileLock(path)
    if probe.try_acquire():
        probe.release()
        return False
    return True


def write_worker_info(
    info_path: Path,
    *,
    pid: int,
    started_at: str,
    version: str,
    heartbeat_at: str | None = None,
) -> None:
    info_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "pid": pid,
        "started_at": started_at,
        "heartbeat_at": heartbeat_at or started_at,
        "version": version,
    }
    tmp_path = info_path.with_name(f".{info_path.name}.{pid}.tmp")
    tmp_path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
    os.replace(tmp_path, info_path)


def read_worker_info(info_path: Path) -> dict[str, Any] | None:
    if not info_path.is_file():
        return None
    try:
        data = json.loads(info_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def probe_worker_status(home: Path) -> dict[str, Any]:
    """Probe the worker lock and metadata; never trusts stale ``worker.json``."""
    lock_path, info_path = worker_lock_paths(home)
    info = read_worker_info(info_path)
    if is_lock_held(lock_path):
        return {
            "status": "running",
            "pid": info.get("pid") if info else None,
            "started_at": info.get("started_at") if info else None,
            "heartbeat_at": info.get("heartbeat_at") if info else None,
            "version": info.get("version") if info else None,
        }
    return {
        "status": "stopped",
        "pid": None,
        "started_at": None,
        "heartbeat_at": None,
        "version": None,
    }
