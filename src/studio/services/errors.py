"""Typed service-layer error hierarchy and domain error mapping (§E4)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from studio.domain.errors import (
    AssetNotFoundError,
    AssetPurged,
    BudgetExceeded,
    CommercialUseNotVerified,
    ConfigError,
    EpisodeClosed,
    ExportNotReady,
    GateNotCleared,
    GatePolicyError,
    GcRefused,
    KillSwitchTripped,
    LockHeldError,
    PreflightError,
    ProposalStale,
    StudioError,
)
from studio.services.redact import redact_text


class ServiceError(Exception):
    """Base error raised by `studio.services` with user-safe message and remediation."""

    code: str = "service_error"

    def __init__(
        self,
        message: str,
        *,
        remediation: str = "",
        code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.remediation = remediation
        if code is not None:
            self.code = code
        self.details: dict[str, Any] = dict(details or {})


class NotFound(ServiceError):
    code = "not_found"


class Conflict(ServiceError):
    code = "conflict"


class StaleSnapshot(ServiceError):
    code = "stale_snapshot"


class CostChanged(ServiceError):
    code = "cost_changed"


class ConfirmationRequired(ServiceError):
    code = "confirmation_required"


class PolicyRefused(ServiceError):
    code = "policy_refused"


class InDoubt(ServiceError):
    code = "in_doubt"


def map_domain_error(exc: Exception, *, home: Path | None = None) -> ServiceError:
    """Translate a domain/DB exception into a typed `ServiceError` with remediation."""
    if isinstance(exc, ServiceError):
        return exc
    msg = redact_text(str(exc) or exc.__class__.__name__, home=home)
    if isinstance(exc, ProposalStale):
        return StaleSnapshot(
            msg,
            remediation="Regenerate the proposal against the latest Series Bible version.",
            code="proposal_stale",
        )
    if isinstance(exc, KillSwitchTripped):
        return PolicyRefused(
            msg,
            remediation=(
                "Reset the kill switch on the Budget page "
                "(or `studio budget reset`) before continuing."
            ),
            code="kill_switch_tripped",
        )
    if isinstance(exc, BudgetExceeded):
        return PolicyRefused(
            msg,
            remediation="Raise the cap on the Budget page or trim scope before resuming.",
            code="budget_exceeded",
        )
    if isinstance(exc, EpisodeClosed):
        return PolicyRefused(
            msg,
            remediation=(
                "Published/archived episodes do not accept new paid work; "
                "only free export/purge actions are allowed."
            ),
            code="episode_closed",
        )
    if isinstance(exc, CommercialUseNotVerified):
        return PolicyRefused(
            msg,
            remediation=(
                "Use a commercially verified model or explicitly supply an export override "
                "with a >=20 char reason."
            ),
            code="commercial_use_not_verified",
        )
    if isinstance(exc, (GatePolicyError, GateNotCleared, ExportNotReady, PreflightError)):
        return PolicyRefused(
            msg,
            remediation="Resolve the prerequisite gate or preflight blocker and try again.",
            code="policy_refused",
        )
    if isinstance(exc, (LockHeldError, GcRefused)):
        return Conflict(
            msg,
            remediation=(
                "Stop the active worker or wait for in-flight runs to settle before retrying."
            ),
            code="conflict",
        )
    if isinstance(exc, AssetPurged):
        return Conflict(
            msg,
            remediation="Preview and authorize repay for the purged cache key, then resume.",
            code="asset_purged",
            details={
                "sha": exc.sha,
                "kind": exc.kind,
                "stage": exc.stage,
                "subject": exc.subject,
                "cache_key": exc.cache_key,
                "estimated_repay_musd": int(exc.estimated_repay_musd),
            },
        )
    if isinstance(exc, (KeyError, AssetNotFoundError)):
        return NotFound(
            msg,
            remediation="Verify the requested resource exists in this workspace.",
            code="not_found",
        )
    if isinstance(exc, ConfigError):
        return PolicyRefused(
            msg,
            remediation="Fix the YAML configuration under configs/ and re-run `studio doctor`.",
            code="config_error",
        )
    if isinstance(exc, StudioError):
        return PolicyRefused(msg, remediation="Check the details and retry.", code="studio_error")
    return ServiceError(msg, remediation="Inspect logs for details and retry.")
