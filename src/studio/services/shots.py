"""Shots, attempt history, and regeneration services (§H, §L)."""

from __future__ import annotations

import hashlib
import json
import math
from decimal import Decimal
from typing import Any

from studio.config.registry import PerImage, PerSecond
from studio.domain.enums import Aspect, RunStatus
from studio.domain.models import ShotAttemptRow
from studio.domain.money import usd_to_musd
from studio.domain.refs import SubjectRef, subjects_related
from studio.pipeline.dag import Dag
from studio.pipeline.gates import build_shot_anchor
from studio.pipeline.specs import production_specs
from studio.services.actions import execute_action
from studio.services.db import Services
from studio.services.dto import (
    ActionContext,
    ActionResult,
    AttemptView,
    CostPreview,
    ShotView,
    make_confirm_token,
)
from studio.services.errors import NotFound, PolicyRefused


def _attempt_to_view(row: ShotAttemptRow) -> AttemptView:
    checks: tuple[dict[str, Any], ...] = ()
    try:
        parsed = json.loads(row.qc_json or "[]")
        if isinstance(parsed, list):
            checks = tuple(item for item in parsed if isinstance(item, dict))
    except json.JSONDecodeError:
        checks = ()
    return AttemptView(
        id=row.id,
        shot_id=row.shot_id,
        kind=row.kind,
        attempt_no=row.attempt_no,
        nonce=row.nonce,
        qc_status=row.qc_status,
        qc_checks=checks,
        cost_musd=int(row.cost_musd or 0),
        asset_id=row.asset_id,
        conformed_asset_id=row.conformed_asset_id,
        prompt_used=row.prompt_used,
        rejection_note=row.rejection_note,
        created_at=row.created_at,
    )


def list_shots(svc: Services, *, episode_id: str) -> list[ShotView]:
    """Return every shot in an episode with latest keyframe/clip attempts and cost totals."""
    with svc.read.connect() as conn:
        ep = conn.execute("SELECT id FROM episodes WHERE id = ?", (episode_id,)).fetchone()
        if ep is None:
            raise NotFound(f"unknown episode {episode_id}")
        rows = conn.execute(
            """
            SELECT s.*, t.aspect
            FROM shots s
            JOIN tracks t ON t.id = s.track_id
            WHERE t.episode_id = ?
            ORDER BY t.aspect, s.shot_no
            """,
            (episode_id,),
        ).fetchall()
        shot_ids = [str(r["id"]) for r in rows]
        attempts_by_shot: dict[str, list[ShotAttemptRow]] = {sid: [] for sid in shot_ids}
        shot_id_set = set(shot_ids)
        if shot_id_set:
            all_att = conn.execute(
                "SELECT sa.* FROM shot_attempts sa "
                "JOIN shots sh ON sh.id = sa.shot_id "
                "JOIN tracks tr ON tr.id = sh.track_id "
                "WHERE tr.episode_id = ? ORDER BY sa.attempt_no ASC",
                (episode_id,),
            ).fetchall()
            att_rows = [a for a in all_att if str(a["shot_id"]) in shot_id_set]
            for a in att_rows:
                model = ShotAttemptRow.model_validate(dict(a))
                attempts_by_shot.setdefault(model.shot_id, []).append(model)

    out: list[ShotView] = []
    for r in rows:
        sid = str(r["id"])
        atts = attempts_by_shot.get(sid, [])
        kf = [a for a in atts if a.kind == "keyframe"]
        cl = [a for a in atts if a.kind == "clip"]
        total_cost = sum(int(a.cost_musd or 0) for a in atts)
        latest_kf = _attempt_to_view(kf[-1]) if kf else None
        latest_cl = _attempt_to_view(cl[-1]) if cl else None
        if latest_cl:
            status = latest_cl.qc_status
        elif latest_kf:
            status = latest_kf.qc_status
        else:
            status = "pending"
        out.append(
            ShotView(
                id=sid,
                episode_id=episode_id,
                track_id=str(r["track_id"]),
                aspect=str(r["aspect"]),
                seq_no=int(r["shot_no"]),
                status=status,
                prompt=str(r["prompt"]),
                clip_duration_ms=(
                    int(r["clip_duration_ms"]) if r["clip_duration_ms"] is not None else None
                ),
                clip_frames=None,
                speed_factor=float(r["speed_factor"] or 1.0),
                hold_frames=int(r["hold_frames"] or 0),
                keyframe_attempts=len(kf),
                clip_attempts=len(cl),
                total_cost_musd=total_cost,
                latest_keyframe=latest_kf,
                latest_clip=latest_cl,
            )
        )
    return out


