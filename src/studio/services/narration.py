"""Narration editor services: RTL metadata, billable chars, impact preview, save (§H, §K)."""

from __future__ import annotations

import hashlib
from typing import Any

from studio.audio.voice import worst_case_tts_musd
from studio.config.registry import Per1kChars
from studio.domain.enums import Language
from studio.language import TASHKEEL_SET, normalize_for_tts
from studio.services.actions import execute_action
from studio.services.db import Services
from studio.services.dto import (
    ActionContext,
    ActionResult,
    CostPreview,
    NarrationLineView,
    NarrationPreview,
    make_confirm_token,
)
from studio.services.errors import ConfirmationRequired, Conflict, NotFound, PolicyRefused

# Bidi embedding / override / isolate controls refused on save (T-NAR-03).
_FORBIDDEN_BIDI_CODEPOINTS = frozenset(
    {
        *range(0x202A, 0x202F),
        *range(0x2066, 0x206A),
    }
)
_ZERO_WIDTH_CODEPOINTS = frozenset({0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0xFEFF})
_TATWEEL = "\u0640"


def line_version_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def validate_narration_text(text: str) -> list[str]:
    """Validate narration text (never normalizes silently).

    Raises `PolicyRefused` if bidi embedding/override/isolate controls exist (T-NAR-03).
    Returns warnings for zero-width characters or tatweel.
    """
    for idx, ch in enumerate(text):
        cp = ord(ch)
        if cp in _FORBIDDEN_BIDI_CODEPOINTS:
            raise PolicyRefused(
                f"forbidden bidi control character U+{cp:04X} at offset {idx}",
                remediation="Remove bidi embedding/override/isolate characters from the line.",
            )
    if not text.strip():
        raise PolicyRefused(
            "narration line text cannot be empty",
            remediation="Provide non-empty text for the narration line.",
        )
    warnings: list[str] = []
    if any(ord(ch) in _ZERO_WIDTH_CODEPOINTS for ch in text):
        warnings.append("contains zero-width control characters")
    if _TATWEEL in text:
        warnings.append("contains tatweel (U+0640)")
    return warnings


def _diacritics_ratio(text: str) -> float:
    if not text:
        return 0.0
    tashkeel = sum(1 for ch in text if ch in TASHKEEL_SET and ch != _TATWEEL)
    letters = sum(1 for ch in text if ch not in TASHKEEL_SET and not ch.isspace())
    if letters <= 0:
        return 0.0
    return round(tashkeel / letters, 4)


def _tts_entry_for_run(svc: Services, profile: str) -> Any | None:
    resolved = svc.config.registry.resolve_profile(profile)
    for role in ("tts.main", "tts"):
        key = resolved.model_keys.get(role)
        if key and key in svc.config.registry.models:
            return svc.config.registry.models[key]
    for entry in svc.config.registry.models.values():
        if entry.capability == "tts":
            return entry
    return None


def _line_tts_cost_musd(svc: Services, *, text_to_send: str, entry: Any | None) -> int:
    _ = svc
    if entry is None:
        return 0
    if isinstance(getattr(entry, "pricing", None), Per1kChars):
        return worst_case_tts_musd(entry, [text_to_send])
    return 0


