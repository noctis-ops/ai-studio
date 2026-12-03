"""UI-boundary error formatting and text redaction helpers (B8, §E4, §E9)."""

from __future__ import annotations

import logging
import traceback
from pathlib import Path
from typing import Any

from studio.services.errors import ServiceError
from studio.services.redact import redact_payload, redact_text, safe_error_id

_LOG = logging.getLogger("studio.ui")


def ui_redact_text(text: str, *, home: Path | None = None) -> str:
    """Redact secrets, URL queries, and home paths before displaying text in the UI."""
    return redact_text(text, home=home)


def ui_redact_payload(obj: Any, *, home: Path | None = None) -> Any:
    """Recursively redact a payload structure for display in the UI."""
    return redact_payload(obj, home=home)


def format_service_error(
    exc: Exception,
    *,
    home: Path | None = None,
) -> tuple[str, str, str]:
    """Return ``(error_id, safe_message, remediation)`` and log a redacted traceback."""
    tb_raw = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    tb_safe = redact_text(tb_raw, home=home)
    err_id, _ = safe_error_id(exc, home=home)
    _LOG.error("ui_error id=%s\n%s", err_id, tb_safe)

    if isinstance(exc, ServiceError):
        msg = redact_text(exc.message, home=home)
        rem = redact_text(exc.remediation, home=home) if exc.remediation else ""
        return err_id, msg, rem

    msg = redact_text(str(exc) or exc.__class__.__name__, home=home)
    return (
        err_id,
        msg,
        f"Check data/logs/ui.log for redacted error id {err_id}.",
    )
