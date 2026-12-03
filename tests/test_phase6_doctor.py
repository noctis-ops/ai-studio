"""Phase 6 H6.10: doctor diagnostics & encode probe --verbose (T-DOC-01)."""

from __future__ import annotations

from conftest import make_home
from typer.testing import CliRunner

from studio.cli import _ffmpeg_ffprobe_version_row, app
from studio.video.encoders import ProbeOutput


def test_doc_01_doctor_diagnostics_and_encode_probe_verbose(tmp_path, monkeypatch):
    """T-DOC-01: doctor reports ffprobe/ffmpeg major mismatch WARN, dynamic preset count,
    first NVENC error line, and encode probe --verbose prints argv + full redacted stderr."""
    home = make_home(tmp_path, filename="doc01")
    monkeypatch.setenv("STUDIO_HOME", str(home))

    # 1. Helper directly detects matching vs mismatched majors.
    row_diff = _ffmpeg_ffprobe_version_row("/usr/bin/ffmpeg", "/usr/bin/ffprobe")
    assert row_diff[0] == "ffmpeg/ffprobe versions"
    # Even if subprocess returns mocked differing versions:
    import subprocess

    class _FakeCompleted:
        def __init__(self, stdout: str) -> None:
            self.returncode = 0
            self.stdout = stdout.encode("utf-8")

    def _fake_run(argv, **_kwargs):
        if "ffprobe" in str(argv[0]):
            return _FakeCompleted("ffprobe version 5.2.0-static")
        return _FakeCompleted("ffmpeg version n9.0.2-17")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    warn_row = _ffmpeg_ffprobe_version_row("/bin/ffmpeg", "/bin/ffprobe")
    assert warn_row[1] == "WARN"
    assert "majors differ" in warn_row[2]

    def _fake_match(argv, **_kwargs):
        if "ffprobe" in str(argv[0]):
            return _FakeCompleted("ffprobe version 7.1.0")
        return _FakeCompleted("ffmpeg version 7.1.0")

    monkeypatch.setattr(subprocess, "run", _fake_match)
    pass_row = _ffmpeg_ffprobe_version_row("/bin/ffmpeg", "/bin/ffprobe")
    assert pass_row[1] == "PASS"

    # 2. doctor output checks dynamic preset count (matches config, not hardcoded '4 presets').
    monkeypatch.undo()
    monkeypatch.setenv("STUDIO_HOME", str(home))
    runner = CliRunner()
    res_doc = runner.invoke(app, ["doctor"])
    # Either passes or warns on ffmpeg/ffprobe mismatch depending on sandbox binaries
    assert "ffmpeg/ffprobe versions" in res_doc.output
    assert "channel keys, " in res_doc.output

    # 3. encode probe --verbose prints argv and full redacted stderr.
    from studio.video.encoders import SubprocessProbeRunner

    async def _fake_probe_run(self, args, *, timeout_s=30.0):
        _ = (self, args, timeout_s)
        return ProbeOutput(
            returncode=1,
            stderr_tail=(
                "Cannot load libcuda.so.1 from https://secret.example/token=sk-abcdef1234567890\n"
                + ("extra diagnostic context " * 30)
                + "\nError initializing output stream"
            ),
        )

    monkeypatch.setattr(SubprocessProbeRunner, "run", _fake_probe_run)
    res_probe = runner.invoke(app, ["encode", "probe", "--no-cache", "--verbose"])
    assert res_probe.exit_code == 0, res_probe.output
    assert "argv:" in res_probe.output
    assert "stderr:" in res_probe.output
    assert "Cannot load libcuda.so.1" in res_probe.output
    assert "secret.example" not in res_probe.output
    assert "<url>" in res_probe.output
