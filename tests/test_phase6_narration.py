"""Stage B narration editor service tests: T-NAR-01, T-NAR-02, T-NAR-03, T-NAR-05."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from conftest import PAID_MOCK_PRICES, make_home

from studio.audio.voice import worst_case_tts_musd
from studio.core.clock import FakeClock
from studio.db import Database, migrate
from studio.domain.enums import Language
from studio.language.arabic import normalize_for_tts
from studio.services import Services, narration
from studio.services.actions import ActionContext
from studio.services.errors import ConfirmationRequired, Conflict, PolicyRefused


class _Ids:
    def __init__(self) -> None:
        self._n = 0

    def new(self) -> str:
        self._n += 1
        return f"nar-{self._n:06d}"


def _setup(tmp_path: Path, name: str, *, s5_succeeded: bool = False) -> tuple[Services, str, str]:
    home = make_home(tmp_path, registry_overrides=PAID_MOCK_PRICES, filename=name)
    os.environ["STUDIO_HOME"] = str(home)
    db = Database(home / "data" / "studio.db")
    migrate(db)
    svc = Services(home, clock=FakeClock(), ids=_Ids())
    with svc.write.connect() as conn:
        ts = "2026-01-01T00:00:00.000Z"
        conn.execute(
            "INSERT INTO series(id, name, slug, created_at) VALUES ('ser-1', 'S', 's', ?)",
            (ts,),
        )
        conn.execute(
            "INSERT INTO episodes(id, series_id, title, concept, status, languages_json, "
            "aspects_json, created_at) VALUES ('ep-1', 'ser-1', 'Ep', 'c', 'awaiting_approval', "
            "'[\"ar\"]', '[\"9:16\"]', ?)",
            (ts,),
        )
        conn.execute(
            "INSERT INTO tracks(id, episode_id, aspect, created_at) "
            "VALUES ('trk-1', 'ep-1', '9:16', ?)",
            (ts,),
        )
        conn.execute(
            "INSERT INTO deliverables(id, track_id, language, channel_id, created_at) "
            "VALUES ('del-1', 'trk-1', 'ar', 'short_ar_tall', ?)",
            (ts,),
        )
        conn.execute(
            "INSERT INTO shots(id, track_id, shot_no, prompt, created_at, clip_duration_ms, "
            "speed_factor, hold_frames, timing_status) "
            "VALUES ('sht-1', 'trk-1', 1, 'lighthouse', ?, 5000, 1.0, 0, 'locked')",
            (ts,),
        )
        conn.execute(
            "INSERT INTO narration_lines(id, deliverable_id, shot_id, line_no, text, created_at, "
            "text_final, status, tts_nonce, conformed_samples) "
            "VALUES ('lin-1', 'del-1', 'sht-1', 1, 'نُورُ الفانوسِ', ?, NULL, ?, 'n-1', NULL)",
            (ts, "voiced" if s5_succeeded else "pending"),
        )
        conn.execute(
            "INSERT INTO pipeline_runs(id, episode_id, profile, status, auto_approve, "
            "config_snapshot_json, created_at, updated_at) "
            "VALUES ('run-1', 'ep-1', 'sandbox', 'awaiting_approval', 0, '{}', ?, ?)",
            (ts, ts),
        )
        if s5_succeeded:
            conn.execute(
                "INSERT INTO stage_runs(id, run_id, stage, subject_scope, subject_id, "
                "lineage_json, status, input_hash, output_json, created_at, updated_at) "
                "VALUES ('sr-s5', 'run-1', 's5_tts', 'line', 'lin-1', '[]', 'succeeded', "
                "'ih5', '{}', ?, ?)",
                (ts, ts),
            )
        conn.commit()
    return svc, "ep-1", "lin-1"


def test_nar_01_optimistic_conflict_detected(tmp_path):
    """T-NAR-01: saving with a stale expected_version_hash raises Conflict without overwriting."""
    svc, ep_id, line_id = _setup(tmp_path, "nar01")
    lines = narration.get_narration(svc, episode_id=ep_id)
    assert len(lines) == 1
    stale_hash = lines[0].version_hash

    # First edit succeeds
    narration.save_edits(
        svc,
        ActionContext(actor="op", idempotency_key="nar01-1"),
        episode_id=ep_id,
        edits={line_id: "ضوءٌ جديدٌ"},
        expected_versions={line_id: stale_hash},
    )
    # Second edit using the stale hash is refused
    with pytest.raises(Conflict):
        narration.save_edits(
            svc,
            ActionContext(actor="op", idempotency_key="nar01-2"),
            episode_id=ep_id,
            edits={line_id: "تعديلٌ متأخرٌ"},
            expected_versions={line_id: stale_hash},
        )
    latest = narration.get_narration(svc, episode_id=ep_id)[0]
    assert latest.text_final == "ضوءٌ جديدٌ"


def test_nar_02_impact_preview_equals_s5a_cost_function(tmp_path):
    """T-NAR-02: preview_edits delta and repay match S5a worst_case_tts_musd."""
    svc, ep_id, line_id = _setup(tmp_path, "nar02", s5_succeeded=True)
    new_text = "حارسُ الفانوسِ يضيءُ البحرَ في الليلِ الطويلِ"
    impact = narration.preview_edits(svc, episode_id=ep_id, edits={line_id: new_text})

    resolved = svc.config.registry.resolve_profile("sandbox")
    entry = svc.config.registry.models[resolved.model_keys["tts"]]
    old_send = normalize_for_tts(Language.AR, "نُورُ الفانوسِ", svc.settings)
    new_send = normalize_for_tts(Language.AR, new_text, svc.settings)

    assert impact.billable_chars_delta == len(new_send) - len(old_send)
    assert impact.requires_repay_confirm is True
    assert impact.tts_repay_musd == worst_case_tts_musd(entry, [new_send])
    assert impact.estimate_delta_musd == (
        worst_case_tts_musd(entry, [new_send]) - worst_case_tts_musd(entry, [old_send])
    )


def test_nar_03_bidi_controls_rejected(tmp_path):
    """T-NAR-03: bidi override/isolate controls and empty text are refused."""
    svc, ep_id, line_id = _setup(tmp_path, "nar03")
    with pytest.raises(PolicyRefused, match="bidi"):
        narration.preview_edits(
            svc, episode_id=ep_id, edits={line_id: "bad \u202e override"}
        )
    with pytest.raises(PolicyRefused, match="bidi"):
        narration.save_edits(
            svc,
            ActionContext(actor="op", idempotency_key="nar03-bidi"),
            episode_id=ep_id,
            edits={line_id: "bad \u2066 isolate"},
            expected_versions={},
        )


def test_nar_05_edit_after_s5_requires_repay_confirmation(tmp_path):
    """T-NAR-05: editing a line whose S5 TTS already succeeded refuses without confirm token."""
    svc, ep_id, line_id = _setup(tmp_path, "nar05", s5_succeeded=True)
    new_text = "نصٌّ معدّلٌ بعدَ التركيب"
    with pytest.raises(ConfirmationRequired, match="re-pay"):
        narration.save_edits(
            svc,
            ActionContext(actor="op", idempotency_key="nar05-no-conf"),
            episode_id=ep_id,
            edits={line_id: new_text},
            expected_versions={},
        )

    prev = narration.preview_edits(svc, episode_id=ep_id, edits={line_id: new_text})
    res = narration.save_edits(
        svc,
        ActionContext(
            actor="op",
            idempotency_key="nar05-conf",
            confirm_token=prev.cost_preview.confirm_token,
            typed_confirmation=prev.cost_preview.typed_phrase,
        ),
        episode_id=ep_id,
        edits={line_id: new_text},
        expected_versions={},
        preview=prev,
    )
    assert res.status == "succeeded"
    assert res.data["requires_repay_confirm"] is True
    assert prev.tts_repay_musd > 0


def test_nar_04_rtl_css_constant_and_escaped_previews():
    """T-NAR-04: RTL CSS block is constant and operator/LLM previews are HTML-escaped."""
    from studio.ui.rtl import (
        RTL_CSS,
        direction_for_language,
        language_display_name,
        rtl_preview_html,
        sanitize_widget_key,
    )

    assert "direction: rtl" in RTL_CSS
    assert "unicode-bidi: plaintext" in RTL_CSS
    assert "text-align: start" in RTL_CSS
    assert direction_for_language("ar") == "rtl"
    assert direction_for_language("en") == "ltr"
    assert language_display_name("ar")

    xss = '<script>alert("xss")</script> & مرحبا'
    rendered = rtl_preview_html(xss, direction="rtl")
    assert "<script>" not in rendered
    assert "&lt;script&gt;" in rendered
    assert 'dir="rtl"' in rendered

    # Unknown direction falls back to "auto", preventing attribute injection.
    injected = rtl_preview_html("text", direction='rtl" onclick="alert(1)')
    assert 'dir="auto"' in injected
    assert "onclick" not in injected

    assert sanitize_widget_key("line:01J9Z-abc/x!", prefix="rtl") == "rtl_line_01J9Z_abc_x"