def get_narration(svc: Services, *, episode_id: str) -> list[NarrationLineView]:
    """Return all narration lines for an episode grouped by deliverable and shot order."""
    with svc.read.connect() as conn:
        ep = conn.execute("SELECT id FROM episodes WHERE id = ?", (episode_id,)).fetchone()
        if ep is None:
            raise NotFound(f"unknown episode {episode_id}")
        runs = conn.execute(
            "SELECT id, profile FROM pipeline_runs "
            "WHERE episode_id = ? ORDER BY created_at DESC LIMIT 1",
            (episode_id,),
        ).fetchone()
        run_id = str(runs["id"]) if runs else ""
        profile = str(runs["profile"]) if runs else "draft"

        s5_succeeded_subjects: set[str] = set()
        if run_id:
            for s5 in conn.execute(
                "SELECT subject_id FROM stage_runs "
                "WHERE run_id = ? AND stage = 's5_tts' AND status = 'succeeded'",
                (run_id,),
            ).fetchall():
                s5_succeeded_subjects.add(str(s5["subject_id"]))

        rows = conn.execute(
            """
            SELECT nl.id, nl.deliverable_id, nl.shot_id, nl.line_no, nl.text,
                   nl.text_final, nl.status, d.language, s.shot_no
            FROM narration_lines nl
            JOIN deliverables d ON d.id = nl.deliverable_id
            JOIN tracks t ON t.id = d.track_id
            JOIN shots s ON s.id = nl.shot_id
            WHERE t.episode_id = ?
            ORDER BY d.language, s.shot_no, nl.line_no
            """,
            (episode_id,),
        ).fetchall()

    entry = _tts_entry_for_run(svc, profile)
    out: list[NarrationLineView] = []
    for r in rows:
        approved = str(r["text_final"]) if r["text_final"] is not None else str(r["text"])
        lang = Language(str(r["language"]))
        normalized = normalize_for_tts(lang, approved, svc.settings)
        warns: list[str] = []
        if any(ord(ch) in _ZERO_WIDTH_CODEPOINTS for ch in approved):
            warns.append("contains zero-width control characters")
        if _TATWEEL in approved:
            warns.append("contains tatweel (U+0640)")
        s5_done = str(r["id"]) in s5_succeeded_subjects or str(r["status"]) in (
            "synthesized",
            "conformed",
        )
        out.append(
            NarrationLineView(
                id=str(r["id"]),
                deliverable_id=str(r["deliverable_id"]),
                language=str(r["language"]),
                scene_id=str(r["shot_id"]),
                shot_id=str(r["shot_id"]),
                seq_no=int(r["shot_no"]),
                text_original=str(r["text"]),
                text_final=approved,
                version_hash=line_version_hash(approved),
                diacritics_ratio=_diacritics_ratio(approved),
                billable_chars=len(normalized),
                tts_cost_musd=_line_tts_cost_musd(svc, text_to_send=normalized, entry=entry),
                s5_succeeded=s5_done,
                warnings=tuple(warns),
            )
        )
    return out


def preview_edits(
    svc: Services,
    *,
    episode_id: str,
    edits: dict[str, str],
) -> NarrationPreview:
    """Compute changed lines, S5a billable-char & cost delta, and stale stages (T-NAR-02/05)."""
    lines = {line.id: line for line in get_narration(svc, episode_id=episode_id)}
    with svc.read.connect() as conn:
        runs = conn.execute(
            "SELECT profile FROM pipeline_runs "
            "WHERE episode_id = ? ORDER BY created_at DESC LIMIT 1",
            (episode_id,),
        ).fetchone()
    profile = str(runs["profile"]) if runs else "draft"
    entry = _tts_entry_for_run(svc, profile)

    changed_ids: list[str] = []
    chars_delta = 0
    repay_musd = 0
    est_delta_musd = 0
    requires_repay = False

    for line_id, new_text in edits.items():
        if line_id not in lines:
            raise NotFound(f"unknown narration line {line_id}")
        validate_narration_text(new_text)
        cur = lines[line_id]
        if new_text == cur.text_final:
            continue
        changed_ids.append(line_id)
        lang = Language(cur.language)
        new_send = normalize_for_tts(lang, new_text, svc.settings)
        new_cost = _line_tts_cost_musd(svc, text_to_send=new_send, entry=entry)
        chars_delta += len(new_send) - cur.billable_chars
        est_delta_musd += new_cost - cur.tts_cost_musd
        if cur.s5_succeeded:
            requires_repay = True
            repay_musd += new_cost

    stale_stages: tuple[str, ...] = (
        ("s5_tts", "s6_reconcile", "s7_audio_mix", "s9_animatic", "s11_assemble", "s12_render_qc")
        if requires_repay
        else ()
    )
    snap = "|".join(f"{lid}:{lines[lid].version_hash}" for lid in sorted(changed_ids))
    threshold = round(float(svc.settings.ui.typed_confirm_above_usd) * 1_000_000)
    needs_typed = requires_repay and repay_musd > threshold
    phrase = f"repay narration {episode_id}" if needs_typed else None
    token = make_confirm_token(
        action="narration_save",
        subject_kind="episode",
        subject_id=episode_id,
        estimate_musd=repay_musd if requires_repay else 0,
        snapshot_hash=snap,
    )
    preview = CostPreview(
        action="narration_save",
        subject_kind="episode",
        subject_id=episode_id,
        estimate_musd=repay_musd if requires_repay else 0,
        confirm_token=token,
        requires_typed_confirm=needs_typed,
        typed_phrase=phrase,
        snapshot_hash=snap,
        buckets={"tts": repay_musd},
        details={
            "changed_lines": len(changed_ids),
            "billable_chars_delta": chars_delta,
            "estimate_delta_musd": est_delta_musd,
            "requires_repay_confirm": requires_repay,
        },
    )
    return NarrationPreview(
        changed_line_ids=tuple(changed_ids),
        billable_chars_delta=chars_delta,
        tts_repay_musd=repay_musd,
        estimate_delta_musd=est_delta_musd,
        stale_stages=stale_stages,
        requires_repay_confirm=requires_repay,
        cost_preview=preview,
    )


