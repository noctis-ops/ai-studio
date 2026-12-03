"""Media serving, CAS traversal guard, and render/animatic/QC views (§E8, §I)."""

from __future__ import annotations

import json
import mimetypes
from pathlib import Path
from typing import Any

from studio.services.db import Services
from studio.services.dto import MediaRef
from studio.services.errors import NotFound, PolicyRefused

_KIND_MIME = {
    "video": "video/mp4",
    "image": "image/png",
    "audio": "audio/wav",
    "report": "application/json",
}


def media_ref(svc: Services, sha256: str) -> MediaRef:
    """Resolve a CAS asset inside `data/cas`, returning a placeholder if purged (T-MED-01)."""
    with svc.read.connect() as conn:
        row = conn.execute(
            "SELECT sha256, kind, mime, rel_path, size_bytes, purged_at, purge_reason "
            "FROM assets WHERE sha256 = ?",
            (sha256,),
        ).fetchone()
    if row is None:
        raise NotFound(
            f"unknown asset {sha256}",
            remediation="Verify the asset sha256 exists in this workspace.",
        )

    kind = str(row["kind"])
    guessed = mimetypes.guess_type(str(row["rel_path"]))[0]
    mime = str(row["mime"] or "") or _KIND_MIME.get(kind) or guessed or "application/octet-stream"
    limit_mb = int(getattr(getattr(svc.settings, "ui", None), "inline_video_max_mb", 250))
    limit_bytes = limit_mb * 1024 * 1024

    if row["purged_at"] is not None:
        return MediaRef(
            sha256=str(row["sha256"]),
            kind=kind,
            exists=False,
            purged=True,
            purge_reason=str(row["purge_reason"] or "purged"),
            rel_path=str(row["rel_path"]),
            abs_path=None,
            size_bytes=int(row["size_bytes"] or 0),
            too_large_inline=False,
            inline_limit_bytes=limit_bytes,
            mime=mime,
        )

    cas_root = Path(svc.settings.paths.cas).resolve()
    rel_path = str(row["rel_path"])
    candidate = (cas_root / rel_path).resolve()
    try:
        candidate.relative_to(cas_root)
    except ValueError as exc:
        raise PolicyRefused(
            f"path traversal refused for asset {sha256}",
            remediation="Asset path escapes data/cas and cannot be served.",
        ) from exc

    exists = candidate.is_file()
    size_bytes = candidate.stat().st_size if exists else int(row["size_bytes"] or 0)
    too_large = kind == "video" and size_bytes > limit_bytes
    try:
        home_rel = str(candidate.relative_to(svc.home))
    except ValueError:
        home_rel = rel_path

    return MediaRef(
        sha256=str(row["sha256"]),
        kind=kind,
        exists=exists,
        purged=False,
        purge_reason=None,
        rel_path=home_rel,
        abs_path=str(candidate) if exists else None,
        size_bytes=size_bytes,
        too_large_inline=too_large,
        inline_limit_bytes=limit_bytes,
        mime=mime,
    )


def animatic_view(svc: Services, run_id: str, deliverable_id: str) -> dict[str, Any]:
    """Return animatic video ref + stage metadata for one deliverable."""
    with svc.read.connect() as conn:
        row = conn.execute(
            "SELECT output_json, status FROM stage_runs "
            "WHERE run_id = ? AND stage = 's9_animatic' AND subject_id = ? "
            "ORDER BY rowid DESC LIMIT 1",
            (run_id, deliverable_id),
        ).fetchone()
    if row is None or not row["output_json"]:
        return {"status": row["status"] if row else "missing", "media": None, "output": {}}
    output = json.loads(str(row["output_json"]))
    sha = output.get("animatic_sha256") or output.get("asset_id")
    ref = media_ref(svc, str(sha)) if sha else None
    return {"status": str(row["status"]), "media": ref, "output": output}


def render_view(svc: Services, run_id: str, deliverable_id: str) -> dict[str, Any]:
    """Return assembled render ref + S11 report for one deliverable."""
    with svc.read.connect() as conn:
        row = conn.execute(
            "SELECT output_json, status FROM stage_runs "
            "WHERE run_id = ? AND stage = 's11_assemble' AND subject_id = ? "
            "ORDER BY rowid DESC LIMIT 1",
            (run_id, deliverable_id),
        ).fetchone()
    if row is None or not row["output_json"]:
        return {"status": row["status"] if row else "missing", "media": None, "output": {}}
    output = json.loads(str(row["output_json"]))
    sha = output.get("render_sha256") or output.get("asset_id")
    ref = media_ref(svc, str(sha)) if sha else None
    return {"status": str(row["status"]), "media": ref, "output": output}


def qc_view(svc: Services, run_id: str, deliverable_id: str) -> dict[str, Any]:
    """Return S12 render QC report + render MediaRef for one deliverable."""
    with svc.read.connect() as conn:
        row = conn.execute(
            "SELECT output_json, status FROM stage_runs "
            "WHERE run_id = ? AND stage = 's12_render_qc' AND subject_id = ? "
            "ORDER BY rowid DESC LIMIT 1",
            (run_id, deliverable_id),
        ).fetchone()
    if row is None or not row["output_json"]:
        return {
            "status": row["status"] if row else "missing",
            "checks": [],
            "qc_status": "missing",
            "render_media": None,
            "output": {},
        }
    output = json.loads(str(row["output_json"]))
    render_sha = output.get("render_sha256")
    qc_sha = output.get("qc_report_sha256")
    checks: list[dict[str, Any]] = []
    qc_status = str(output.get("status") or "unknown")
    if qc_sha:
        try:
            ref = media_ref(svc, str(qc_sha))
            if ref.abs_path:
                report = json.loads(Path(ref.abs_path).read_text(encoding="utf-8"))
                checks = list(report.get("checks") or [])
                qc_status = str(report.get("status") or qc_status)
        except (OSError, ValueError, TypeError, KeyError):
            checks = []
    render_media = media_ref(svc, str(render_sha)) if render_sha else None
    return {
        "status": str(row["status"]),
        "qc_status": qc_status,
        "checks": checks,
        "render_media": render_media,
        "output": output,
    }
