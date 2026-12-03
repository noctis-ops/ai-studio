"""Phase 6 H6.6 & H6.7: export revisions, raw-clip retention audit, publish guard."""

from __future__ import annotations

import asyncio

import pytest
from media_env import (
    add_music_and_scene,
    approve_parked,
    build_env,
    drain,
    pending_gates,
    stage_rows,
)
from typer.testing import CliRunner

from studio.core.cas import ContentStore
from studio.domain.errors import StudioError
from studio.export.layout import ExportTarget, next_revision
from studio.export.stage import ExportHandler
from studio.media.clips import ClipGenHandler
from studio.retention.publish import mark_published


def _approve_all_pending(env, note: str = "ok") -> bool:
    approved = False
    for gate in ("G1_SCRIPT", "G0_CHARACTERS", "G2_KEYFRAMES", "G3_FINAL_CUT"):
        if pending_gates(env, gate):
            approve_parked(env, gate, note=note)
            approved = True
    return approved


async def _drive_full_run(env) -> None:
    await drain(env)
    approve_parked(env, "G1_SCRIPT", note="script approved")
    await drain(env)
    add_music_and_scene(env)
    for _ in range(12):
        if not _approve_all_pending(env, note="ok"):
            break
        await drain(env)


def test_exp_09_three_consecutive_rerenders_create_r2_r3(tmp_path):
    """T-EXP-09: three consecutive exports under the same dir create base, _r2, and _r3."""
    root = tmp_path / "exports"
    rev1 = next_revision(root, channel_key="ch", date_str_value="20261128", slug="ep1")
    assert rev1 == 1
    t1 = ExportTarget(root, "ch", "20261128", "ep1", rev1)
    t1.path.mkdir(parents=True)
    (t1.path / "marker.txt").write_text("rev1", encoding="utf-8")

    rev2 = next_revision(root, channel_key="ch", date_str_value="20261128", slug="ep1")
    assert rev2 == 2
    t2 = ExportTarget(root, "ch", "20261128", "ep1", rev2)
    assert t2.path.name == "20261128_ep1_r2"
    t2.path.mkdir(parents=True)
    (t2.path / "marker.txt").write_text("rev2", encoding="utf-8")

    rev3 = next_revision(root, channel_key="ch", date_str_value="20261128", slug="ep1")
    assert rev3 == 3
    t3 = ExportTarget(root, "ch", "20261128", "ep1", rev3)
    assert t3.path.name == "20261128_ep1_r3"
    t3.path.mkdir(parents=True)
    (t3.path / "marker.txt").write_text("rev3", encoding="utf-8")

    assert (t1.path / "marker.txt").read_text(encoding="utf-8") == "rev1"
    assert (t2.path / "marker.txt").read_text(encoding="utf-8") == "rev2"
    assert (t3.path / "marker.txt").read_text(encoding="utf-8") == "rev3"


@pytest.mark.asyncio
async def test_ret_01_raw_clip_retention_and_upgrade_warning(tmp_path, monkeypatch):
    """T-RET-01: S10 raw clips are stored keep_n_days, and failed upgrade emits WARN audit."""
    env = build_env(tmp_path, monkeypatch, filename="ret01")
    await _drive_full_run(env)

    s10_rows = stage_rows(env, "s10_clips")
    assert s10_rows and s10_rows[-1]["status"] == "succeeded"
    shot = env.repos.content.list_shots(env.seeded.episode_id)[0]
    attempt = env.repos.content.current_shot_attempt(shot.id, kind="clip")
    assert attempt is not None and attempt.asset_id is not None

    raw_asset = env.repos.assets.get(attempt.asset_id)
    assert raw_asset is not None
    assert raw_asset.retention == "keep_n_days"

    # Now re-run a single shot with put_file raising on the keep_n_days upgrade
    # to verify the WARN audit path.
    orig_put_file = ContentStore.put_file

    def _broken_put_file(self, *args, **kwargs):
        if kwargs.get("retention") == "keep_n_days":
            raise RuntimeError("simulated cas disk failure")
        return orig_put_file(self, *args, **kwargs)

    monkeypatch.setattr(ContentStore, "put_file", _broken_put_file)
    ctx = env.worker.engine.context_for(env.run_row.id)
    handler = ClipGenHandler()
    subj = next(s for s in handler.subjects(ctx) if s.id == shot.id)
    out = await handler.run(ctx, subj)
    assert out.output
    rows = env.db.connect().execute(
        "SELECT payload_json FROM audit_events WHERE event = 'retention_upgrade_warning'"
    ).fetchall()
    assert rows, "expected retention_upgrade_warning audit event"
    import json

    payload = json.loads(rows[-1][0])
    assert payload["level"] == "WARN"
    assert "simulated cas disk failure" in payload["error"]


def test_pub_01_non_final_publish_refused_unless_overridden(tmp_path, monkeypatch):
    """T-PUB-01: mark_published refuses non-final exports without --allow-non-final --reason."""
    async def _setup():
        env = build_env(tmp_path, monkeypatch, filename="pub01")
        await _drive_full_run(env)
        deliv = env.repos.content.list_deliverables(env.seeded.episode_id)[0]
        if not env.repos.exports.list_for_deliverable(deliv.id):
            ctx = env.worker.engine.context_for(env.run_row.id)
            handler = ExportHandler()
            for subj in handler.subjects(ctx):
                await handler.run(ctx, subj)
        return env, deliv

    env, deliv = asyncio.run(_setup())
    exports = env.repos.exports.list_for_deliverable(deliv.id)
    assert exports and exports[-1].profile != "final"

    with pytest.raises(StudioError, match="non-final"):
        mark_published(
            env.repos,
            deliverable_id=deliv.id,
            url="https://example.test/draft",
            clock=env.clock,
        )

    with pytest.raises(StudioError, match="requires a non-empty --reason"):
        mark_published(
            env.repos,
            deliverable_id=deliv.id,
            url="https://example.test/draft",
            clock=env.clock,
            allow_non_final=True,
            reason="   ",
        )

    from studio.cli import app

    runner = CliRunner()
    res_fail = runner.invoke(
        app,
        [
            "publish",
            "mark",
            deliv.id,
            "--url",
            "https://example.test/draft",
            "--yes",
        ],
    )
    assert res_fail.exit_code != 0
    assert "non-final" in res_fail.output

    res_ok = runner.invoke(
        app,
        [
            "publish",
            "mark",
            deliv.id,
            "--url",
            "https://example.test/draft",
            "--allow-non-final",
            "--reason",
            "QA preview signoff",
            "--yes",
        ],
    )
    assert res_ok.exit_code == 0, res_ok.output
    audit = env.db.connect().execute(
        "SELECT payload_json FROM audit_events WHERE event = 's15_publish_non_final_allowed'"
    ).fetchone()
    assert audit is not None
    assert "QA preview signoff" in audit[0]
