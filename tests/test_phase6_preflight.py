"""Phase 6 H6.5: real s4p_media_preflight affordability guard (T-PRE-01)."""

from __future__ import annotations

import pytest
from media_env import (
    add_music_and_scene,
    approve_parked,
    audits,
    build_env,
    drain,
    pending_gates,
    stage_rows,
)


def _paid_media_calls(env) -> list:
    return list(
        env.db.connect()
        .execute(
            "SELECT * FROM provider_calls WHERE episode_id = ? "
            "AND capability IN ('tts', 'image_reference_generate', 'image_to_video')",
            (env.seeded.episode_id,),
        )
        .fetchall()
    )


def _approve_any(env, note: str = "ok") -> bool:
    approved = False
    for gate in ("G1_SCRIPT", "G0_CHARACTERS", "G2_KEYFRAMES", "G3_FINAL_CUT"):
        if pending_gates(env, gate):
            approve_parked(env, gate, note=note)
            approved = True
    return approved


@pytest.mark.asyncio
async def test_pre_01_s4p_media_preflight_halts_over_budget(tmp_path, monkeypatch):
    """T-PRE-01: shrink episode cap after S14 so s4p_media_preflight itself halts the run."""
    env = build_env(tmp_path, monkeypatch, filename="pre01-h65")
    await drain(env)
    approve_parked(env, "G1_SCRIPT", note="script approved")
    await drain(env)  # S3 creates shots and S14 runs / parks at G1_SCRIPT (metadata)

    add_music_and_scene(env)
    # Drain until S14 is succeeded and a gate right before s4p is pending.
    for _ in range(4):
        s14 = stage_rows(env, "s14_bible_proposals")
        if s14 and s14[-1]["status"] == "succeeded":
            break
        if _approve_any(env, note="advance to s14"):
            await drain(env)
        else:
            break

    # Shrink episode cap right above already-spent amount + text-lane headroom (50_000 musd)
    # so any remaining text stage (like S14/S4) finishes, and s4p_media_preflight hits BudgetExceeded.
    spent = int(
        env.db.connect()
        .execute(
            "SELECT COALESCE(SUM(amount_musd), 0) FROM cost_ledger "
            "WHERE scope = 'episode' AND scope_ref = ?",
            (env.seeded.episode_id,),
        )
        .fetchone()[0]
    )
    new_cap = spent + 50_000
    env.repos.budgets.ensure("episode", env.seeded.episode_id, new_cap)
    env.repos.budgets.reset_kill_switch("episode", env.seeded.episode_id, new_cap_musd=new_cap)

    while _approve_any(env, note="proceed to s4p"):
        await drain(env)
        run = env.repos.pipeline.get_run(env.run_row.id)
        if run is not None and run.status == "halted_budget":
            break

    run = env.repos.pipeline.get_run(env.run_row.id)
    assert run is not None and run.status == "halted_budget"

    s4p_rows = stage_rows(env, "s4p_media_preflight")
    assert s4p_rows, "expected s4p_media_preflight stage_run to exist"
    assert s4p_rows[-1]["status"] in {"pending", "failed"}

    halted = audits(env, "budget_halted")
    s4p_ids = {r["id"] for r in s4p_rows}
    assert any(
        a.get("stage_run_id") in s4p_ids
        and "expected media spend" in str(a.get("error", ""))
        and "exceeds the remaining" in str(a.get("error", ""))
        for a in halted
    ), halted
    assert _paid_media_calls(env) == []
    assert stage_rows(env, "s8a_character_sheets") == []
    assert stage_rows(env, "s10_clips") == []