def save_edits(
    svc: Services,
    ctx: ActionContext,
    *,
    episode_id: str,
    edits: dict[str, str],
    expected_versions: dict[str, str],
    preview: NarrationPreview | None = None,
) -> ActionResult:
    """Persist edited narration lines with per-line optimistic concurrency (T-NAR-01/03/05)."""
    current = {line.id: line for line in get_narration(svc, episode_id=episode_id)}
    for line_id, new_text in edits.items():
        if line_id not in current:
            raise NotFound(f"unknown narration line {line_id}")
        validate_narration_text(new_text)
        expected = expected_versions.get(line_id)
        if expected is not None and expected != current[line_id].version_hash:
            raise Conflict(
                f"narration line {line_id} changed since you opened it",
                remediation="Reload the narration editor, merge your edit, and save again.",
            )

    computed = preview or preview_edits(svc, episode_id=episode_id, edits=edits)
    if computed.requires_repay_confirm and ctx.confirm_token is None:
        raise ConfirmationRequired(
            "editing after S5 TTS requires confirming the re-pay preview",
            remediation="Preview the TTS re-pay impact and confirm with its token.",
        )

    def _run() -> dict[str, Any]:
        updated: list[str] = []
        for line_id in computed.changed_line_ids:
            old_text = current[line_id].text_final
            new_text = edits[line_id]
            svc.write.repos.content.set_line_text_final(line_id, new_text)
            svc.write.repos.audit.append(
                actor=ctx.actor,
                entity=f"narration_line:{line_id}",
                event="post_gate_edit",
                payload={
                    "line_id": line_id,
                    "old_text_sha256": hashlib.sha256(old_text.encode("utf-8")).hexdigest(),
                    "new_text_sha256": hashlib.sha256(new_text.encode("utf-8")).hexdigest(),
                },
            )
            updated.append(line_id)
        return {
            "episode_id": episode_id,
            "updated_lines": updated,
            "requires_repay_confirm": computed.requires_repay_confirm,
        }

    return execute_action(
        svc,
        ctx=ctx,
        action="narration_save",
        subject_kind="episode",
        subject_id=episode_id,
        preview=computed.cost_preview if ctx.confirm_token is not None else None,
        paid=computed.requires_repay_confirm,
        naturally_idempotent_free=not computed.requires_repay_confirm,
        payload={"episode_id": episode_id, "changed_lines": list(computed.changed_line_ids)},
        fn=_run,
    )
