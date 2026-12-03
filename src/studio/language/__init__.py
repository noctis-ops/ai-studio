"""Language utilities and per-language direction/display metadata."""

from __future__ import annotations

from dataclasses import dataclass

from studio.language.arabic import count_words, normalize_for_tts
from studio.language.tashkeel import (
    TASHKEEL_RANGES,
    TASHKEEL_SET,
    TashkeelCheck,
    check_tashkeel,
    normalize_nfc,
    strip_tashkeel,
)


@dataclass(frozen=True)
class LanguageMeta:
    code: str
    display_name: str
    rtl: bool


LANGUAGE_METADATA: dict[str, LanguageMeta] = {
    "ar": LanguageMeta(code="ar", display_name="Arabic", rtl=True),
    "en": LanguageMeta(code="en", display_name="English", rtl=False),
}


def language_meta(code: str) -> LanguageMeta:
    """Return display/direction metadata for a configured language code."""
    key = code.strip().lower()
    if key in LANGUAGE_METADATA:
        return LANGUAGE_METADATA[key]
    return LanguageMeta(code=key, display_name=key.upper(), rtl=False)


__all__ = [
    "LANGUAGE_METADATA",
    "TASHKEEL_RANGES",
    "TASHKEEL_SET",
    "LanguageMeta",
    "TashkeelCheck",
    "check_tashkeel",
    "count_words",
    "language_meta",
    "normalize_for_tts",
    "normalize_nfc",
    "strip_tashkeel",
]
