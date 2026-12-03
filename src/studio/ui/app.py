"""Streamlit Executive Producer UI entrypoint (`studio ui`, §E, §I)."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

import studio.ui.pages  # noqa: F401
from studio.ui.rtl import inject_rtl_css_once
from studio.ui.state import selected_gate_id
from studio.ui.theme import inject_theme_once

PAGES_DIR = Path(__file__).resolve().parent / "pages"


def main() -> None:
    """Configure page chrome and run the 6-page `st.navigation` router."""
    st.set_page_config(page_title="AI Studio — Executive Producer", layout="wide")
    inject_theme_once()
    inject_rtl_css_once()

    # Keep `gate_id` query param synced into session_state before switching pages.
    selected_gate_id()

    pages = [
        st.Page(str(PAGES_DIR / "inbox.py"), title="Inbox", default=True),
        st.Page(str(PAGES_DIR / "episodes.py"), title="Episodes"),
        st.Page(str(PAGES_DIR / "review.py"), title="Review"),
        st.Page(str(PAGES_DIR / "budget.py"), title="Budget"),
        st.Page(str(PAGES_DIR / "bible.py"), title="Series Bible"),
        st.Page(str(PAGES_DIR / "system.py"), title="System"),
    ]
    nav = st.navigation(pages)
    nav.run()


if __name__ == "__main__":
    main()
