"""Stage B media serving safety & oversize tests: T-MED-01, T-MED-02."""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

import pytest
from conftest import CONFIGS_SRC

from studio.core.clock import FakeClock
from studio.db import Database, migrate
from studio.services import Services, media
from studio.services.errors import PolicyRefused


class _Ids:
    def __init__(self) -> None:
        self._n = 0

    def new(self) -> str:
        self._n += 1
        return f"med-{self._n:06d}"


def _setup(tmp_path: Path, name: str) -> tuple[Path, Services]:
    home = tmp_path / name
    home.mkdir(parents=True, exist_ok=True)
    shutil.copytree(CONFIGS_SRC, home / "configs")
    os.environ["STUDIO_HOME"] = str(home)
    db = Database(home / "data" / "studio.db")
    migrate(db)
    svc = Services(home, clock=FakeClock(), ids=_Ids())
    return home, svc


def test_med_01_traversal_refused_and_purged_returns_placeholder(tmp_path):
    """T-MED-01: rel_path traversal outside data/cas raises PolicyRefused; purged asset returns placeholder."""
    home, svc = _setup(tmp_path, "med01")
    outside_file = home / "secret.txt"
    outside_file.write_text("TOP_SECRET", encoding="utf-8")

    sha_trav = hashlib.sha256(b"trav").hexdigest()
    sha_purged = hashlib.sha256(b"purged").hexdigest()
    ts = "2026-01-01T00:00:00Z"

    with svc.write.connect() as conn:
        conn.execute(
            "INSERT INTO assets(sha256, rel_path, kind, mime, size_bytes, retention, created_at) "
            "VALUES (?, '../../secret.txt', 'image', 'image/png', 10, 'permanent', ?)",
            (sha_trav, ts),
        )
        conn.execute(
            "INSERT INTO assets(sha256, rel_path, kind, mime, size_bytes, retention, "
            "purged_at, purge_reason, created_at) "
            "VALUES (?, 'ab/missing.png', 'image', 'image/png', 100, 'keep_n_days', ?, 'ttl', ?)",
            (sha_purged, ts, ts),
        )
        conn.commit()

    with pytest.raises(PolicyRefused, match="traversal"):
        media.media_ref(svc, sha_trav)

    ref = media.media_ref(svc, sha_purged)
    assert ref.purged is True
    assert ref.exists is False
    assert ref.abs_path is None
    assert ref.purge_reason == "ttl"


def test_med_02_oversize_video_flags_inline_limit(tmp_path):
    """T-MED-02: videos exceeding ui.inline_video_max_mb set too_large_inline=True and still give path."""
    home, svc = _setup(tmp_path, "med02")
    svc.config.settings.ui.inline_video_max_mb = 1

    payload = b"0" * (2 * 1024 * 1024)  # 2 MiB > 1 MiB threshold
    sha = hashlib.sha256(payload).hexdigest()
    rel = f"{sha[:2]}/{sha}.mp4"
    cas_file = home / "data" / "cas" / rel
    cas_file.parent.mkdir(parents=True, exist_ok=True)
    cas_file.write_bytes(payload)

    with svc.write.connect() as conn:
        conn.execute(
            "INSERT INTO assets(sha256, rel_path, kind, mime, size_bytes, retention, created_at) "
            "VALUES (?, ?, 'video', 'video/mp4', ?, 'permanent', '2026-01-01T00:00:00Z')",
            (sha, rel, len(payload)),
        )
        conn.commit()

    ref = media.media_ref(svc, sha)
    assert ref.exists is True
    assert ref.purged is False
    assert ref.too_large_inline is True
    assert ref.abs_path == str(cas_file.resolve())