def attempt_history(svc: Services, *, shot_id: str, kind: str | None = None) -> list[AttemptView]:
    with svc.read.connect() as conn:
        shot = conn.execute("SELECT id FROM shots WHERE id = ?", (shot_id,)).fetchone()
        if shot is None:
            raise NotFound(f"unknown shot {shot_id}")
        sql = "SELECT * FROM shot_attempts WHERE shot_id = ?"
        params: list[Any] = [shot_id]
        if kind is not None:
            sql += " AND kind = ?"
            params.append(kind)
        sql += " ORDER BY attempt_no ASC"
        rows = conn.execute(sql, params).fetchall()
    return [_attempt_to_view(ShotAttemptRow.model_validate(dict(r))) for r in rows]


def _worst_case_reserve_pure(
    entry: Any, *, kind: str, aspect: Aspect, clip_duration_ms: int | None
) -> int | None:
    pricing = entry.pricing
    spec = entry.media
    if kind == "keyframe":
        if isinstance(pricing, PerImage):
            return usd_to_musd(pricing.usd)
        return None
    dur_ms = clip_duration_ms or 5000
    dur_s = max(1, math.ceil(dur_ms / 1000))
    if spec is not None and spec.supported_durations_s:
        candidates = [d for d in spec.supported_durations_s if d >= dur_s]
        dur_s = min(candidates) if candidates else max(spec.supported_durations_s)
    if isinstance(pricing, PerSecond):
        return usd_to_musd(Decimal(dur_s) * pricing.usd)
    return None


def _media_role_entry(svc: Services, profile_name: str, kind: str) -> tuple[str, Any]:
    resolved = svc.config.registry.resolve_profile(profile_name)
    cap = "image_reference_generate" if kind == "keyframe" else "image_to_video"
    role_names = (
        ("keyframe", "keyframes", "image") if kind == "keyframe" else ("video", "clips")
    )
    for role_key in role_names:
        key = resolved.model_keys.get(role_key)
        if key and key in svc.config.registry.models:
            return key, svc.config.registry.models[key]
    for key, entry in svc.config.registry.models.items():
        if entry.capability == cap and (profile_name != "sandbox" or entry.simulated):
            return key, entry
    for key, entry in svc.config.registry.models.items():
        if entry.capability == cap:
            return key, entry
    raise PolicyRefused(f"no model entry found for {kind}")


def regenerate_preview(
    svc: Services,
    *,
    run_id: str,
    shot_ids: list[str],
    kind: str,
) -> CostPreview:
    """Compute exact worst-case reserve preview for regenerating selected shots (§L)."""
    k = kind.strip().lower()
    if k not in ("keyframe", "clip"):
        raise PolicyRefused(f"kind must be 'keyframe' or 'clip', got {kind!r}")
    if not shot_ids:
        raise PolicyRefused("select at least one shot to regenerate")
    run = svc.write.repos.pipeline.get_run(run_id)
    if run is None:
        raise NotFound(f"unknown run {run_id}")

    model_key, entry = _media_role_entry(svc, run.profile, k)
    total_musd = 0
    shot_details: list[dict[str, Any]] = []
    for sid in shot_ids:
        shot = svc.write.repos.content.get_shot(sid)
        if shot is None:
            raise NotFound(f"unknown shot {sid}")
        track = svc.write.repos.content.get_track(shot.track_id)
        if track is None or track.episode_id != run.episode_id:
            raise PolicyRefused(f"shot {sid} does not belong to run {run_id}")
        reserve = _worst_case_reserve_pure(
            entry,
            kind=k,
            aspect=Aspect(track.aspect),
            clip_duration_ms=shot.clip_duration_ms,
        ) or 0
        total_musd += reserve
        attempts = attempt_history(svc, shot_id=sid, kind=k)
        shot_details.append(
            {
                "shot_id": sid,
                "shot_no": shot.shot_no,
                "attempts": len(attempts),
                "high_attempt_warning": len(attempts) >= 3,
                "reserve_musd": reserve,
            }
        )

    threshold = round(float(svc.settings.ui.typed_confirm_above_usd) * 1_000_000)
    needs_typed = total_musd > threshold
    subj = ",".join(shot_ids)
    phrase = f"regenerate {k} {len(shot_ids)} shots" if needs_typed else None
    token = make_confirm_token(
        action="shot_regenerate",
        subject_kind="shots",
        subject_id=subj,
        estimate_musd=total_musd,
    )
    return CostPreview(
        action="shot_regenerate",
        subject_kind="shots",
        subject_id=subj,
        estimate_musd=total_musd,
        confirm_token=token,
        requires_typed_confirm=needs_typed,
        typed_phrase=phrase,
        buckets={k: total_musd},
        details={"model_key": model_key, "kind": k, "shots": shot_details},
    )


