"""Per-rerun `Services` construction and lightweight session-state helpers (E1, E11)."""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import streamlit as st

from studio.services.db import Services
from studio.ui.redact import format_service_error

_IDEM_STATE_KEY = "_studio_idempotency_keys"
_NAV_GATE_KEY = "selected_gate_id"
_NAV_RUN_KEY = "selected_run_id"
_NAV_EPISODE_KEY = "selected_episode_id"


def resolve_home() -> Path:
    """Resolve the active workspace root without caching DB handles."""
    raw = os.environ.get("STUDIO_HOME")
    if raw:
        return Path(raw).resolve()
    return Path.cwd().resolve()


def open_services() -> Services:
    """Create a fresh per-request `Services` facade (never cached in session_state)."""
    return Services(resolve_home())


def ensure_idempotency_key(scope: str) -> str:
    """Return the active idempotency key for ``scope``, creating one if absent."""
    bucket = st.session_state.setdefault(_IDEM_STATE_KEY, {})
    if scope not in bucket or not bucket[scope]:
        bucket[scope] = f"ui-{uuid.uuid4().hex}"
    return str(bucket[scope])


def rotate_idempotency_key(scope: str) -> str:
    """Generate a fresh idempotency key when opening or completing a confirm step."""
    bucket = st.session_state.setdefault(_IDEM_STATE_KEY, {})
    bucket[scope] = f"ui-{uuid.uuid4().hex}"
    return str(bucket[scope])


def selected_gate_id() -> str | None:
    """Read deep-linked gate id from `st.query_params` with `session_state` fallback."""
    qp_val: object = None
    try:
        qp_val = st.query_params.get("gate_id")
    except Exception:
        qp_val = None
    if isinstance(qp_val, list):
        qp_val = qp_val[0] if qp_val else None
    if isinstance(qp_val, str) and qp_val.strip():
        clean = qp_val.strip()
        st.session_state[_NAV_GATE_KEY] = clean
        return clean
    raw = st.session_state.get(_NAV_GATE_KEY)
    return str(raw) if raw else None


def set_selected_gate_id(gate_id: str | None) -> None:
    """Persist selected gate id in `st.query_params` and `session_state`."""
    from contextlib import suppress

    if gate_id:
        st.session_state[_NAV_GATE_KEY] = gate_id
        with suppress(Exception):
            st.query_params["gate_id"] = gate_id
    else:
        st.session_state.pop(_NAV_GATE_KEY, None)
        with suppress(Exception):
            if "gate_id" in st.query_params:
                del st.query_params["gate_id"]


def selected_episode_id() -> str | None:
    """Return the currently selected episode id from `session_state`."""
    val = st.session_state.get(_NAV_EPISODE_KEY)
    return str(val) if val else None


def set_selected_episode_id(episode_id: str | None) -> None:
    """Store selected episode id in `session_state`."""
    if episode_id:
        st.session_state[_NAV_EPISODE_KEY] = episode_id
    else:
        st.session_state.pop(_NAV_EPISODE_KEY, None)


def selected_run_id() -> str | None:
    """Return the currently selected run id from `session_state`."""
    val = st.session_state.get(_NAV_RUN_KEY)
    return str(val) if val else None


def set_selected_run_id(run_id: str | None) -> None:
    """Store selected run id in `session_state`."""
    if run_id:
        st.session_state[_NAV_RUN_KEY] = run_id
    else:
        st.session_state.pop(_NAV_RUN_KEY, None)


def show_service_error(exc: Exception, *, home: Path | None = None) -> None:
    """Display a redacted error message and remediation without raw tracebacks."""
    err_id, msg, rem = format_service_error(exc, home=home or resolve_home())
    st.error(f"[{err_id}] {msg}")
    if rem:
        st.caption(f"Remediation: {rem}")
