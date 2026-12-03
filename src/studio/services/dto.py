"""Immutable DTOs and token helpers for `studio.services` (§E4, T-SVC-03)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from studio.core.canonical import canonical_text


def make_confirm_token(
    *,
    action: str,
    subject_kind: str,
    subject_id: str,
    estimate_musd: int,
    snapshot_hash: str = "",
) -> str:
    """Bind an operator confirmation token to action, subject, estimate, and snapshot."""
    raw = canonical_text(
        {
            "action": action,
            "subject_kind": subject_kind,
            "subject_id": subject_id,
            "estimate_musd": int(estimate_musd),
            "snapshot_hash": snapshot_hash,
        }
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


@dataclass(frozen=True)
class ActionContext:
    idempotency_key: str
    confirm_token: str | None = None
    typed_confirmation: str | None = None
    actor: str = "operator"


@dataclass(frozen=True)
class ActionResult:
    action: str
    subject_kind: str
    subject_id: str
    status: str
    replayed: bool = False
    operator_action_id: str = ""
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CostPreview:
    action: str
    subject_kind: str
    subject_id: str
    estimate_musd: int
    confirm_token: str
    requires_typed_confirm: bool
    typed_phrase: str | None = None
    snapshot_hash: str = ""
    buckets: dict[str, int] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)
    episode_spent_musd: int | None = None
    episode_cap_musd: int | None = None
    episode_remaining_musd: int | None = None
    month_spent_musd: int | None = None
    month_cap_musd: int | None = None
    month_remaining_musd: int | None = None
    verdict: str = "ok"


@dataclass(frozen=True)
class StageRunView:
    id: str
    stage: str
    subject_kind: str
    subject_id: str
    status: str
    attempt: int
    started_at: str | None = None
    finished_at: str | None = None
    error_message: str | None = None
    remediation: str | None = None
    purged_info: dict[str, Any] | None = None


@dataclass(frozen=True)
class JobView:
    id: str
    stage: str
    subject_id: str
    status: str
    attempt: int
    last_error: str | None = None
    updated_at: str = ""


@dataclass(frozen=True)
class RunView:
    id: str
    episode_id: str
    episode_title: str
    series_id: str
    profile: str
    status: str
    languages: tuple[str, ...] = ()
    aspects: tuple[str, ...] = ()
    spent_musd: int = 0
    cap_musd: int | None = None
    created_at: str = ""
    updated_at: str = ""
    stages: tuple[StageRunView, ...] = ()
    jobs: tuple[JobView, ...] = ()


@dataclass(frozen=True)
class GatePanelView:
    spent_musd: int
    reserved_musd: int
    estimate_musd: int
    estimate_by_bucket: dict[str, int]
    episode_cap_musd: int | None
    episode_remaining_musd: int | None
    month_cap_musd: int | None
    month_remaining_musd: int | None
    verdict: str
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class GateView:
    id: str
    run_id: str
    episode_id: str
    gate: str
    stage_label: str
    round: int
    status: str
    snapshot_hash: str
    created_at: str
    decided_at: str | None = None
    decided_by: str | None = None
    note: str | None = None
    presented_panel: GatePanelView | None = None
    live_panel: GatePanelView | None = None
    drift_fields: tuple[str, ...] = ()
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AttemptView:
    id: str
    shot_id: str
    kind: str
    attempt_no: int
    nonce: str
    qc_status: str
    qc_checks: tuple[dict[str, Any], ...] = ()
    cost_musd: int = 0
    asset_id: str | None = None
    conformed_asset_id: str | None = None
    prompt_used: str = ""
    rejection_note: str | None = None
    created_at: str = ""


@dataclass(frozen=True)
class ShotView:
    id: str
    episode_id: str
    track_id: str
    aspect: str
    seq_no: int
    status: str
    prompt: str
    clip_duration_ms: int | None = None
    clip_frames: int | None = None
    speed_factor: float = 1.0
    hold_frames: int = 0
    keyframe_attempts: int = 0
    clip_attempts: int = 0
    total_cost_musd: int = 0
    latest_keyframe: AttemptView | None = None
    latest_clip: AttemptView | None = None


@dataclass(frozen=True)
class NarrationLineView:
    id: str
    deliverable_id: str
    language: str
    scene_id: str
    shot_id: str | None
    seq_no: int
    text_original: str
    text_final: str
    version_hash: str
    diacritics_ratio: float
    billable_chars: int
    tts_cost_musd: int
    s5_succeeded: bool = False
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class NarrationPreview:
    changed_line_ids: tuple[str, ...]
    billable_chars_delta: int
    tts_repay_musd: int
    estimate_delta_musd: int
    stale_stages: tuple[str, ...]
    requires_repay_confirm: bool
    cost_preview: CostPreview


@dataclass(frozen=True)
class BudgetView:
    episode_id: str | None
    episode_spent_musd: int
    episode_cap_musd: int | None
    episode_remaining_musd: int | None
    month_ref: str
    month_spent_musd: int
    month_cap_musd: int | None
    month_remaining_musd: int | None
    global_spent_musd: int
    global_cap_musd: int | None
    kill_switch_tripped: bool
    by_model: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class LedgerEntryView:
    id: str
    ts: str
    capability: str
    model_key: str
    status: str
    cache_hit: bool
    cost_musd: int
    episode_id: str | None
    error_class: str | None = None
    potential_orphan: bool = False


@dataclass(frozen=True)
class ExportView:
    id: str
    deliverable_id: str
    render_asset_id: str
    dir_path: str
    rel_dir_path: str
    profile: str
    status: str
    created_at: str
    files: tuple[dict[str, Any], ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExportPreflightView:
    deliverable_id: str
    profile: str
    can_export_final: bool
    blockers: tuple[str, ...] = ()
    draft_flags: tuple[str, ...] = ()
    overrides_available: bool = False


@dataclass(frozen=True)
class ProposalView:
    id: str
    series_id: str
    episode_id: str
    base_bible_version: int
    current_bible_version: int
    status: str
    stale: bool
    facts: tuple[dict[str, Any], ...] = ()
    created_at: str = ""


@dataclass(frozen=True)
class BibleVersionView:
    series_id: str
    version: int
    sha256: str
    title: str
    created_by: str
    created_at: str
    content: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PurgePlanView:
    episode_id: str
    items: tuple[dict[str, Any], ...]
    total_bytes: int
    protected_counts: dict[str, int] = field(default_factory=dict)
    protected: int = 0
    total_count: int = 0


@dataclass(frozen=True)
class GcPlanView:
    cas_orphans: tuple[str, ...]
    scratch_files: tuple[str, ...]
    export_tmp_dirs: tuple[str, ...]
    total_bytes: int
    blocked_reason: str | None = None


@dataclass(frozen=True)
class DoctorRow:
    check: str
    status: str
    detail: str


@dataclass(frozen=True)
class WorkerStatusView:
    status: str
    pid: int | None = None
    started_at: str | None = None
    version: str | None = None
    lock_path: str = ""
    stale_info: bool = False


@dataclass(frozen=True)
class MediaRef:
    sha256: str
    kind: str
    exists: bool
    purged: bool = False
    purge_reason: str | None = None
    rel_path: str = ""
    abs_path: str | None = None
    size_bytes: int = 0
    too_large_inline: bool = False
    inline_limit_bytes: int = 0
    mime: str = "application/octet-stream"
