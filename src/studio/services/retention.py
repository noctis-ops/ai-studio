"""Retention, publish, purge, GC, and purged-asset repay services (§H, §N, H6.1, H6.2, H6.7)."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from studio.core.clock import Clock
from studio.core.ids import Ids
from studio.db.connection import Database
from studio.domain.errors import StudioError
from studio.retention.plan import build_plan
from studio.retention.plan import gc_plan as build_gc_plan
from studio.retention.publish import mark_published
from studio.retention.repay import find_purged_failure, record_repay_authorization
from studio.retention.run import run_gc, run_purge
from studio.services.actions import execute_action
from studio.services.db import Services
from studio.services.dto import (
    ActionContext,
    ActionResult,
    CostPreview,
    GcPlanView,
    PurgePlanView,
    make_confirm_token,
)
from studio.services.errors import ConfirmationRequired, PolicyRefused, map_domain_error

_WS_RE = re.compile(r"\s")


def _typed_threshold_musd(settings: Any) -> int:
    ui = getattr(settings, "ui", None)
    usd = float(getattr(ui, "typed_confirm_above_usd", 5.0))
    return round(usd * 1_000_000)


def validate_publish_url(url: str) -> str:
    cleaned = url.strip()
    if not cleaned:
        raise PolicyRefused("publish URL is required")
    if len(cleaned) > 2048:
        raise PolicyRefused("publish URL must be <= 2048 characters")
    if _WS_RE.search(cleaned):
        raise PolicyRefused("publish URL cannot contain whitespace")
    parts = urlsplit(cleaned)
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        raise PolicyRefused("publish URL must use http:// or https:// with a valid host")
    return cleaned


def publish_mark(
    svc: Services,
    ctx: ActionContext,
    *,
    deliverable_id: str,
    url: str,
    published_at: str | None = None,
    allow_non_final: bool = False,
    reason: str | None = None,
    require_typed_episode: bool = True,
) -> ActionResult:
    """Validate URL, check optional typed episode confirmation, and mark deliverable published."""
    cleaned_url = validate_publish_url(url)
    deliverable = svc.write.repos.content.get_deliverable(deliverable_id)
    if deliverable is None:
        raise map_domain_error(StudioError(f"unknown deliverable {deliverable_id}"))
    track = svc.write.repos.content.get_track(deliverable.track_id)
    episode_id = track.episode_id if track is not None else ""
    if require_typed_episode:
        if not ctx.typed_confirmation or ctx.typed_confirmation.strip() != episode_id:
            raise ConfirmationRequired(
                f"typed confirmation required: {episode_id!r}",
                remediation=f"Type the episode id {episode_id!r} to confirm publication.",
            )

    def _run() -> dict[str, Any]:
        try:
            return mark_published(
                svc.write.repos,
                deliverable_id=deliverable_id,
                url=cleaned_url,
                published_at=published_at,
                clock=svc.clock,
                actor=ctx.actor,
                allow_non_final=allow_non_final,
                reason=reason,
            )
        except StudioError as exc:
            raise map_domain_error(exc) from exc

    return execute_action(
        svc,
        ctx=ctx,
        action="publish_mark",
        subject_kind="deliverable",
        subject_id=deliverable_id,
        naturally_idempotent_free=True,
        payload={
            "deliverable_id": deliverable_id,
            "url": cleaned_url,
            "allow_non_final": allow_non_final,
            "reason": reason,
        },
        fn=_run,
    )


def purge_plan(svc: Services, *, episode_id: str) -> PurgePlanView:
    """Compute purgeable items and protected summary without deleting."""
    try:
        plan = build_plan(
            svc.write.repos,
            svc.write.db,
            episode_id=episode_id,
            settings=svc.settings,
            clock=svc.clock,
        )
    except StudioError as exc:
        raise map_domain_error(exc) from exc
    return PurgePlanView(
        episode_id=plan.episode_id,
        items=tuple(plan.summary()),
        total_bytes=int(plan.total_bytes),
        protected_counts={str(k): int(v) for k, v in plan.protected_reasons.items()},
        protected=int(plan.protected),
        total_count=len(plan.items),
    )


def purge_run(
    svc: Services,
    ctx: ActionContext,
    *,
    episode_id: str,
    require_typed_prefix: bool = True,
) -> ActionResult:
    """Execute episode purge after verifying typed episode-id prefix confirmation (T-UI-07)."""
    if require_typed_prefix:
        prefix = episode_id[:8]
        typed = (ctx.typed_confirmation or "").strip()
        if not typed or not episode_id.startswith(typed) or len(typed) < min(4, len(prefix)):
            raise ConfirmationRequired(
                f"typed confirmation required: episode id or prefix (e.g. {prefix!r})",
                remediation=(
                    f"Type the episode id {episode_id!r} (or its prefix {prefix!r}) "
                    "to confirm purge."
                ),
            )

    def _run() -> dict[str, Any]:
        try:
            result = run_purge(
                svc.write.repos,
                svc.write.db,
                episode_id=episode_id,
                settings=svc.settings,
                clock=svc.clock,
                dry_run=False,
            )
        except StudioError as exc:
            raise map_domain_error(exc) from exc
        return {
            "episode_id": episode_id,
            "deleted_count": len(result.deleted),
            "deleted_bytes": int(result.deleted_bytes),
            "deleted_classes": sorted({item.purge_class for item in result.deleted}),
            "newly_protected": len(result.newly_protected),
            "missing": len(result.missing),
            "skipped_locked": [str(p) for p in result.skipped_locked],
            "ok": result.ok,
        }

    return execute_action(
        svc,
        ctx=ctx,
        action="purge_run",
        subject_kind="episode",
        subject_id=episode_id,
        naturally_idempotent_free=True,
        payload={"episode_id": episode_id},
        fn=_run,
    )


def gc_plan(svc: Services) -> GcPlanView:
    """Compute global GC candidates without deleting."""
    try:
        plan = build_gc_plan(
            svc.write.db,
            settings=svc.settings,
            clock=svc.clock,
        )
    except StudioError as exc:
        return GcPlanView(
            cas_orphans=(),
            scratch_files=(),
            export_tmp_dirs=(),
            total_bytes=0,
            blocked_reason=str(exc),
        )
    total = 0
    for key in ("cas_orphan", "scratch", "export_tmp"):
        total += len(plan.get(key, []))
    return GcPlanView(
        cas_orphans=tuple(plan.get("cas_orphan", [])),
        scratch_files=tuple(plan.get("scratch", [])),
        export_tmp_dirs=tuple(plan.get("export_tmp", [])),
        total_bytes=total,
        blocked_reason=None,
    )


def gc_run(svc: Services, ctx: ActionContext, *, dry_run: bool = False) -> ActionResult:
    """Run global GC (refuses if worker lock or in-flight run active, H6.1)."""
    def _run() -> dict[str, Any]:
        try:
            res = run_gc(
                svc.write.repos,
                svc.write.db,
                settings=svc.settings,
                clock=svc.clock,
                dry_run=dry_run,
            )
        except StudioError as exc:
            raise map_domain_error(exc) from exc
        return dict(res)

    return execute_action(
        svc,
        ctx=ctx,
        action="gc_run",
        subject_kind="workspace",
        subject_id="gc",
        naturally_idempotent_free=True,
        payload={"dry_run": dry_run},
        fn=_run,
    )


def repay_preview(
    db: Database,
    *,
    settings: Any = None,
    run_id: str,
    stage: str,
    subject: str | None = None,
) -> CostPreview:
    """Return a zero-side-effect `CostPreview` for authorizing repay of a purged asset."""
    info = find_purged_failure(db, run_id=run_id, stage=stage, subject=subject)
    est = int(info.estimated_repay_musd)
    threshold = _typed_threshold_musd(settings)
    needs_typed = est > threshold
    phrase = f"repay {info.stage} {info.subject}".strip() if needs_typed else None
    token = make_confirm_token(
        action="authorize_repay",
        subject_kind="cache_key",
        subject_id=info.cache_key,
        estimate_musd=est,
        snapshot_hash=info.sha,
    )
    return CostPreview(
        action="authorize_repay",
        subject_kind="cache_key",
        subject_id=info.cache_key,
        estimate_musd=est,
        confirm_token=token,
        requires_typed_confirm=needs_typed,
        typed_phrase=phrase,
        snapshot_hash=info.sha,
        buckets={info.kind or "repay": est},
        details={
            "run_id": info.run_id,
            "episode_id": info.episode_id,
            "stage": info.stage,
            "subject": info.subject,
            "sha": info.sha,
            "kind": info.kind,
            "cache_key": info.cache_key,
        },
    )


def authorize_repay(
    db: Database,
    clock: Clock,
    ids: Ids,
    *,
    settings: Any = None,
    run_id: str | None = None,
    stage: str = "",
    subject: str | None = None,
    cache_key: str | None = None,
    sha: str = "",
    kind: str = "",
    estimated_repay_musd: int = 0,
    confirm_token: str | None = None,
    typed_confirmation: str | None = None,
    actor: str = "operator",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Write a one-shot, cache-key-scoped, audited repay authorization row."""
    resolved_subject = subject or ""
    resolved_sha = sha
    resolved_kind = kind
    resolved_est = int(estimated_repay_musd)
    resolved_key = cache_key or ""
    episode_id: str | None = None

    if run_id is not None and stage and not resolved_key:
        preview = repay_preview(
            db, settings=settings, run_id=run_id, stage=stage, subject=subject
        )
        if confirm_token is not None and confirm_token != preview.confirm_token:
            raise StudioError("repay cost preview changed; refresh and confirm again")
        if preview.requires_typed_confirm and (
            typed_confirmation is None or typed_confirmation.strip() != (preview.typed_phrase or "")
        ):
            raise StudioError(f"typed confirmation required: {preview.typed_phrase!r}")
        resolved_key = preview.subject_id
        resolved_sha = str(preview.details.get("sha") or "")
        resolved_kind = str(preview.details.get("kind") or "")
        resolved_subject = str(preview.details.get("subject") or "")
        resolved_est = int(preview.estimate_musd)
        episode_id = (
            str(preview.details["episode_id"])
            if preview.details.get("episode_id")
            else None
        )
    elif not resolved_key:
        raise StudioError("authorize_repay requires either (run_id, stage) or cache_key")

    oa_id = record_repay_authorization(
        db,
        clock,
        ids,
        cache_key=resolved_key,
        run_id=run_id,
        episode_id=episode_id,
        stage=stage,
        subject=resolved_subject,
        sha=resolved_sha,
        kind=resolved_kind,
        estimated_repay_musd=resolved_est,
        actor=actor,
        idempotency_key=idempotency_key,
    )
    return {
        "operator_action_id": oa_id,
        "cache_key": resolved_key,
        "estimated_repay_musd": resolved_est,
        "sha": resolved_sha,
        "stage": stage,
        "subject": resolved_subject,
    }