def regenerate(
    svc: Services,
    ctx: ActionContext,
    *,
    run_id: str,
    shot_ids: list[str],
    kind: str,
    edited_prompt: str | None = None,
    reason: str = "",
    preview: CostPreview | None = None,
) -> ActionResult:
    """Create fresh attempt nonces, stale shot stage + downstream, and enqueue advance_run."""
    k = kind.strip().lower()
    active_preview = preview or regenerate_preview(svc, run_id=run_id, shot_ids=shot_ids, kind=k)
    run = svc.write.repos.pipeline.get_run(run_id)
    if run is None:
        raise NotFound(f"unknown run {run_id}")
    if run.episode_id:
        ep = svc.write.repos.content.get_episode(run.episode_id)
        if ep is not None and ep.status in ("published", "archived"):
            raise PolicyRefused(f"episode {ep.id} is {ep.status}: paid regeneration is closed")

    from studio.db.repos.pipeline import subject_from_stage_run

    is_demo = not any(
        r.stage == "s4p_media_preflight"
        for r in svc.write.repos.pipeline.list_stage_runs(run_id)
    )
    if is_demo:
        from studio.demo.stages import demo_specs

        dag = Dag(demo_specs())
    else:
        dag = Dag(production_specs())

    stage_name = "s8_keyframes" if k == "keyframe" else "s10_clips"
    stages_to_stale = {stage_name} | dag.downstream(stage_name)

    def _run() -> dict[str, Any]:
        reopen_from: str | None = None
        if run.status in (
            RunStatus.COMPLETED.value,
            RunStatus.FAILED.value,
            RunStatus.HALTED_BUDGET.value,
        ):
            reopen_from = run.status

        created_attempts: list[dict[str, Any]] = []
        all_affected: set[str] = set()
        for sid in shot_ids:
            shot = svc.write.repos.content.get_shot(sid)
            assert shot is not None
            current_attempt = svc.write.repos.content.current_shot_attempt(sid, kind=k)
            base_prompt = (
                current_attempt.prompt_used if current_attempt is not None else shot.prompt
            )
            new_prompt = (
                edited_prompt.strip()
                if edited_prompt and edited_prompt.strip()
                else base_prompt
            )
            attempt_no = svc.write.repos.content.next_shot_attempt_no(sid)
            attempt = svc.write.repos.content.create_shot_attempt(
                shot_id=sid,
                attempt_no=attempt_no,
                nonce=svc.ids.new(),
                prompt_used=new_prompt,
                kind=k,
            )
            anchor = build_shot_anchor(svc.write.repos, sid)
            affected = [
                row.id
                for row in svc.write.repos.pipeline.list_stage_runs(run_id)
                if row.stage in stages_to_stale
                and row.status in ("succeeded", "pending", "running", "stale", "failed")
                and subjects_related(anchor, subject_from_stage_run(row))
            ]
            all_affected.update(affected)
            for row_id in affected:
                row = svc.write.repos.pipeline.get_stage_run(row_id)
                if row is not None and row.status == "failed":
                    svc.write.repos.pipeline.set_stage_run(
                        row_id, status="pending", clear_input_hash=True
                    )
                elif row is not None:
                    svc.write.repos.pipeline.mark_stale([row_id])
            svc.write.repos.audit.append(
                actor=ctx.actor,
                entity=f"shot:{sid}",
                event="shot_regenerate_requested",
                payload={
                    "run_id": run_id,
                    "shot_id": sid,
                    "stage": k,
                    "attempt_id": attempt.id,
                    "attempt_no": attempt_no,
                    "reason": reason,
                    "prompt_sha256_new": hashlib.sha256(new_prompt.encode("utf-8")).hexdigest(),
                },
            )
            created_attempts.append(
                {"shot_id": sid, "attempt_id": attempt.id, "attempt_no": attempt_no}
            )

        if reopen_from is not None:
            svc.write.repos.pipeline.set_run_status(run_id, RunStatus.RUNNING.value)
            if run.episode_id:
                svc.write.repos.content.set_episode_status(
                    run.episode_id, RunStatus.RUNNING.value
                )
        svc.write.repos.jobs.enqueue(
            kind="advance_run",
            payload={"run_id": run_id},
            dedupe_key=f"advance:{run_id}",
        )
        return {
            "run_id": run_id,
            "kind": k,
            "attempts": created_attempts,
            "staled_stage_runs": sorted(all_affected),
            "reopened_from": reopen_from,
        }

    return execute_action(
        svc,
        ctx=ctx,
        action="shot_regenerate",
        subject_kind="shots",
        subject_id=active_preview.subject_id,
        preview=active_preview,
        paid=True,
        payload={"run_id": run_id, "kind": k, "shot_ids": shot_ids, "reason": reason},
        fn=_run,
    )


def _dummy_subject_ref_keep_import_clean() -> type[SubjectRef]:
    return SubjectRef
