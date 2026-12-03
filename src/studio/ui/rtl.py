"""RTL CSS injection and escaped preview helpers (B9, B12, §E10, T-NAR-04, T-SEC-02)."""

from __future__ import annotations

import html
import re

import streamlit as st

from studio.language import language_meta

# Constant CSS injected once per rerun. Targets `.st-key-rtl_*` containers
# when the installed Streamlit exposes key classes, with plaintext bidi isolation.
RTL_CSS = """
<style>
[class*="st-key-rtl_"] textarea,
[class*="st-key-rtl_"] input {
    direction: rtl;
    unicode-bidi: plaintext;
    text-align: start;
}
.studio-rtl-preview {
    direction: rtl;
    unicode-bidi: plaintext;
    text-align: start;
    padding: 0.45rem 0.65rem;
    border-radius: 0.35rem;
    border: 1px solid rgba(128, 128, 128, 0.25);
    background: rgba(128, 128, 128, 0.05);
}
.studio-ltr-preview {
    direction: ltr;
    unicode-bidi: plaintext;
    text-align: start;
    padding: 0.45rem 0.65rem;
    border-radius: 0.35rem;
    border: 1px solid rgba(128, 128, 128, 0.25);
    background: rgba(128, 128, 128, 0.05);
}
</style>
""".strip()

_VALID_DIRECTIONS = frozenset({"auto", "rtl", "ltr"})
_KEY_SANITIZE = re.compile(r"[^A-Za-z0-9_]+")
_SESSION_CSS_KEY = "_studio_rtl_css_injected"


def sanitize_widget_key(raw: str, *, prefix: str = "k") -> str:
    """Build a Streamlit widget key containing only ``[A-Za-z0-9_]``."""
    safe_prefix = _KEY_SANITIZE.sub("_", prefix).strip("_") or "k"
    safe_body = _KEY_SANITIZE.sub("_", str(raw)).strip("_") or "item"
    return f"{safe_prefix}_{safe_body}"


def direction_for_language(language_code: str) -> str:
    """Return ``'rtl'`` or ``'ltr'`` from language metadata (never hardcoded literals)."""
    meta = language_meta(language_code)
    return "rtl" if meta.rtl else "ltr"


def language_display_name(language_code: str) -> str:
    """Return human-readable display name from language metadata."""
    return language_meta(language_code).display_name


def rtl_preview_html(text: str, *, direction: str = "auto") -> str:
    """Escape ``text`` and wrap it in a bidi-safe ``<div dir=...>`` block (T-NAR-04)."""
    clean_dir = direction if direction in _VALID_DIRECTIONS else "auto"
    css_cls = "studio-rtl-preview" if clean_dir == "rtl" else "studio-ltr-preview"
    escaped = html.escape(text, quote=True)
    return f'<div class="{css_cls}" dir="{clean_dir}">{escaped}</div>'


def inject_rtl_css_once() -> None:
    """Inject the constant RTL stylesheet once per Streamlit script run."""
    if not st.session_state.get(_SESSION_CSS_KEY):
        st.markdown(RTL_CSS, unsafe_allow_html=True)
        st.session_state[_SESSION_CSS_KEY] = True


def render_text_preview(text: str, *, direction: str = "auto") -> None:
    """Render an escaped bidi-isolated text preview block."""
    st.markdown(rtl_preview_html(text, direction=direction), unsafe_allow_html=True)
