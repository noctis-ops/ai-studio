"""Run listing, detail, creation preview/start, and resume services (§H, §I)."""

from __future__ import annotations

import json
from typing import Any

from studio.config.prompts import load_prompt
from studio.domain.enums import Profile
from studio.domain.errors import AssetPurged, RegistryError, StudioError
from studio.pipeline.dag import Dag
from studio.pipeline.engine import Engine
from studio.pipeline.specs import production_specs
from studio.production import project_llm_cost_musd, seed_production
from studio.services.actions import execute_action
from studio.services.db import Services
from studio.services.dto import (
    ActionContext,
    ActionResult,
    CostPreview,
    JobView,
    RunView,
    StageRunView,
    make_confirm_token,
)
from studio.services.errors import NotFound, PolicyRefused, map_domain_error
from studio.services.redact import redact_payload, redact_text


def list_runs(svc: Services, *, limit: int = 50) -> list[RunView]:
    with svc.read.connect() as conn:
        rows = conn.execute(
            """
            SELECT pr.*, e.title AS ep_title, e.series_id, e.languages_json, e.aspects_json
            FROM pipeline_runs pr
            LEFT JOIN episodes e ON e.id = pr.episode_id
            ORDER BY pr.created_at DESC, pr.rowid DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        out: list[RunView] = []
        for r in rows:
            ep_id = str(r["episode_id"] or "")
            spent_row = conn.execute(
                "SELECT COALESCE(SUM(actual_cost_musd), 0) "
                "FROM provider_calls WHERE episode_id = ?",
                (ep_id,),
            ).fetchone()
            cap_row = conn.execute(
                "SELECT cap_musd FROM budgets WHERE scope = 'episode' AND scope_ref = ?",
                (ep_id,),
            ).fetchone()
            langs = tuple(json.loads(str(r["languages_json"] or "[]")))
            aspects = tuple(json.loads(str(r["aspects_json"] or "[]")))
            out.append(
                RunView(
                    id=str(r["id"]),
                    episode_id=ep_id,
                    episode_title=str(r["ep_title"] or ""),
                    series_id=str(r["series_id"] or ""),
                    profile=str(r["profile"]),
                    status=str(r["status"]),
                    languages=langs,
                    aspects=aspects,
                    spent_musd=int(spent_row[0]) if spent_row else 0,
                    cap_musd=(
                        int(cap_row["cap_musd"])
                        if cap_row and cap_row["cap_musd"] is not None
                        else None
                    ),
                    created_at=str(r["created_at"]),
                    updated_at=str(r["updated_at"]),
                )
            )
    return out


def get_run(svc: Services, run_id: str) -> RunView:
    with svc.read.connect() as conn:
        r = conn.execute(
            """
            SELECT pr.*, e.title AS ep_title, e.series_id, e.languages_json, e.aspects_json
            FROM pipeline_runs pr
            LEFT JOIN episodes e ON e.id = pr.episode_id
            WHERE pr.id = ?
            """,
            (run_id,),
        ).fetchone()
        if r is None:
            raise NotFound(f"unknown run {run_id}")
        ep_id = str(r["episode_id"] or "")
        spent_row = conn.execute(
            "SELECT COALESCE(SUM(actual_cost_musd), 0) FROM provider_calls WHERE episode_id = ?",
            (ep_id,),
        ).fetchone()
        cap_row = conn.execute(
            "SELECT cap_musd FROM budgets WHERE scope = 'episode' AND scope_ref = ?",
            (ep_id,),
        ).fetchone()
        sr_rows = conn.execute(
            "SELECT * FROM stage_runs WHERE run_id = ? ORDER BY rowid ASC",
            (run_id,),
        ).fetchall()
        fail_events = conn.execute(
            "SELECT event, payload_json FROM audit_events "
            "WHERE event IN ('stage_run_failed', 'cache_hit_purged') "
            "ORDER BY rowid DESC LIMIT 500"
        ).fetchall()
        job_rows = conn.execute(
            "SELECT * FROM jobs ORDER BY created_at DESC, rowid DESC"
        ).fetchall()

    fail_by_sr: dict[str, dict[str, Any]] = {}
    for ev in fail_events:
        try:
            pl = json.loads(str(ev["payload_json"] or "{}"))
        except (ValueError, TypeError):
            continue
        if isinstance(pl, dict):
            sr_id_key = str(pl.get("stage_run_id") or "")
            if sr_id_key and sr_id_key not in fail_by_sr:
                fail_by_sr[sr_id_key] = pl

    stages: list[StageRunView] = []
    for sr in sr_rows:
        sr_id = str(sr["id"])
        fail_pl = fail_by_sr.get(sr_id) or {}
        raw_err = fail_pl.get("error") or fail_pl.get("error_message")
        if raw_err is None and sr["output_json"]:
            try:
                out_obj = json.loads(str(sr["output_json"]))
                if isinstance(out_obj, dict) and out_obj.get("error"):
                    raw_err = out_obj.get("error")
            except (ValueError, TypeError):
                raw_err = None
        err = redact_text(str(raw_err), home=svc.home) if raw_err else None
        purged_info: dict[str, Any] | None = None
        if str(sr["status"]) == "failed" and (
            fail_pl.get("error_type") == "AssetPurged"
            or (err and ("purged" in err.lower() or "assetpurged" in err.lower()))
        ):
            from studio.retention.repay import find_purged_failure

            try:
                info = find_purged_failure(
                    svc.write.db,
                    run_id=run_id,
                    stage=str(sr["stage"]),
                    subject=str(sr["subject_id"]),
                )
                purged_info = {
                    "stage": info.stage,
                    "subject": info.subject,
                    "sha": info.sha,
                    "kind": info.kind,
                    "cache_key": info.cache_key,
                    "estimated_repay_musd": int(info.estimated_repay_musd),
                }
            except Exception:
                purged_info = None
        stages.append(
            StageRunView(
                id=sr_id,
                stage=str(sr["stage"]),
                subject_kind=str(sr["subject_scope"]),
                subject_id=str(sr["subject_id"]),
                status=str(sr["status"]),
                attempt=int(fail_pl.get("attempt") or 1),
                started_at=str(sr["created_at"]),
                finished_at=(
                    str(sr["updated_at"])
                    if str(sr["status"]) in ("succeeded", "failed", "skipped")
                    else None
                ),
                error_message=err,
                remediation=("Authorize repay and resume." if purged_info else None),
                purged_info=purged_info,
            )
        )

    jobs: list[JobView] = []
    for j in job_rows:
        payload = json.loads(str(j["payload_json"] or "{}"))
        if payload.get("run_id") != run_id:
            continue
        jobs.append(
            JobView(
                id=str(j["id"]),
                stage=str(j["kind"]),
                subject_id=str(payload.get("run_id") or ""),
                status=str(j["status"]),
                attempt=int(j["attempt"] or 0),
                last_error=None,
                updated_at=str(j["updated_at"]),
            )
        )

    return RunView(
        id=str(r["id"]),
        episode_id=ep_id,
        episode_title=str(r["ep_title"] or ""),
        series_id=str(r["series_id"] or ""),
        profile=str(r["profile"]),
        status=str(r["status"]),
        languages=tuple(json.loads(str(r["languages_json"] or "[]"))),
        aspects=tuple(json.loads(str(r["aspects_json"] or "[]"))),
        spent_musd=int(spent_row[0]) if spent_row else 0,
        cap_musd=int(cap_row["cap_musd"]) if cap_row and cap_row["cap_musd"] is not None else None,
        created_at=str(r["created_at"]),
        updated_at=str(r["updated_at"]),
        stages=tuple(stages),
        jobs=tuple(jobs),
    )


def final_profile_eligibility(svc: Services) -> tuple[bool, str | None]:
    """Return `(eligible, reason_if_not)` using exact registry exportability rules."""
    try:
        resolved = svc.config.registry.resolve_profile(Profile.FINAL.value)
        svc.config.registry.assert_exportable(resolved)
        return True, None
    except StudioError as exc:
        return False, redact_text(str(exc), home=svc.home)


def create_run_preview(
    svc: Services,
    *,
    mode: str,
    profile: str,
    languages: list[str] | None = None,
    aspects: list[str] | None = None,
) -> CostPreview:
    """Preview cost of starting a demo or production run (T-SVC-02: zero provider calls)."""
    m = mode.strip().lower()
    if m not in ("demo", "production"):
        raise PolicyRefused(f"mode must be 'demo' or 'production', got {mode!r}")
    try:
        profile_enum = Profile(profile.strip().lower())
    except ValueError as exc:
        raise PolicyRefused(f"unknown profile {profile!r}") from exc

    if m == "demo":
        token = make_confirm_token(
            action="start_run",
            subject_kind="mode",
            subject_id=f"demo:{profile_enum.value}",
            estimate_musd=0,
        )
        return CostPreview(
            action="start_run",
            subject_kind="mode",
            subject_id=f"demo:{profile_enum.value}",
            estimate_musd=0,
            confirm_token=token,
            requires_typed_confirm=False,
            details={"mode": "demo", "profile": profile_enum.value},
        )

    if profile_enum is Profile.SANDBOX:
        raise PolicyRefused("production runs cannot use the 'sandbox' profile")

    try:
        resolved = svc.config.registry.resolve_llm_subset(profile_enum.value)
        if profile_enum is Profile.FINAL:
            svc.config.registry.assert_exportable(resolved)
    except (RegistryError, StudioError) as exc:
        raise map_domain_error(exc) from exc

    director_text, director_sha = load_prompt("director_prompt", home=svc.home)
    pack_cap_chars = svc.settings.text_pipeline.context_token_budget * 2
    n_tracks = len(aspects) if aspects else len(svc.settings.aspects)
    n_languages = len(languages) if languages else len(svc.settings.languages)
    cost_rows = project_llm_cost_musd(
        svc.config,
        resolved,
        n_tracks=n_tracks,
        n_deliverables=n_tracks * n_languages,
        director_chars=len(director_text),
        pack_cap_chars=pack_cap_chars,
        tashkeel_retries=svc.settings.text_pipeline.tashkeel_retry,
    )
    total = sum(musd for _label, musd in cost_rows)
    threshold = round(float(svc.settings.ui.typed_confirm_above_usd) * 1_000_000)
    needs_typed = total > threshold
    phrase = f"start production {profile_enum.value}" if needs_typed else None
    token = make_confirm_token(
        action="start_run",
        subject_kind="mode",
        subject_id=f"production:{profile_enum.value}",
        estimate_musd=total,
        snapshot_hash=director_sha[:16],
    )
    return CostPreview(
        action="start_run",
        subject_kind="mode",
        subject_id=f"production:{profile_enum.value}",
        estimate_musd=total,
        confirm_token=token,
        requires_typed_confirm=needs_typed,
        typed_phrase=phrase,
        snapshot_hash=director_sha[:16],
        buckets={"llm": total},
        details={
            "mode": "production",
            "profile": profile_enum.value,
            "breakdown": [{"label": lbl, "musd": musd} for lbl, musd in cost_rows],
            "director_sha": director_sha[:16],
        },
    )


def start_run(
    svc: Services,
    ctx: ActionContext,
    *,
    mode: str,
    profile: str,
    concept: str | None = None,
    series_id: str | None = None,
    languages: list[str] | None = None,
    aspects: list[str] | None = None,
    auto_approve: bool = False,
    allow_paid_llm: bool = False,
    source_kind: str = "original",
    source_ref: str | None = None,
    source_license: str | None = None,
    preview: CostPreview | None = None,
) -> ActionResult:
    """Seed and enqueue a new demo or production pipeline run (§I, T-SVC-02)."""
    m = mode.strip().lower()
    profile_enum = Profile(profile.strip().lower())
    if auto_approve and profile_enum is Profile.FINAL:
        raise PolicyRefused("the final profile never auto-approves; human review is mandatory")
    if source_kind == "adaptation" and (
        not (source_ref or "").strip() or not (source_license or "").strip()
    ):
        raise PolicyRefused("adaptation episodes require both source_ref and source_license")
    if m == "production":
        if not allow_paid_llm:
            raise PolicyRefused("production runs require allow_paid_llm=True acknowledgment")
        if not (concept or "").strip():
            raise PolicyRefused("production runs require a non-empty concept")

    active_preview = preview or create_run_preview(
        svc, mode=m, profile=profile_enum.value, languages=languages, aspects=aspects
    )

    def _run() -> dict[str, Any]:
        if m == "demo":
            from studio.demo.seed import seed_demo

            resolved = svc.config.registry.resolve_profile(profile_enum.value)
            if profile_enum is Profile.FINAL:
                svc.config.registry.assert_exportable(resolved, audit=svc.write.repos.audit)
            seeded = seed_demo(
                svc.config, svc.write.repos, languages=languages, aspects=aspects, ids=svc.ids
            )
            snapshot = svc.config.registry.registry_snapshot(resolved)
            ep_id = seeded.episode_id
            track_ids = list(seeded.track_ids)
            deliv_ids = list(seeded.deliverable_ids)
            out_series = seeded.series_id
        else:
            resolved = svc.config.registry.resolve_llm_subset(profile_enum.value)
            if profile_enum is Profile.FINAL:
                svc.config.registry.assert_exportable(resolved, audit=svc.write.repos.audit)
            seeded_prod = seed_production(
                svc.config,
                svc.write.repos,
                concept=concept or "",
                series_id=series_id,
                languages=languages,
                aspects=aspects,
                ids=svc.ids,
            )
            snapshot = svc.config.registry.registry_snapshot(resolved)
            ep_id = seeded_prod.episode_id
            track_ids = list(seeded_prod.track_ids)
            deliv_ids = list(seeded_prod.deliverable_ids)
            out_series = seeded_prod.series_id

        if source_kind == "adaptation" and (source_ref or source_license):
            with svc.write.connect() as conn:
                conn.execute(
                    "UPDATE episodes SET source_ref = ?, source_license = ? WHERE id = ?",
                    ((source_ref or "").strip(), (source_license or "").strip(), ep_id),
                )

        run_row = svc.write.repos.pipeline.create_run(
            episode_id=ep_id,
            profile=profile_enum.value,
            auto_approve=auto_approve,
            config_snapshot_json=json.dumps(
                snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ),
        )
        svc.write.repos.jobs.enqueue(
            kind="advance_run",
            payload={"run_id": run_row.id},
            dedupe_key=f"advance:{run_row.id}",
        )
        return {
            "run_id": run_row.id,
            "episode_id": ep_id,
            "series_id": out_series,
            "profile": profile_enum.value,
            "tracks": track_ids,
            "deliverables": deliv_ids,
        }

    return execute_action(
        svc,
        ctx=ctx,
        action="start_run",
        subject_kind="mode",
        subject_id=active_preview.subject_id,
        preview=active_preview if ctx.confirm_token is not None else None,
        paid=(m == "production"),
        naturally_idempotent_free=(m == "demo"),
        payload={"mode": m, "profile": profile_enum.value, "series_id": series_id},
        fn=_run,
    )


def resume_run(
    svc: Services,
    ctx: ActionContext,
    *,
    run_id: str,
    production: bool = False,
) -> ActionResult:
    """Resume a halted_budget or failed run via Engine.resume_run (never calls provider)."""
    run = svc.write.repos.pipeline.get_run(run_id)
    if run is None:
        raise NotFound(f"unknown run {run_id}")

    def _run() -> dict[str, Any]:
        specs = production_specs() if production else None
        if specs is None:
            is_demo = not any(
                r.stage == "s4p_media_preflight"
                for r in svc.write.repos.pipeline.list_stage_runs(run_id)
            )
            if is_demo:
                from studio.demo.stages import demo_specs

                specs = demo_specs()
            else:
                specs = production_specs()
        engine = Engine(
            db=svc.write.db,
            repos=svc.write.repos,
            dag=Dag(specs),
            clock=svc.clock,
            config=svc.config,
            ids=svc.ids,
            llm_subset_only=False,
        )
        try:
            engine.resume_run(run_id)
        except (StudioError, AssetPurged) as exc:
            raise map_domain_error(exc) from exc
        return {"run_id": run_id, "resumed": True}

    return execute_action(
        svc,
        ctx=ctx,
        action="resume_run",
        subject_kind="run",
        subject_id=run_id,
        naturally_idempotent_free=True,
        payload={"run_id": run_id, "production": production},
        fn=_run,
    )


def audit_events(svc: Services, *, limit: int = 100) -> list[dict[str, Any]]:
    """Return recent audit events with redacted payloads."""
    with svc.read.connect() as conn:
        rows = conn.execute(
            "SELECT id, ts, actor, entity, event, payload_json "
            "FROM audit_events ORDER BY ts DESC, rowid DESC LIMIT ?",
            (limit,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        raw_payload = json.loads(str(r["payload_json"] or "{}"))
        payload = (
            redact_payload(raw_payload, home=svc.home)
            if isinstance(raw_payload, dict)
            else raw_payload
        )
        out.append(
            {
                "id": str(r["id"]),
                "ts": str(r["ts"]),
                "actor": redact_text(str(r["actor"]), home=svc.home),
                "entity": str(r["entity"]),
                "event": str(r["event"]),
                "payload": payload,
            }
        )
    return out


def episode_deliverables(svc: Services, *, episode_id: str) -> list[dict[str, Any]]:
    """Return deliverables for an episode (language, aspect, safety, publish status)."""
    with svc.read.connect() as conn:
        rows = conn.execute(
            "SELECT d.id, d.track_id, t.aspect, d.language, d.channel_id, "
            "d.safety_status, d.metadata_json, d.published_at, d.published_url "
            "FROM deliverables d JOIN tracks t ON t.id = d.track_id "
            "WHERE t.episode_id = ? ORDER BY t.aspect, d.language",
            (episode_id,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        meta = json.loads(str(r["metadata_json"] or "{}")) if r["metadata_json"] else {}
        out.append(
            {
                "id": str(r["id"]),
                "track_id": str(r["track_id"]),
                "aspect": str(r["aspect"]),
                "language": str(r["language"]),
                "channel_id": str(r["channel_id"]),
                "safety_status": str(r["safety_status"]),
                "metadata": redact_payload(meta, home=svc.home) if isinstance(meta, dict) else {},
                "published_at": str(r["published_at"]) if r["published_at"] else None,
                "published_url": (
                    redact_text(str(r["published_url"]), home=svc.home)
                    if r["published_url"]
                    else None
                ),
            }
        )
    return out


def episode_script(svc: Services, *, episode_id: str) -> dict[str, Any]:
    """Return scenes and shot plan per track for an episode."""
    with svc.read.connect() as conn:
        tracks = conn.execute(
            "SELECT id, aspect FROM tracks WHERE episode_id = ? ORDER BY aspect",
            (episode_id,),
        ).fetchall()
        scenes_by_track: dict[str, list[dict[str, Any]]] = {}
        shots_by_track: dict[str, list[dict[str, Any]]] = {}
        for t in tracks:
            tid = str(t["id"])
            s_rows = conn.execute(
                "SELECT id, scene_no, shot_from, shot_to, music_mood, intensity "
                "FROM scenes WHERE track_id = ? ORDER BY scene_no",
                (tid,),
            ).fetchall()
            scenes_by_track[tid] = [
                {
                    "id": str(sr["id"]),
                    "scene_no": int(sr["scene_no"]),
                    "shot_from": int(sr["shot_from"]),
                    "shot_to": int(sr["shot_to"]),
                    "music_mood": str(sr["music_mood"]),
                    "intensity": float(sr["intensity"]),
                }
                for sr in s_rows
            ]
            sh_rows = conn.execute(
                "SELECT id, shot_no, prompt FROM shots WHERE track_id = ? ORDER BY shot_no",
                (tid,),
            ).fetchall()
            shots_by_track[tid] = [
                {
                    "id": str(shr["id"]),
                    "shot_no": int(shr["shot_no"]),
                    "prompt": redact_text(str(shr["prompt"]), home=svc.home),
                }
                for shr in sh_rows
            ]
    return {
        "tracks": [{"id": str(t["id"]), "aspect": str(t["aspect"])} for t in tracks],
        "scenes_by_track": scenes_by_track,
        "shots_by_track": shots_by_track,
        "deliverables": episode_deliverables(svc, episode_id=episode_id),
    }
