"""Reusable preview -> confirm -> execute UI component (B5, §E5)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import streamlit as st

from studio.services.dto import ActionContext, ActionResult, CostPreview
from studio.ui.format import format_usd_exact
from studio.ui.rtl import sanitize_widget_key
from studio.ui.state import (
    ensure_idempotency_key,
    rotate_idempotency_key,
    show_service_error,
)


def render_confirm_step(
    *,
    scope: str,
    button_label: str,
    preview_fn: Callable[[], CostPreview],
    execute_fn: Callable[[ActionContext, CostPreview], ActionResult],
    actor: str = "operator",
    disabled: bool = False,
    disabled_reason: str | None = None,
    extra_ack_label: str | None = None,
    warning_text: str | None = None,
) -> ActionResult | None:
    """Render an inline two-step preview & confirm flow for a state-changing action."""
    open_key = sanitize_widget_key(scope, prefix="confirm_open")
    result_key = sanitize_widget_key(scope, prefix="confirm_result")

    if disabled and disabled_reason:
        st.caption(disabled_reason)

    if st.button(
        button_label,
        key=sanitize_widget_key(scope, prefix="btn_open"),
        disabled=disabled,
    ):
        st.session_state[open_key] = True
        rotate_idempotency_key(scope)
        st.session_state.pop(result_key, None)

    if not st.session_state.get(open_key):
        return None

    try:
        preview = preview_fn()
    except Exception as exc:
        show_service_error(exc)
        st.session_state[open_key] = False
        return None

    idem_key = ensure_idempotency_key(scope)
    with st.container(border=True):
        st.subheader("Confirm action")
        if warning_text:
            st.warning(warning_text)
        m_rem = (
            format_usd_exact(preview.month_remaining_musd)
            if preview.month_remaining_musd is not None
            else "uncapped"
        )
        e_rem = (
            format_usd_exact(preview.episode_remaining_musd)
            if preview.episode_remaining_musd is not None
            else "uncapped"
        )
        st.write(
            f"Estimated spend: **{format_usd_exact(preview.estimate_musd)}** "
            f"(monthly remaining: {m_rem}, episode remaining: {e_rem})"
        )
        if preview.buckets:
            bucket_line = ", ".join(
                f"{k}: {format_usd_exact(v)}" for k, v in sorted(preview.buckets.items())
            )
            st.caption(f"Breakdown: {bucket_line}")

        ack_ok = True
        if extra_ack_label:
            ack_ok = st.checkbox(
                extra_ack_label,
                key=sanitize_widget_key(scope, prefix="ack"),
            )

        typed_val: str | None = None
        if preview.requires_typed_confirm and preview.typed_phrase:
            st.info(
                f"Confirmation above threshold required. Type exactly: `{preview.typed_phrase}`"
            )
            typed_val = st.text_input(
                "Typed confirmation",
                key=sanitize_widget_key(scope, prefix="typed"),
            )

        col_go, col_cancel = st.columns(2)
        with col_go:
            confirm_clicked = st.button(
                "Confirm",
                key=sanitize_widget_key(scope, prefix="btn_go"),
                disabled=not ack_ok,
            )
        with col_cancel:
            if st.button("Cancel", key=sanitize_widget_key(scope, prefix="btn_cancel")):
                st.session_state[open_key] = False
                return None

        if confirm_clicked:
            ctx = ActionContext(
                actor=actor,
                idempotency_key=idem_key,
                confirm_token=preview.confirm_token,
                typed_confirmation=typed_val,
            )
            try:
                res = execute_fn(ctx, preview)
            except Exception as exc:
                show_service_error(exc)
                return None
            st.session_state[open_key] = False
            rotate_idempotency_key(scope)
            if res.replayed:
                st.info("Replayed previously recorded idempotent action.")
            else:
                st.success(f"Action completed ({res.action}).")
            return res

    return None


def render_free_confirm_step(
    *,
    scope: str,
    button_label: str,
    summary: str,
    execute_fn: Callable[[ActionContext], Any],
    typed_phrase: str | None = None,
    actor: str = "operator",
    disabled: bool = False,
) -> Any | None:
    """Render a two-step confirm flow for a free or typed-confirm operation."""
    open_key = sanitize_widget_key(scope, prefix="free_open")
    if st.button(
        button_label,
        key=sanitize_widget_key(scope, prefix="free_btn"),
        disabled=disabled,
    ):
        st.session_state[open_key] = True
        rotate_idempotency_key(scope)

    if not st.session_state.get(open_key):
        return None

    idem_key = ensure_idempotency_key(scope)
    with st.container(border=True):
        st.write(summary)
        typed_val: str | None = None
        if typed_phrase:
            st.info(f"Type exactly to confirm: `{typed_phrase}`")
            typed_val = st.text_input(
                "Confirmation phrase",
                key=sanitize_widget_key(scope, prefix="free_typed"),
            )
        col_go, col_cancel = st.columns(2)
        with col_go:
            go = st.button("Confirm", key=sanitize_widget_key(scope, prefix="free_go"))
        with col_cancel:
            if st.button("Cancel", key=sanitize_widget_key(scope, prefix="free_cancel")):
                st.session_state[open_key] = False
                return None
        if go:
            ctx = ActionContext(
                actor=actor,
                idempotency_key=idem_key,
                confirm_token=None,
                typed_confirmation=typed_val,
            )
            try:
                res = execute_fn(ctx)
            except Exception as exc:
                show_service_error(exc)
                return None
            st.session_state[open_key] = False
            rotate_idempotency_key(scope)
            st.success("Completed.")
            return res
    return None
