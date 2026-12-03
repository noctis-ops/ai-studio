"""System diagnostics, worker status, encoder probe, and redacted config (§H, H6.9, H6.10)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

from studio.config.loader import load_all
from studio.config.settings import _DEPRECATED_SETTINGS, deprecated_settings_in_file
from studio.core.locks import probe_worker_status, worker_lock_paths
from studio.domain.errors import StudioError
from studio.services._runtime import run_coro
from studio.services.db import Services
from studio.services.dto import DoctorRow, WorkerStatusView
from studio.services.redact import redact_payload, redact_text


def parse_ff_binary_version(binary: str | None) -> tuple[str, int | None]:
    """Return (short_version_label, major_int_or_None) from `<bin> -version`."""
    if not binary:
        return ("missing", None)
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [binary, "-version"],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except Exception as exc:
        return (f"error: {exc}", None)
    text = proc.stdout.decode("utf-8", "replace").strip()
    if proc.returncode != 0 or not text:
        return (f"exit {proc.returncode}", None)
    first = text.splitlines()[0]
    m = re.search(r"version\s+n?(\d+)\.(\d+)(?:\.(\d+))?", first)
    if m:
        ver = ".".join(p for p in m.groups() if p is not None)
        return (ver, int(m.group(1)))
    m_git = re.search(r"version\s+([^\s]+)", first)
    label = m_git.group(1) if m_git else first[:40]
    return (label, None)


def ffmpeg_ffprobe_version_row(ffmpeg: str | None, ffprobe: str | None) -> DoctorRow:
    ff_label, ff_major = parse_ff_binary_version(ffmpeg)
    fp_label, fp_major = parse_ff_binary_version(ffprobe)
    detail = f"ffmpeg={ff_label}, ffprobe={fp_label}"
    if not ffmpeg or not ffprobe:
        return DoctorRow("ffmpeg/ffprobe versions", "WARN", detail)
    if ff_major is None or fp_major is None or ff_major != fp_major:
        return DoctorRow("ffmpeg/ffprobe versions", "WARN", f"{detail} (majors differ)")
    return DoctorRow("ffmpeg/ffprobe versions", "PASS", detail)


def _cfg_fail_row(home: Path, exc: Exception) -> list[DoctorRow]:
    return [
        DoctorRow(
            "studio config",
            "FAIL",
            redact_text(f"load_all({home}): {exc}"[:200], home=home),
        )
    ]


def _tts_registry_rows(home: Path) -> list[DoctorRow]:
    try:
        config = load_all(home)
    except StudioError as exc:
        return _cfg_fail_row(home, exc)
    rows: list[DoctorRow] = []
    for key, entry in sorted(config.registry.models.items()):
        if entry.capability != "tts" or entry.simulated:
            continue
        fails: list[str] = []
        warns: list[str] = []
        if entry.placeholder:
            fails.append("placeholder model_id (confirm the ElevenLabs model first)")
        if entry.needs_confirmation:
            warns.append("needs_confirmation is true")
        if entry.pricing_verified_on is None:
            warns.append(
                "price never verified (set pricing_verified_on after checking your dashboard)"
            )
        if fails:
            rows.append(DoctorRow(f"TTS registry {key}", "FAIL", "; ".join(fails + warns)))
        elif warns:
            rows.append(DoctorRow(f"TTS registry {key}", "WARN", "; ".join(warns)))
        else:
            rows.append(
                DoctorRow(
                    f"TTS registry {key}",
                    "PASS",
                    f"verified {entry.pricing_verified_on}; "
                    f"commercial_use_verified={entry.commercial_use_verified}",
                )
            )
    if not rows:
        rows.append(
            DoctorRow("TTS registry", "WARN", "no non-simulated TTS entries (sandbox only?)")
        )
    return rows


def _phase3_doctor_rows(home: Path, read_conn: sqlite3.Connection | None) -> list[DoctorRow]:
    rows: list[DoctorRow] = []
    try:
        config = load_all(home)
    except StudioError as exc:
        return _cfg_fail_row(home, exc)
    settings = config.settings

    try:
        from studio.video.ffmpeg import ffmpeg_version

        ff_version = run_coro(ffmpeg_version())
        via = (
            "-/filter_complex (ffmpeg >= 7)"
            if ff_version >= (7, 0, 0)
            else "-filter_complex_script (ffmpeg < 7)"
        )
        rows.append(DoctorRow("ffmpeg filtergraph file option", "PASS", via))
    except Exception as exc:
        rows.append(
            DoctorRow(
                "ffmpeg filtergraph file option",
                "WARN",
                redact_text(str(exc)[:160], home=home),
            )
        )

    fps = settings.render.fps
    sample_rate = settings.audio.sample_rate
    if sample_rate % fps == 0:
        rows.append(
            DoctorRow(
                f"sample rate % fps ({sample_rate} % {fps})",
                "PASS",
                f"{sample_rate // fps} samples/frame",
            )
        )
    else:
        rows.append(
            DoctorRow(
                f"sample rate % fps ({sample_rate} % {fps})",
                "FAIL",
                f"{sample_rate} must be divisible by render.fps={fps}",
            )
        )

    if os.environ.get("ELEVENLABS_API_KEY"):
        rows.append(DoctorRow("ELEVENLABS_API_KEY", "PASS", "set (value hidden)"))
    else:
        rows.append(
            DoctorRow(
                "ELEVENLABS_API_KEY",
                "WARN",
                "not set — required for real TTS calls (sandbox/mock does not need it)",
            )
        )

    keep = settings.tts.keep_diacritics
    rows.append(
        DoctorRow(
            "tts.keep_diacritics",
            "PASS",
            (
                "sends diacritized text as-is (higher char cost, better Arabic tashkeel)"
                if keep
                else "strips diacritics before sending (A/B knob; changes TTS cache keys)"
            ),
        )
    )

    if read_conn is not None:
        try:
            lib_rows = read_conn.execute(
                "SELECT kind, intensity, moods_json, active FROM audio_library"
            ).fetchall()
            if not lib_rows:
                rows.append(DoctorRow("audio library", "WARN", "empty — run `studio library scan`"))
            else:
                active = [r for r in lib_rows if r["active"]]
                per_kind: dict[str, int] = {}
                for r in active:
                    per_kind[str(r["kind"])] = per_kind.get(str(r["kind"]), 0) + 1
                counts = ", ".join(f"{kind}={n}" for kind, n in sorted(per_kind.items()))
                rows.append(
                    DoctorRow(
                        "audio library",
                        "PASS",
                        f"active: {counts}; inactive: {len(lib_rows) - len(active)}",
                    )
                )
                cells: set[tuple[str, int]] = set()
                for r in active:
                    if r["kind"] != "music" or r["intensity"] is None:
                        continue
                    try:
                        tags = json.loads(str(r["moods_json"]))
                    except json.JSONDecodeError:
                        tags = []
                    for tag in tags:
                        cells.add((str(tag), int(r["intensity"])))
                empty = [
                    f"{mood}@{i}"
                    for mood in config.vocab.moods
                    for i in range(1, 6)
                    if (mood, i) not in cells
                ]
                if empty:
                    rows.append(
                        DoctorRow(
                            "library mood x intensity",
                            "WARN",
                            f"{len(empty)} empty cells (e.g. {', '.join(empty[:5])})"
                            " — selection falls back to neighbors",
                        )
                    )
                else:
                    rows.append(
                        DoctorRow(
                            "library mood x intensity",
                            "PASS",
                            f"all {len(config.vocab.moods)} x 5 cells covered",
                        )
                    )

            voice_rows = read_conn.execute(
                "SELECT settings_json FROM character_voices"
            ).fetchall()
            unattested = 0
            for voice in voice_rows:
                try:
                    from studio.audio.voice import parse_voice_settings

                    parsed = parse_voice_settings(str(voice["settings_json"]))
                    attested = parsed.license_attested_at
                except Exception:
                    attested = None
                if not attested:
                    unattested += 1
            if not voice_rows:
                rows.append(
                    DoctorRow("voice attestations", "PASS", "no voices configured in this home")
                )
            elif unattested:
                rows.append(
                    DoctorRow(
                        "voice attestations",
                        "FAIL",
                        f"{unattested}/{len(voice_rows)} voices lack license_attested_at "
                        f"(re-run `studio voice set ... --attest-commercial` before final)",
                    )
                )
            else:
                rows.append(
                    DoctorRow(
                        "voice attestations", "PASS", f"{len(voice_rows)} voices attested"
                    )
                )
        except Exception as exc:
            rows.append(
                DoctorRow(
                    "audio library / voices",
                    "FAIL",
                    redact_text(str(exc)[:200], home=home),
                )
            )

    rows.extend(_tts_registry_rows(home))
    return rows


def _media_doctor_rows(home: Path, missing_filters: list[str] | None) -> list[DoctorRow]:
    rows: list[DoctorRow] = []
    try:
        config = load_all(home)
    except StudioError as exc:
        return _cfg_fail_row(home, exc)
    settings = config.settings

    if os.environ.get("FAL_KEY"):
        rows.append(DoctorRow("FAL_KEY", "PASS", "set (value hidden)"))
    else:
        rows.append(
            DoctorRow(
                "FAL_KEY",
                "WARN",
                "not set — required for real image/video calls (sandbox mocks do not need it)",
            )
        )

    media_entries = [
        (key, entry)
        for key, entry in sorted(config.registry.models.items())
        if entry.capability in ("image_reference_generate", "image_to_video")
    ]
    for key, entry in media_entries:
        problems: list[str] = []
        if entry.placeholder:
            problems.append(f"placeholder endpoint {entry.model_ref!r}")
        if entry.needs_confirmation:
            problems.append("needs_confirmation is true")
        if entry.pricing_verified_on is None and not entry.simulated:
            problems.append("price never verified")
        if entry.is_zero_price and not entry.simulated and not entry.pricing_acknowledged_free:
            problems.append("zero price without pricing_acknowledged_free")
        licence = (
            "commercial use verified"
            if entry.commercial_use_verified
            else "commercial use NOT verified (final blocked)"
        )
        verified_on = entry.pricing_verified_on
        verified_text = verified_on.isoformat() if verified_on else "never"
        name = f"media registry {key} (verified {verified_text})"
        if problems:
            rows.append(DoctorRow(name, "WARN", "; ".join(problems) + f" · {licence}"))
        else:
            rows.append(DoctorRow(name, "PASS", licence))

    if not media_entries:
        rows.append(DoctorRow("media registry", "WARN", "no media entries (sandbox only?)"))
    for key, entry in media_entries:
        if entry.placeholder:
            rows.append(
                DoctorRow(
                    f"placeholder endpoint {key}",
                    "WARN",
                    f"{entry.model_ref!r} — the operator must confirm the endpoint, "
                    "pricing and commercial licence before spending",
                )
            )

    for key, entry in media_entries:
        spec = entry.media
        if spec is None:
            rows.append(
                DoctorRow(
                    f"media spec {key}",
                    "WARN",
                    "no media wire contract — confirm it in model_registry.yaml",
                )
            )
            continue
        aspects = ",".join(spec.supported_aspects) or "(unset)"
        if entry.capability == "image_to_video":
            durations = ",".join(str(d) for d in spec.supported_durations_s) or "(unset)"
            detail = f"durations_s={durations} · aspects={aspects}"
        else:
            detail = f"max_refs={spec.max_refs} · aspects={aspects}"
        rows.append(DoctorRow(f"media spec {key}", "PASS", detail))

    billing = settings.media.failed_job_billing
    rows.append(
        DoctorRow(
            "media.failed_job_billing",
            "WARN",
            f"{billing!r} — unverified how fal bills failed/flagged jobs; "
            "'charge' reserves worst case (conservative), 'free' releases on failure",
        )
    )

    visual = (
        "signalstats",
        "blackdetect",
        "freezedetect",
        "ssim",
        "fps",
        "scale",
        "setpts",
        "tpad",
        "trim",
    )
    if missing_filters is None:
        rows.append(DoctorRow("ffmpeg visual filters", "WARN", "capability probe did not run"))
    else:
        missing_visual = [name for name in visual if name in missing_filters]
        if missing_visual:
            rows.append(
                DoctorRow(
                    "ffmpeg visual filters",
                    "FAIL",
                    "missing: " + ", ".join(missing_visual),
                )
            )
        else:
            rows.append(DoctorRow("ffmpeg visual filters", "PASS", ", ".join(visual)))

    chain_mode = settings.media.chain_mode
    if chain_mode == "off":
        rows.append(DoctorRow("media.chain_mode", "PASS", "'off' (Phase 5 owns chaining)"))
    else:
        rows.append(
            DoctorRow(
                "media.chain_mode",
                "FAIL",
                f"{chain_mode!r} — only 'off' is supported before Phase 5",
            )
        )
    return rows


def _config_note_rows(home: Path) -> list[DoctorRow]:
    path = home / "configs" / "settings.yaml"
    keys = deprecated_settings_in_file(path)
    return [DoctorRow(f"{key} (deprecated)", "INFO", _DEPRECATED_SETTINGS[key]) for key in keys]


def _llm_registry_rows(home: Path) -> list[DoctorRow]:
    from studio.config.registry import Per1mTokens

    try:
        config = load_all(home)
    except StudioError as exc:
        return _cfg_fail_row(home, exc)
    rows: list[DoctorRow] = []
    expectations = (
        ("llm.creative", "anthropic", "claude-sonnet-4-5-20250929", "Anthropic LLM"),
        ("llm.light", "openai", "gpt-4o-mini", "OpenAI LLM"),
    )
    for key, provider_name, expected_model, label in expectations:
        entry = config.registry.models.get(key)
        if entry is None:
            rows.append(DoctorRow(f"{label} (missing from registry)", "FAIL", key))
            continue
        verified_on = entry.pricing_verified_on
        verified_text = verified_on.isoformat() if verified_on else "never"
        name = f"{label} ({entry.model_id}, verified {verified_text})"
        problems: list[str] = []
        if entry.provider != provider_name:
            problems.append(f"provider={entry.provider!r}, expected {provider_name!r}")
        if entry.model_id != expected_model:
            problems.append("model_id changed; operator must re-verify and re-approve")
        if entry.needs_confirmation:
            problems.append("needs_confirmation is true")
        if verified_on is None:
            problems.append("pricing never verified")
        if isinstance(entry.pricing, Per1mTokens):
            price_detail = f"in=${entry.pricing.in_usd}/MTok out=${entry.pricing.out_usd}/MTok"
        else:
            price_detail = f"unit={entry.pricing.unit}"
        if problems:
            rows.append(DoctorRow(name, "FAIL", "; ".join(problems)))
            continue
        licence = (
            "commercial use verified"
            if entry.commercial_use_verified
            else "commercial use NOT verified (final blocked)"
        )
        rows.append(
            DoctorRow(name, "PASS", f"verified {verified_text} · {price_detail} · {licence}")
        )
    return rows


def _phase5_doctor_rows(home: Path) -> list[DoctorRow]:
    import shutil

    rows: list[DoctorRow] = []
    try:
        app_config = load_all(home)
    except StudioError as exc:
        return [DoctorRow("Phase 5 config", "FAIL", redact_text(str(exc)[:180], home=home))]
    settings = app_config.settings

    for label, path in (
        ("export.root", Path(settings.paths.home) / settings.export.root),
        ("export.draft_root", Path(settings.paths.home) / settings.export.draft_root),
    ):
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe = path / ".doctor-write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            rows.append(
                DoctorRow(f"{label} writable", "PASS", redact_text(str(path), home=home))
            )
        except OSError as exc:
            rows.append(
                DoctorRow(
                    f"{label} writable",
                    "FAIL",
                    redact_text(f"{path}: {exc}", home=home),
                )
            )

    try:
        usage = shutil.disk_usage(Path(settings.paths.home))
        free_gb = usage.free / 1024**3
        status = "PASS" if free_gb >= 5 else ("WARN" if free_gb >= 1 else "FAIL")
        rows.append(DoctorRow("free disk (renders/exports)", status, f"{free_gb:.1f} GB free"))
    except OSError as exc:
        rows.append(
            DoctorRow(
                "free disk (renders/exports)",
                "WARN",
                redact_text(str(exc)[:160], home=home),
            )
        )

    channels = sorted(app_config.channels.channels)
    presets = sorted(app_config.presets.channels)
    missing_presets = [key for key in channels if key not in presets]
    rows.append(
        DoctorRow(
            "presets vs channels",
            "FAIL" if missing_presets else "PASS",
            (
                f"missing presets for channels: {', '.join(missing_presets)}"
                if missing_presets
                else f"{len(channels)} channel keys, {len(app_config.presets.channels)} presets"
            ),
        )
    )

    retention = settings.retention
    small = [
        name
        for name, value in (
            ("keep_raw_clips_days", retention.keep_raw_clips_days),
            ("keep_narration_audio_days", retention.keep_narration_audio_days),
            ("rejected_attempt_days", retention.rejected_attempt_days),
        )
        if int(value) < 1
    ]
    rows.append(
        DoctorRow(
            "retention windows",
            "WARN" if small else "PASS",
            f"raw clips {retention.keep_raw_clips_days}d, narration "
            f"{retention.keep_narration_audio_days}d, rejected attempts "
            f"{retention.rejected_attempt_days}d"
            + (f" (zero: {', '.join(small)})" if small else ""),
        )
    )

    leftovers: list[str] = []
    for root in (
        Path(settings.paths.home) / settings.export.root,
        Path(settings.paths.home) / settings.export.draft_root,
    ):
        if root.is_dir():
            leftovers.extend(str(path) for path in root.rglob(".tmp-*") if path.is_dir())
    rows.append(
        DoctorRow(
            "leftover export .tmp-* dirs",
            "WARN" if leftovers else "PASS",
            f"{len(leftovers)} leftover (removed by the next export)" if leftovers else "none",
        )
    )
    return rows


def collect_doctor_rows(
    home: Path, *, read_conn: sqlite3.Connection | None = None
) -> list[DoctorRow]:
    """Collect the complete read-only doctor table (shared by CLI and UI, T-UI-09)."""
    checks: list[DoctorRow] = []

    version = sys.version_info
    py_ok = version >= (3, 11)
    checks.append(
        DoctorRow(
            "python >= 3.11",
            "PASS" if py_ok else "FAIL",
            f"{version.major}.{version.minor}.{version.micro}",
        )
    )

    sqlite_version = sqlite3.sqlite_version
    try:
        major, minor = (int(part) for part in sqlite_version.split(".")[:2])
        sqlite_ok = (major, minor) >= (3, 35)
    except ValueError:
        sqlite_ok = False
    checks.append(DoctorRow("sqlite >= 3.35", "PASS" if sqlite_ok else "FAIL", sqlite_version))

    def _which(binary: str) -> str | None:
        from studio.video.ffmpeg import find_binary

        try:
            return find_binary(binary)
        except Exception:
            return None

    missing: list[str] | None = None
    ffmpeg = _which("ffmpeg")
    checks.append(DoctorRow("ffmpeg on PATH", "PASS" if ffmpeg else "FAIL", ffmpeg or "not found"))
    ffprobe = _which("ffprobe")
    checks.append(
        DoctorRow("ffprobe on PATH", "PASS" if ffprobe else "FAIL", ffprobe or "not found")
    )

    try:
        from studio.video.ffmpeg import REQUIRED_FILTERS, capability_check

        ff_version, missing = run_coro(capability_check())
        version_ok = ff_version >= (5, 0, 0)
        checks.append(
            DoctorRow(
                "ffmpeg >= 5.0",
                "PASS" if version_ok else "FAIL",
                ".".join(str(part) for part in ff_version),
            )
        )
        checks.append(ffmpeg_ffprobe_version_row(ffmpeg, ffprobe))
        checks.append(
            DoctorRow(
                "ffmpeg audio filters",
                "PASS" if not missing else "FAIL",
                ", ".join(missing) if missing else f"{len(set(REQUIRED_FILTERS))} filters present",
            )
        )
    except Exception as exc:
        checks.append(
            DoctorRow(
                "ffmpeg capability check",
                "FAIL",
                redact_text(str(exc)[:200], home=home),
            )
        )
        if ffmpeg or ffprobe:
            checks.append(ffmpeg_ffprobe_version_row(ffmpeg, ffprobe))

    checks.extend(_phase3_doctor_rows(home, read_conn))
    checks.extend(_media_doctor_rows(home, missing))
    checks.extend(_config_note_rows(home))
    checks.extend(_llm_registry_rows(home))

    nvenc = "WARN"
    detail = "skipped (ffmpeg missing)"
    if ffmpeg:
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
                [
                    ffmpeg,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=black:s=64x64",
                    "-frames:v",
                    "1",
                    "-c:v",
                    "h264_nvenc",
                    "-f",
                    "null",
                    "-",
                ],
                capture_output=True,
                timeout=15,
            )
            if proc.returncode == 0:
                nvenc, detail = "PASS", "h264_nvenc encode OK"
            else:
                from studio.video.encoders import scrub_text

                lines = [
                    ln.strip()
                    for ln in proc.stderr.decode("utf-8", "replace").splitlines()
                    if ln.strip()
                ]
                detail = (scrub_text(lines[0]) if lines else "")[:160] or "encode failed"
        except Exception as exc:
            detail = f"probe failed: {exc}"
    checks.append(
        DoctorRow("NVENC h264 probe (informational)", nvenc, redact_text(detail, home=home))
    )

    if ffmpeg:
        try:
            from studio.video.encoders import SubprocessProbeRunner, driver_string
            from studio.video.encoders import resolve_encoder as _resolve_encoder
            from studio.video.ffmpeg import ffmpeg_version as _ffmpeg_version

            settings = load_all(home).settings
            resolution = run_coro(
                _resolve_encoder(
                    settings,
                    SubprocessProbeRunner(),
                    geometries=[(settings.render.fps, settings.render.fps)],
                    cache_path=Path(settings.paths.home) / settings.encode.probe.cache_file,
                    ffmpeg_version=".".join(str(p) for p in run_coro(_ffmpeg_version())),
                    driver=driver_string(),
                )
            )
            checks.append(
                DoctorRow(
                    "encoder selection (Phase 5)",
                    "INFO",
                    f"{resolution.profile.name} ({resolution.reason})",
                )
            )
        except Exception as exc:
            checks.append(
                DoctorRow(
                    "encoder selection (Phase 5)",
                    "WARN",
                    f"could not resolve: {redact_text(str(exc)[:160], home=home)}",
                )
            )

    try:
        probe_dir = home / "data"
        probe_dir.mkdir(parents=True, exist_ok=True)
        probe_file = probe_dir / ".doctor-write-test"
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink()
        checks.append(
            DoctorRow(
                f"write access to {redact_text(str(probe_dir), home=home)}",
                "PASS",
                redact_text(str(probe_dir), home=home),
            )
        )
    except OSError as exc:
        checks.append(
            DoctorRow(
                f"write access to {redact_text(str(home / 'data'), home=home)}",
                "FAIL",
                redact_text(str(exc), home=home),
            )
        )

    checks.extend(_phase5_doctor_rows(home))
    return [
        DoctorRow(
            check=redact_text(row.check, home=home),
            status=row.status,
            detail=redact_text(row.detail, home=home),
        )
        for row in checks
    ]


def doctor_rows(svc: Services) -> list[DoctorRow]:
    """Return read-only environment checks for the workspace (T-UI-09)."""
    if svc.db_path.is_file():
        with svc.read.connect() as conn:
            return collect_doctor_rows(svc.home, read_conn=conn)
    return collect_doctor_rows(svc.home, read_conn=None)


def worker_status(svc: Services) -> WorkerStatusView:
    """Probe the single-instance worker lock via try-lock (T-WRK-02, T-WRK-03)."""
    lock_path, _ = worker_lock_paths(svc.home)
    info = probe_worker_status(svc.home)
    return WorkerStatusView(
        status=str(info["status"]),
        pid=int(info["pid"]) if isinstance(info.get("pid"), int) else None,
        started_at=str(info["started_at"]) if info.get("started_at") else None,
        version=str(info["version"]) if info.get("version") else None,
        lock_path=redact_text(str(lock_path), home=svc.home),
        stale_info=bool(info.get("stale_info")),
    )


def encoder_probe(svc: Services, *, refresh: bool = False) -> dict[str, Any]:
    """Run or read cached NVENC/x264 encoder resolution."""
    from studio.video.encoders import SubprocessProbeRunner, driver_string, resolve_encoder
    from studio.video.ffmpeg import ffmpeg_version

    settings = svc.settings
    geometries = sorted({(p.width, p.height) for p in svc.config.presets.channels.values()})
    cache_file = settings.encode.probe.cache_file
    cache_path = Path(cache_file) if Path(cache_file).is_absolute() else svc.home / cache_file
    if refresh and cache_path.is_file():
        cache_path.unlink(missing_ok=True)
    version = ".".join(str(part) for part in run_coro(ffmpeg_version()))
    resolution = run_coro(
        resolve_encoder(
            settings,
            SubprocessProbeRunner(),
            geometries=geometries,
            cache_path=cache_path,
            ffmpeg_version=version,
            driver=driver_string(),
        )
    )
    report = resolution.report()
    report["geometries"] = [f"{w}x{h}" for w, h in geometries]
    return dict(redact_payload(report, home=svc.home))


def config_summary(svc: Services) -> dict[str, Any]:
    """Read-only redacted summary of effective settings & channel config (§H)."""
    raw_settings = svc.settings.model_dump(mode="json")
    return dict(redact_payload(raw_settings, home=svc.home))


def pending_migrations(home: Path) -> list[int]:
    """Return sorted migration version numbers not yet applied in ``home`` (T-LCH-02)."""
    from studio.db.migrate import MIGRATIONS_DIR

    svc = Services(home)
    name_re = re.compile(r"^(\d{3,})_.*\.sql$")
    available = sorted(
        int(m.group(1))
        for p in MIGRATIONS_DIR.glob("*.sql")
        if (m := name_re.match(p.name)) is not None
    )
    if not svc.db_path.is_file():
        return available
    with svc.read.connect() as conn:
        has_meta = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
        ).fetchone()
        if has_meta is None:
            return available
        done = {int(row[0]) for row in conn.execute("SELECT version FROM schema_migrations")}
    return [ver for ver in available if ver not in done]
