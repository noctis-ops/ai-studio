"""Constant UI theme stylesheet and escaped status badges (B9, T-SEC-02)."""

from __future__ import annotations

import html
from collections.abc import Sequence

import streamlit as st

THEME_CSS = """
<style>
.studio-badge {
    display: inline-block;
    padding: 0.15rem 0.55rem;
    border-radius: 999px;
    font-size: 0.78rem;
    font-weight: 600;
    border: 1px solid rgba(128, 128, 128, 0.35);
    margin-right: 0.35rem;
}
.studio-badge-ok { background: rgba(34, 197, 94, 0.14); border-color: rgba(34, 197, 94, 0.5); }
.studio-badge-warn { background: rgba(234, 179, 8, 0.16); border-color: rgba(234, 179, 8, 0.55); }
.studio-badge-error { background: rgba(239, 68, 68, 0.15); border-color: rgba(239, 68, 68, 0.55); }
.studio-badge-info { background: rgba(59, 130, 246, 0.14); border-color: rgba(59, 130, 246, 0.5); }
.studio-badge-neutral { background: rgba(148, 163, 184, 0.14); }
.studio-drift {
    padding: 0.5rem 0.75rem;
    border-left: 4px solid rgba(234, 179, 8, 0.85);
    background: rgba(234, 179, 8, 0.12);
    border-radius: 0.25rem;
    margin-bottom: 0.5rem;
}
</style>
""".strip()

_VALID_TONES = frozenset({"neutral", "ok", "warn", "error", "info"})
_SESSION_THEME_KEY = "_studio_theme_css_injected"


def status_badge_html(label: str, *, tone: str = "neutral") -> str:
    """Build an escaped text-labeled badge (status is never color-only)."""
    clean_tone = tone if tone in _VALID_TONES else "neutral"
    escaped = html.escape(label, quote=True)
    return f'<span class="studio-badge studio-badge-{clean_tone}">{escaped}</span>'


def drift_banner_html(fields: Sequence[str]) -> str:
    """Build an escaped warning banner listing drifted panel fields."""
    joined = ", ".join(str(f) for f in fields)
    escaped = html.escape(joined, quote=True)
    return (
        '<div class="studio-drift">'
        f"<strong>Panel drift detected:</strong> {escaped}"
        "</div>"
    )


def inject_theme_once() -> None:
    """Inject the constant UI stylesheet once per Streamlit script run."""
    if not st.session_state.get(_SESSION_THEME_KEY):
        st.markdown(THEME_CSS, unsafe_allow_html=True)
        st.session_state[_SESSION_THEME_KEY] = True


def render_status_badge(label: str, *, tone: str = "neutral") -> None:
    """Render an escaped status badge."""
    st.markdown(status_badge_html(label, tone=tone), unsafe_allow_html=True)


def render_drift_banner(fields: Sequence[str]) -> None:
    """Render a panel drift warning banner when fields changed since presentation."""
    if fields:
        st.markdown(drift_banner_html(fields), unsafe_allow_html=True)
