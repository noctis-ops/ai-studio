"""Export preflight, export execution, listing, and free render rebuild (§H, §N)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from studio.domain.enums import RunStatus
from studio.export.blocks import ExportInputs, collect_blocks
from studio.export.stage import ExportHandler, export_plan
from studio.pipeline.dag import Dag
from studio.pipeline.engine import Engine
from studio.pipeline.specs import production_specs
from studio.services._runtime import run_coro
from studio.services.actions import execute_action
from studio.services.db import Services
from studio.services.dto import (
    ActionContext,
    ActionResult,
    CostPreview,
    ExportPreflightView,
    ExportView,
    make_confirm_token,
)
from studio.services.errors import ConfirmationRequired, NotFound, PolicyRefused
from studio.services.redact import redact_payload


def _specs_for_run(profile: str, is_demo: bool) -> list[Any]:
    _ = profile
    if is_demo:
        from studio.demo.stages import demo_specs

        return list(demo_specs())
    return list(production_specs())


def _is_demo_run(svc: Services, run_id: str) -> bool:
    with svc.read.connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM stage_runs WHERE run_id = ? AND stage = 's14_bible_proposals' LIMIT 1",
            (run_id,),
        ).fetchone()
        if row is not None:
            return False
        s4p = conn.execute(
            "SELECT 1 FROM stage_runs WHERE run_id = ? AND stage = 's4p_media_preflight' LIMIT 1",
            (run_id,),
        ).fetchone()
        return s4p is None


def _deliverable_by_key(svc: Services, run_id: str, key: str) -> str:
    with svc.read.connect() as conn:
        run = conn.execute(
            "SELECT episode_id FROM pipeline_runs WHERE id = ?", (run_id,)
        ).fetchone()
        if run is None:
            raise NotFound(f"unknown run {run_id}")
        rows = conn.execute(
            "SELECT d.id, d.language, d.channel_id FROM deliverables d "
            "JOIN tracks t ON t.id = d.track_id WHERE t.episode_id = ?",
            (run["episode_id"],),
        ).fetchall()
    for row in rows:
        if key in (str(row["id"]), str(row["language"]), str(row["channel_id"])):
            return str(row["id"])
    raise NotFound(f"unknown deliverable {key!r} for run {run_id}")


def export_preflight(
    svc: Services,
    *,
    run_id: str,
    deliverable_id: str,
    override_commercial_use: bool = False,
    override_reason: str | None = None,
) -> ExportPreflightView:
    """Dry-run S13 export blockers & flags without creating any directory (§J)."""
    run = svc.write.repos.pipeline.get_run(run_id)
    if run is None:
        raise NotFound(f"unknown run {run_id}")
    dag = Dag(_specs_for_run(run.profile, _is_demo_run(svc, run_id)))
    engine = Engine(
        db=svc.write.db,
        repos=svc.write.repos,
        dag=dag,
        clock=svc.clock,
        config=svc.config,
        ids=svc.ids,
        llm_subset_only=False,
    )
    ctx = engine.context_for(run_id)
    plan = export_plan(ctx, deliverable_id, profile=run.profile)
    episode = (
        svc.write.repos.content.get_episode(run.episode_id)
        if run.episode_id
        else None
    )
    inputs = ExportInputs(
        profile=run.profile,
        models=plan.models,
        cues=plan.cues,
        source_ref=episode.source_ref if episode is not None else None,
        source_license=episode.source_license if episode is not None else None,
        checklist=plan.checklist,
        qc_status=str(plan.qc_report.get("status") or ""),
    )
    blocks = collect_blocks(
        inputs,
        override_commercial_use=override_commercial_use,
        override_reason=override_reason,
    )
    blockers = tuple(f"{b.code}: {b.detail}" for b in blocks.blockers)
    overridable = any(b.overridable for b in blocks.blockers)
    return ExportPreflightView(
        deliverable_id=deliverable_id,
        profile=run.profile,
        can_export_final=len(blockers) == 0,
        blockers=blockers if run.profile == "final" else (),
        draft_flags=blockers if run.profile != "final" else (),
        overrides_available=overridable,
    )


def list_exports(
    svc: Services,
    *,
    episode_id: str | None = None,
    deliverable_id: str | None = None,
) -> list[ExportView]:
    """List exports with redacted metadata.json and relative paths (§N)."""
    with svc.read.connect() as conn:
        sql = (
            "SELECT e.id, e.deliverable_id, e.render_asset_id, e.dir_path, "
            "e.profile, e.status, e.created_at "
            "FROM exports e "
            "JOIN deliverables d ON d.id = e.deliverable_id "
            "JOIN tracks t ON t.id = d.track_id "
        )
        params: list[Any] = []
        clauses: list[str] = []
        if deliverable_id is not None:
            clauses.append("e.deliverable_id = ?")
            params.append(deliverable_id)
        if episode_id is not None:
            clauses.append("t.episode_id = ?")
            params.append(episode_id)
        if clauses:
            sql += "WHERE " + " AND ".join(clauses) + " "
        sql += "ORDER BY e.created_at DESC, e.rowid DESC"
        rows = conn.execute(sql, params).fetchall()

    out: list[ExportView] = []
    for row in rows:
        raw_dir = Path(str(row["dir_path"]))
        dir_path = raw_dir if raw_dir.is_absolute() else (svc.home / raw_dir)
        try:
            rel_dir = str(dir_path.resolve().relative_to(svc.home))
        except ValueError:
            rel_dir = str(row["dir_path"])
        files: list[dict[str, Any]] = []
        metadata: dict[str, Any] = {}
        meta_path = dir_path / "metadata.json"
        if meta_path.is_file():
            try:
                loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    metadata = dict(redact_payload(loaded, home=svc.home))
                    raw_files = metadata.get("files")
                    if isinstance(raw_files, dict):
                        for name, info in sorted(raw_files.items()):
                            if isinstance(info, dict):
                                files.append(
                                    {
                                        "name": str(name),
                                        "sha256": info.get("sha256", ""),
                                        "size_bytes": int(info.get("size_bytes", 0)),
                                    }
                                )
            except (OSError, json.JSONDecodeError):
                pass
        out.append(
            ExportView(
                id=str(row["id"]),
                deliverable_id=str(row["deliverable_id"]),
                render_asset_id=str(row["render_asset_id"]),
                dir_path=str(row["dir_path"]),
                rel_dir_path=rel_dir,
                profile=str(row["profile"]),
                status=str(row["status"]),
                created_at=str(row["created_at"]),
                files=tuple(files),
                metadata=metadata,
            )
        )
    return out


def export_run(
    svc: Services,
    ctx: ActionContext,
    *,
    run_id: str,
    deliverable: str | None = None,
    override_commercial_use: bool = False,
    reason: str | None = None,
    enforce_typed_override: bool = True,
) -> ActionResult:
    """Export approved renders for a run (free: zero provider calls)."""
    run = svc.write.repos.pipeline.get_run(run_id)
    if run is None:
        raise NotFound(f"unknown run {run_id}")
    if override_commercial_use:
        cleaned_reason = (reason or "").strip()
        if not cleaned_reason:
            raise PolicyRefused("--override-commercial-use requires --reason")
        if enforce_typed_override and run.profile == "final" and len(cleaned_reason) < 20:
            raise PolicyRefused(
                "commercial-use override in final profile requires "
                "a reason of at least 20 characters"
            )
        if enforce_typed_override and run.profile == "final":
            expected_phrase = "override commercial use"
            if (ctx.typed_confirmation or "").strip() != expected_phrase:
                raise ConfirmationRequired(
                    f"typed confirmation required: {expected_phrase!r}",
                    remediation=f"Type {expected_phrase!r} to confirm overriding commercial use.",
                )

    target_id = _deliverable_by_key(svc, run_id, deliverable) if deliverable is not None else None
    preview = CostPreview(
        action="export_run",
        subject_kind="run",
        subject_id=run_id,
        estimate_musd=0,
        confirm_token=make_confirm_token(
            action="export_run",
            subject_kind="run",
            subject_id=run_id,
            estimate_musd=0,
        ),
        requires_typed_confirm=False,
    )

    def _run() -> dict[str, Any]:
        dag = Dag(_specs_for_run(run.profile, _is_demo_run(svc, run_id)))
        engine = Engine(
            db=svc.write.db,
            repos=svc.write.repos,
            dag=dag,
            clock=svc.clock,
            config=svc.config,
            ids=svc.ids,
            llm_subset_only=False,
        )
        ectx = engine.context_for(run_id)
        handler = ExportHandler(
            override_commercial_use=override_commercial_use,
            override_reason=(reason or "").strip() if override_commercial_use else None,
        )
        subjects = handler.subjects(ectx)
        if target_id is not None:
            subjects = [s for s in subjects if s.id == target_id]
        if not subjects:
            raise PolicyRefused("no deliverable to export for this run")
        results: list[dict[str, Any]] = []
        for subj in subjects:
            out = run_coro(handler.run(ectx, subj)).output
            results.append(
                {
                    "deliverable_id": subj.id,
                    "profile": out.get("profile"),
                    "dir_path": out.get("dir_path"),
                    "flags": [str(f.get("code")) for f in (out.get("export_flags") or [])],
                }
            )
        return {"run_id": run_id, "exports": results}

    return execute_action(
        svc,
        ctx=ctx,
        action="export_run",
        subject_kind="run",
        subject_id=run_id,
        preview=preview if ctx.confirm_token is not None else None,
        naturally_idempotent_free=True,
        payload={
            "deliverable": target_id,
            "override_commercial_use": override_commercial_use,
            "reason": reason,
        },
        fn=_run,
    )


def render_rebuild(
    svc: Services,
    ctx: ActionContext,
    *,
    run_id: str,
    deliverable: str | None = None,
) -> ActionResult:
    """Invalidate S11 + S12 so the free assembly and render QC run again."""
    run = svc.write.repos.pipeline.get_run(run_id)
    if run is None:
        raise NotFound(f"unknown run {run_id}")
    target_id = _deliverable_by_key(svc, run_id, deliverable) if deliverable is not None else None

    def _run() -> dict[str, Any]:
        rows = svc.write.repos.pipeline.list_stage_runs(run_id)
        candidates = [
            row.id
            for row in rows
            if row.stage in ("s11_assemble", "s12_render_qc")
            and row.status in ("succeeded", "pending", "running", "stale")
            and (target_id is None or row.subject_id == target_id)
        ]
        if candidates:
            svc.write.repos.pipeline.mark_stale(candidates)
        reopened = run.status in (RunStatus.COMPLETED.value, RunStatus.FAILED.value)
        if reopened:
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
        return {"run_id": run_id, "staled": candidates, "reopened": reopened}

    return execute_action(
        svc,
        ctx=ctx,
        action="render_rebuild",
        subject_kind="run",
        subject_id=run_id,
        naturally_idempotent_free=True,
        payload={"deliverable": target_id},
        fn=_run,
    )
