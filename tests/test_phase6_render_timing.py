"""Phase 6 H6.4 render timing proof and S12 pts_regular tests (T-QCR-04, T-RTM-01)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from conftest import make_home

from studio.assemble.paths import write_concat_list
from studio.assemble.segments import SegmentSpec, join_segments, mux_audio, render_segment
from studio.config.loader import load_all
from studio.config.presets import ExportPreset
from studio.pipeline.qc_render import run_render_qc
from studio.video.encoders import x264_profile
from studio.video.ffmpeg import run_ffmpeg, run_ffprobe
from studio.video.geometry import fit_plan

pytestmark = pytest.mark.ffmpeg


def _preset() -> ExportPreset:
    return ExportPreset.model_validate(
        {
            "aspect": "16:9",
            "width": 480,
            "height": 270,
            "fps": 24,
            "video": {"maxrate_k": 4000, "bufsize_k": 8000},
            "audio": {"codec": "aac", "bitrate_k": 128, "sample_rate": 48000, "channels": 2},
            "limits": {"max_duration_s": 180},
        }
    )


async def _make_source_video(path: Path, *, duration_s: float = 3.0) -> None:
    await run_ffmpeg(
        [
            "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"testsrc2=s=480x270:r=24:d={duration_s}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "24",
            str(path),
        ]
    )


async def _make_audio(path: Path, *, duration_s: float) -> None:
    await run_ffmpeg(
        [
            "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration_s:.6f}",
            "-af", "volume=-16dB",
            str(path),
        ]
    )


def test_rtm_01_production_join_twelve_mixed_segments_stays_within_bound(tmp_path, monkeypatch):
    """T-RTM-01: production path join of 12 mixed-length segments (incl. 1f and 5f) is PTS-regular."""

    async def scenario() -> None:
        home = make_home(tmp_path, filename="rtm01")
        monkeypatch.setenv("STUDIO_HOME", str(home))
        settings = load_all(home).settings
        profile = x264_profile(settings)
        work = tmp_path / "work"
        work.mkdir(parents=True, exist_ok=True)
        src = work / "src.mp4"
        await _make_source_video(src)

        lengths = [1, 5, 24, 12, 7, 1, 18, 5, 36, 9, 13, 25]
        total_frames = sum(lengths)
        audio = work / "master.wav"
        await _make_audio(audio, duration_s=total_frames / 24.0)

        container = str(settings.assemble.segment_container)
        timescale = int(settings.assemble.video_track_timescale)
        plan = fit_plan(480, 270, 480, 270, tol_pct=5.0)
        parts: list[Path] = []
        for idx, frames in enumerate(lengths):
            spec = SegmentSpec(
                index=idx,
                shot_id=f"shot-{idx}",
                src=src,
                clip_frames=frames,
                dst_w=480,
                dst_h=270,
                input_sha=f"sha-{idx}",
            )
            seg = await render_segment(
                spec,
                plan=plan,
                profile=profile,
                fps=24,
                root=work / "segs",
                container=container,
                video_track_timescale=timescale,
            )
            parts.append(seg.path)

        ext = ".mp4" if container == "mp4" else ".mkv"
        joined = await join_segments(
            parts,
            work / f"joined{ext}",
            max_inputs=int(settings.assemble.max_inputs_per_graph),
            work_dir=work / "join",
            video_track_timescale=timescale if container == "mp4" else None,
        )
        final = await mux_audio(
            joined,
            audio,
            work / "final.mp4",
            audio_bitrate_k=128,
            sample_rate=48000,
            channels=2,
            video_track_timescale=timescale,
        )

        # Measure per-packet pts_time directly with ffprobe.
        stdout, _ = await run_ffprobe(
            [
                "-v", "error", "-select_streams", "v:0",
                "-show_packets", "-show_entries", "packet=pts_time",
                "-print_format", "json", str(final),
            ]
        )
        pkts = json.loads(stdout.decode("utf-8"))["packets"]
        pts = [float(p["pts_time"]) for p in pkts]
        assert len(pts) == total_frames
        deltas = [pts[i + 1] - pts[i] for i in range(len(pts) - 1)]
        target = 1.0 / 24.0
        monotonic_count = sum(1 for d in deltas if d > 0.0)
        deviating_gt_1ms = sum(1 for d in deltas if abs(d - target) > 0.001)
        max_jitter_ms = max(abs(d - target) * 1000.0 for d in deltas)
        assert monotonic_count == len(deltas)
        assert deviating_gt_1ms == 0
        assert max_jitter_ms <= settings.qc.render.pts_jitter_ms

        report = await run_render_qc(
            final,
            settings=settings,
            preset=_preset(),
            expected_frames=total_frames,
        )
        by_name = {c.name: c for c in report.checks}
        assert by_name["pts_regular"].status == "pass", by_name["pts_regular"]
        assert by_name["frame_count"].status == "pass", by_name["frame_count"]

    asyncio.run(scenario())


def test_qcr_04_mixed_timescales_fail_pts_regular_and_production_passes(tmp_path, monkeypatch):
    """T-QCR-04: a purpose-built render mixing timescales fails pts_regular, production passes."""

    async def scenario() -> None:
        home = make_home(tmp_path, filename="qcr04")
        monkeypatch.setenv("STUDIO_HOME", str(home))
        settings = load_all(home).settings
        profile = x264_profile(settings)
        work = tmp_path / "work"
        work.mkdir(parents=True, exist_ok=True)
        src = work / "src.mp4"
        await _make_source_video(src, duration_s=2.0)
        audio = work / "master.wav"
        await _make_audio(audio, duration_s=1.0)

        # Build a mixed-timescale render (12800 vs 90000) reproducing the run-D pacing defect.
        seg_a = work / "seg_a.mp4"
        seg_b = work / "seg_b.mp4"
        common = [
            "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
            "-vf", "scale=480:270,setsar=1", "-an", "-frames:v", "12", "-r", "24",
            *profile.args, "-bf", "0",
        ]
        await run_ffmpeg([*common, "-video_track_timescale", "12800", str(seg_a)])
        await run_ffmpeg([*common, "-video_track_timescale", "90000", str(seg_b)])
        lst = write_concat_list(work / "mixed.concat.txt", [seg_a, seg_b])
        joined_bad = work / "joined_bad.mp4"
        await run_ffmpeg(
            ["-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
             "-i", str(lst), "-c", "copy", str(joined_bad)]
        )
        bad_render = work / "bad.mp4"
        await run_ffmpeg(
            [
                "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(joined_bad), "-i", str(audio),
                "-map", "0:v:0", "-map", "1:a:0",
                "-color_primaries", "bt709", "-color_trc", "bt709",
                "-colorspace", "bt709", "-color_range", "tv",
                "-c:v", "copy",
                "-bsf:v", "h264_metadata=colour_primaries=1:transfer_characteristics=1:"
                "matrix_coefficients=1:video_full_range_flag=0",
                "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
                "-movflags", "+faststart", str(bad_render),
            ]
        )
        bad_report = await run_render_qc(
            bad_render,
            settings=settings,
            preset=_preset(),
            expected_frames=24,
        )
        bad_checks = {c.name: c for c in bad_report.checks}
        assert bad_checks["pts_regular"].status == "fail", bad_checks["pts_regular"]

        # Production path (pinned 90 kHz timescale) passes pts_regular.
        plan = fit_plan(480, 270, 480, 270, tol_pct=5.0)
        parts = []
        for idx in range(2):
            spec = SegmentSpec(
                index=idx, shot_id=f"s{idx}", src=src, clip_frames=12,
                dst_w=480, dst_h=270, input_sha=f"sha-{idx}",
            )
            seg = await render_segment(
                spec, plan=plan, profile=profile, fps=24, root=work / "good_segs",
                container=str(settings.assemble.segment_container),
                video_track_timescale=int(settings.assemble.video_track_timescale),
            )
            parts.append(seg.path)
        joined_good = await join_segments(
            parts,
            work / "joined_good.mp4",
            max_inputs=int(settings.assemble.max_inputs_per_graph),
            work_dir=work / "good_join",
            video_track_timescale=int(settings.assemble.video_track_timescale),
        )
        good_render = await mux_audio(
            joined_good, audio, work / "good.mp4",
            audio_bitrate_k=128, sample_rate=48000, channels=2,
            video_track_timescale=int(settings.assemble.video_track_timescale),
        )
        good_report = await run_render_qc(
            good_render,
            settings=settings,
            preset=_preset(),
            expected_frames=24,
        )
        good_checks = {c.name: c for c in good_report.checks}
        assert good_checks["pts_regular"].status == "pass", good_checks["pts_regular"]

    asyncio.run(scenario())
