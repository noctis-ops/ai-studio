"""Safe media rendering helpers for CAS assets and oversize videos (§E8, T-MED-01..02)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import streamlit as st

from studio.services.dto import MediaRef
from studio.ui.format import format_bytes


def is_inline_video_allowed(size_bytes: int | None, max_mb: int) -> bool:
    """Return True when a video's size fits within ``inline_video_max_mb``."""
    if size_bytes is None or max_mb <= 0:
        return False
    return int(size_bytes) <= int(max_mb) * 1024 * 1024


def describe_media_ref(ref: MediaRef, *, max_video_mb: int | None = None) -> dict[str, Any]:
    """Return a safe, display-ready summary of a `MediaRef` (no raw home paths)."""
    if ref.purged:
        return {
            "status": "purged",
            "sha256": ref.sha256,
            "kind": ref.kind,
            "size": format_bytes(ref.size_bytes),
            "path": ref.rel_path,
            "inline": False,
            "reason": ref.purge_reason or "purged",
        }
    if not ref.exists or not ref.abs_path:
        return {
            "status": "missing",
            "sha256": ref.sha256,
            "kind": ref.kind,
            "size": format_bytes(ref.size_bytes),
            "path": ref.rel_path,
            "inline": False,
            "reason": "asset file missing from CAS",
        }
    too_large = ref.too_large_inline
    if max_video_mb is not None and ref.kind == "video":
        too_large = not is_inline_video_allowed(ref.size_bytes, max_video_mb)
    if too_large:
        return {
            "status": "oversize",
            "sha256": ref.sha256,
            "kind": ref.kind,
            "size": format_bytes(ref.size_bytes),
            "path": ref.rel_path,
            "inline": False,
            "reason": f"exceeds inline video limit ({format_bytes(ref.inline_limit_bytes)})",
        }
    return {
        "status": "live",
        "sha256": ref.sha256,
        "kind": ref.kind,
        "size": format_bytes(ref.size_bytes),
        "path": ref.rel_path,
        "inline": True,
        "reason": None,
    }


def render_media_ref(
    ref: MediaRef,
    *,
    max_video_mb: int | None = None,
    label: str = "",
) -> dict[str, Any]:
    """Render an image, audio, or bounded inline video, or a safe placeholder."""
    info = describe_media_ref(ref, max_video_mb=max_video_mb)
    if label:
        st.caption(label)
    if info["status"] == "purged":
        st.info(f"Asset purged ({info['reason']}) · sha={ref.sha256[:12]} · {info['size']}")
        return info
    if info["status"] == "missing":
        st.warning(f"Asset missing ({info['reason']}) · sha={ref.sha256[:12]}")
        return info
    if info["status"] == "oversize":
        st.warning(
            f"Video exceeds inline limit ({info['size']}): open locally at `{info['path']}` "
            f"(sha={ref.sha256[:12]}). No streaming proxy is provided in v1."
        )
        return info

    media_path = Path(str(ref.abs_path))
    if ref.kind == "image":
        st.image(str(media_path), caption=f"{info['path']} ({info['size']})")
    elif ref.kind == "video":
        st.video(media_path)
        st.caption(f"sha={ref.sha256[:12]} · {info['size']} · {info['path']}")
    elif ref.kind == "audio":
        st.audio(str(media_path))
        st.caption(f"sha={ref.sha256[:12]} · {info['size']}")
    else:
        st.code(f"sha={ref.sha256} path={info['path']} size={info['size']}")
    return info
