"""Money, byte-size, percentage, and label formatting for the UI (B5)."""

from __future__ import annotations


def format_usd(musd: int, *, decimals: int = 2) -> str:
    """Format integer micro-USD as ``$X.YY`` without float rounding."""
    neg = musd < 0
    abs_musd = -musd if neg else musd
    if decimals <= 0:
        dollars = (abs_musd + 500_000) // 1_000_000
        return f"-${dollars:,}" if neg else f"${dollars:,}"
    scale = 10**decimals
    denom = 1_000_000 // scale
    units = (abs_musd + (denom // 2)) // denom
    whole, frac = divmod(units, scale)
    sign = "-" if neg else ""
    return f"{sign}${whole:,}.{frac:0{decimals}d}"


def format_usd_exact(musd: int) -> str:
    """Format small micro-USD amounts cleanly (4 decimals under $0.01, else 2)."""
    if musd != 0 and abs(musd) < 10_000:
        return format_usd(musd, decimals=4)
    return format_usd(musd, decimals=2)


def format_delta_usd(musd: int) -> str:
    """Format a signed micro-USD delta (``+$1.25`` / ``-$0.50`` / ``$0.00``)."""
    if musd > 0:
        return f"+{format_usd_exact(musd)}"
    return format_usd_exact(musd)


def format_bytes(num_bytes: int) -> str:
    """Format byte counts in human-readable binary units."""
    value = float(max(0, int(num_bytes)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{int(num_bytes)} B"


def format_pct(ratio: float) -> str:
    """Format a 0.0-1.0 ratio as a percentage string."""
    clamped = max(0.0, min(1.0, float(ratio)))
    return f"{clamped * 100.0:.1f}%"


def format_ts_short(ts: str | None) -> str:
    """Render an ISO timestamp concisely for UI tables."""
    if not ts:
        return "-"
    text = str(ts).strip()
    if len(text) >= 19 and "T" in text:
        return text[:19].replace("T", " ") + "Z"
    return text


def safe_label(text: str, *, max_len: int = 80) -> str:
    """Collapse newlines and truncate long text for compact UI labels."""
    clean = " ".join(str(text).split())
    if len(clean) <= max_len:
        return clean
    return clean[: max(1, max_len - 1)].rstrip() + "…"
