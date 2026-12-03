"""RTL-aware Narration editor component (§K, T-NAR-01..05)."""

from __future__ import annotations

import streamlit as st

from studio.services import narration as svc_narration
from studio.services.db import Services
from studio.services.dto import ActionContext, NarrationLineView
from studio.ui.format import format_delta_usd, format_pct, format_usd_exact
from studio.ui.rtl import (
    direction_for_language,
    language_display_name,
    render_text_preview,
    sanitize_widget_key,
)
from studio.ui.state import (
    ensure_idempotency_key,
    rotate_idempotency_key,
    show_service_error,
)


def _group_lines(lines: list[NarrationLineView]) -> dict[str, list[NarrationLineView]]:
    grouped: dict[str, list[NarrationLineView]] = {}
    for line in lines:
        grouped.setdefault(line.language, []).append(line)
    return grouped


def render_narration_editor(svc: Services, *, episode_id: str) -> None:
    """Render the per-language, RTL-safe narration editor with impact preview and save."""
    lines = svc_narration.get_narration(svc, episode_id=episode_id)
    if not lines:
        st.info("No narration lines exist for this episode yet.")
        return

    any_s5 = any(line.s5_succeeded for line in lines)
    if any_s5:
        st.warning(
            "Audio (S5) has already succeeded for one or more lines. "
            "Saving edits to those lines will require TTS re-pay confirmation."
        )

    grouped = _group_lines(lines)
    drafts: dict[str, str] = {}
    versions: dict[str, str] = {}

    for lang in sorted(grouped):
        lang_lines = grouped[lang]
        lang_dir = direction_for_language(lang)
        st.subheader(f"{language_display_name(lang)} ({lang}) — {lang_dir.upper()}")

        with st.form(key=sanitize_widget_key(f"{episode_id}_{lang}", prefix="nar_form")):
            for line in lang_lines:
                versions[line.id] = line.version_hash
                st.caption(
                    f"Line {line.seq_no} · scene `{line.scene_id}`"
                    + (f" · shot `{line.shot_id}`" if line.shot_id else "")
                    + f" · billable={line.billable_chars} chars"
                    + f" · diacritics={format_pct(line.diacritics_ratio)}"
                    + (
                        f" · spent={format_usd_exact(line.tts_cost_musd)}"
                        if line.s5_succeeded
                        else " · no spend yet"
                    )
                )
                for warn in line.warnings:
                    st.warning(f"Line {line.seq_no}: {warn}")

                col_orig, col_edit = st.columns(2)
                with col_orig:
                    st.caption("Original")
                    render_text_preview(line.text_original, direction="auto")
                with col_edit:
                    dir_choice = st.radio(
                        "Preview direction",
                        options=("auto", "rtl", "ltr"),
                        index=("auto", "rtl", "ltr").index(
                            "rtl" if lang_dir == "rtl" else "auto"
                        ),
                        horizontal=True,
                        key=sanitize_widget_key(f"dir_{line.id}", prefix="nar"),
                    )
                    area_prefix = "rtl_nar" if dir_choice == "rtl" else "ltr_nar"
                    edited = st.text_area(
                        f"Final text (line {line.seq_no})",
                        value=line.text_final,
                        key=sanitize_widget_key(line.id, prefix=area_prefix),
                        height=90,
                    )
                    drafts[line.id] = edited
                    render_text_preview(edited, direction=str(dir_choice))

            col_prev, col_save = st.columns(2)
            with col_prev:
                preview_clicked = st.form_submit_button("Preview impact")
            with col_save:
                save_clicked = st.form_submit_button("Save edits")

            if preview_clicked or save_clicked:
                scope = f"nar_save_{episode_id}_{lang}"
                lang_edits = {
                    ln.id: drafts[ln.id]
                    for ln in lang_lines
                    if drafts.get(ln.id, ln.text_final) != ln.text_final
                }
                lang_versions = {ln.id: versions[ln.id] for ln in lang_lines if ln.id in lang_edits}
                if not lang_edits:
                    st.info("No unsaved text changes.")
                    continue
                try:
                    impact = svc_narration.preview_edits(
                        svc,
                        episode_id=episode_id,
                        edits=lang_edits,
                    )
                except Exception as exc:
                    show_service_error(exc, home=svc.home)
                    continue

                st.session_state[sanitize_widget_key(scope, prefix="impact_open")] = True
                if impact.requires_repay_confirm:
                    st.warning(
                        f"Changed {len(impact.changed_line_ids)} line(s); "
                        f"TTS re-pay required: {format_usd_exact(impact.tts_repay_musd)}; "
                        f"stale stages: {', '.join(impact.stale_stages) or 'none'}"
                    )
                else:
                    st.info(
                        f"Changed {len(impact.changed_line_ids)} line(s); "
                        "no spend yet "
                        f"(estimate delta: {format_delta_usd(impact.estimate_delta_musd)})."
                    )

                if save_clicked and not impact.requires_repay_confirm:
                    idem = ensure_idempotency_key(scope)
                    ctx = ActionContext(
                        actor="operator",
                        idempotency_key=idem,
                        confirm_token=impact.cost_preview.confirm_token,
                    )
                    try:
                        svc_narration.save_edits(
                            svc,
                            ctx,
                            episode_id=episode_id,
                            edits=lang_edits,
                            expected_versions=lang_versions,
                            preview=impact,
                        )
                        rotate_idempotency_key(scope)
                        st.session_state.pop(
                            sanitize_widget_key(scope, prefix="impact_open"), None
                        )
                        st.success("Narration edits saved.")
                    except Exception as exc:
                        show_service_error(exc, home=svc.home)

        scope = f"nar_save_{episode_id}_{lang}"
        if st.session_state.get(sanitize_widget_key(scope, prefix="impact_open")):
            lang_edits = {
                ln.id: str(
                    st.session_state.get(
                        sanitize_widget_key(ln.id, prefix="rtl_nar"),
                        st.session_state.get(
                            sanitize_widget_key(ln.id, prefix="ltr_nar"),
                            ln.text_final,
                        ),
                    )
                )
                for ln in lang_lines
            }
            lang_edits = {
                ln.id: val
                for ln in lang_lines
                if (val := lang_edits[ln.id]) != ln.text_final
            }
            if lang_edits:
                try:
                    impact = svc_narration.preview_edits(
                        svc,
                        episode_id=episode_id,
                        edits=lang_edits,
                    )
                except Exception as exc:
                    show_service_error(exc, home=svc.home)
                    continue
                if impact.requires_repay_confirm:
                    with st.container(border=True):
                        st.write(
                            f"Confirm TTS re-pay of **{format_usd_exact(impact.tts_repay_musd)}** "
                            f"for {len(impact.changed_line_ids)} edited line(s)."
                        )
                        typed_val: str | None = None
                        if (
                            impact.cost_preview.requires_typed_confirm
                            and impact.cost_preview.typed_phrase
                        ):
                            st.info(f"Type exactly: `{impact.cost_preview.typed_phrase}`")
                            typed_val = st.text_input(
                                "Typed confirmation",
                                key=sanitize_widget_key(scope, prefix="repay_typed"),
                            )
                        if st.button(
                            "Confirm narration re-pay & save",
                            key=sanitize_widget_key(scope, prefix="repay_go"),
                        ):
                            idem = ensure_idempotency_key(scope)
                            ctx = ActionContext(
                                actor="operator",
                                idempotency_key=idem,
                                confirm_token=impact.cost_preview.confirm_token,
                                typed_confirmation=typed_val,
                            )
                            lang_versions = {
                                ln.id: ln.version_hash
                                for ln in lang_lines
                                if ln.id in lang_edits
                            }
                            try:
                                svc_narration.save_edits(
                                    svc,
                                    ctx,
                                    episode_id=episode_id,
                                    edits=lang_edits,
                                    expected_versions=lang_versions,
                                    preview=impact,
                                )
                                rotate_idempotency_key(scope)
                                st.session_state.pop(
                                    sanitize_widget_key(scope, prefix="impact_open"),
                                    None,
                                )
                                st.success("Narration edits saved with re-pay confirmation.")
                            except Exception as exc:
                                show_service_error(exc, home=svc.home)
