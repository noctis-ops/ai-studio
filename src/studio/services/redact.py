"""Boundary redaction for logs, errors, audit payloads, and UI strings (§E9)."""

from __future__ import annotations

import logging
import os
import re
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit, urlunsplit

logger = logging.getLogger(__name__)

_SECRET_ENV_RE = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)", re.IGNORECASE)
_URL_RE = re.compile(r"https?://[^\s'\"<>]+")
_OPAQUE_TOKEN_RE = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{8,}|[A-Za-z0-9_-]{32,})\b")
_FAL_KV_RE = re.compile(r"(fal[_-]?key[=:\s]+)\S+", re.IGNORECASE)
_SENSITIVE_PARAM_RE = re.compile(
    r"(signature|sig|token|key|secret|auth|credential|x-amz-)", re.IGNORECASE
)
_MIN_SECRET_LEN = 8


def collect_secret_values(home: Path | None = None) -> list[str]:
    """Return distinct secret values >= 8 chars from env vars and `.env` files."""
    secrets: set[str] = set()
    for name, val in os.environ.items():
        if val and len(val) >= _MIN_SECRET_LEN and _SECRET_ENV_RE.search(name):
            secrets.add(val)

    env_paths: list[Path] = []
    if home is not None:
        env_paths.append(home / ".env")
    env_home = os.environ.get("STUDIO_HOME")
    if env_home:
        env_paths.append(Path(env_home) / ".env")
    env_paths.append(Path.cwd() / ".env")

    seen_paths: set[Path] = set()
    for env_path in env_paths:
        try:
            resolved = env_path.resolve()
        except OSError:
            continue
        if resolved in seen_paths or not resolved.is_file():
            continue
        seen_paths.add(resolved)
        try:
            content = resolved.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for raw_line in content.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            _, value = line.split("=", 1)
            cleaned = value.strip().strip('"').strip("'")
            if len(cleaned) >= _MIN_SECRET_LEN:
                secrets.add(cleaned)

    return sorted(secrets, key=len, reverse=True)


def _redact_url(match: re.Match[str]) -> str:
    raw = match.group(0)
    try:
        parts = urlsplit(raw)
    except ValueError:
        return "<url>"
    if not parts.query:
        return raw
    params = parse_qs(parts.query, keep_blank_values=True)
    if any(_SENSITIVE_PARAM_RE.search(k) for k in params) or parts.query:
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "redacted", ""))
    return raw


def redact_text(
    text: str,
    *,
    home: Path | None = None,
    extra_secrets: Sequence[str] = (),
) -> str:
    """Mask env/.env secrets, URL query strings, long tokens, and home paths."""
    if not text:
        return text
    out = text
    secrets = list(collect_secret_values(home))
    for secret in extra_secrets:
        if secret and len(secret) >= _MIN_SECRET_LEN:
            secrets.append(secret)
    for secret in sorted(set(secrets), key=len, reverse=True):
        out = out.replace(secret, "<redacted>")

    home_candidates: list[tuple[str, str]] = []
    if home is not None:
        home_candidates.append((str(home), "$STUDIO_HOME"))
        try:
            home_candidates.append((str(home.resolve()), "$STUDIO_HOME"))
        except OSError:
            pass
    env_home = os.environ.get("STUDIO_HOME")
    if env_home:
        home_candidates.append((env_home, "$STUDIO_HOME"))
        try:
            home_candidates.append((str(Path(env_home).resolve()), "$STUDIO_HOME"))
        except OSError:
            pass
    try:
        user_home = str(Path.home())
        if user_home and user_home != "/":
            home_candidates.append((user_home, "~"))
    except RuntimeError:
        pass
    for prefix, replacement in sorted(
        set(home_candidates), key=lambda pair: len(pair[0]), reverse=True
    ):
        if prefix:
            out = out.replace(prefix, replacement)

    out = _URL_RE.sub(_redact_url, out)
    out = _FAL_KV_RE.sub(r"\1<redacted>", out)
    out = _OPAQUE_TOKEN_RE.sub("<redacted>", out)
    return out


def redact_payload(
    obj: Any,
    *,
    home: Path | None = None,
    extra_secrets: Sequence[str] = (),
) -> Any:
    """Recursively redact strings and strip `remote_handle_json` in dicts/lists."""
    if isinstance(obj, str):
        return redact_text(obj, home=home, extra_secrets=extra_secrets)
    if isinstance(obj, list):
        return [redact_payload(item, home=home, extra_secrets=extra_secrets) for item in obj]
    if isinstance(obj, tuple):
        return [redact_payload(item, home=home, extra_secrets=extra_secrets) for item in obj]
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for key, value in obj.items():
            key_str = str(key)
            if key_str == "remote_handle_json":
                cleaned[key_str] = "<redacted>"
            elif _SECRET_ENV_RE.search(key_str) and isinstance(value, str) and value:
                cleaned[key_str] = "<redacted>"
            else:
                cleaned[key_str] = redact_payload(
                    value, home=home, extra_secrets=extra_secrets
                )
        return cleaned
    return obj


def safe_error_id(
    exc: BaseException,
    *,
    home: Path | None = None,
) -> tuple[str, str]:
    """Log redacted error context with a short error id and return `(error_id, redacted_msg)`."""
    err_id = uuid.uuid4().hex[:8]
    redacted_msg = redact_text(str(exc) or exc.__class__.__name__, home=home)
    logger.error("error_id=%s type=%s detail=%s", err_id, exc.__class__.__name__, redacted_msg)
    return err_id, redacted_msg
