"""Stable public and internal identities for Smart Money state."""
from __future__ import annotations

import hashlib
import re


_SAFE_ASSET = re.compile(r"[^A-Z0-9]+")


def _digest(*parts: object, size: int = 16) -> str:
    material = "|".join(str(part) for part in parts).encode("utf-8")
    return hashlib.sha256(material).hexdigest()[:size].upper()


def asset_slug(asset: str, limit: int = 10) -> str:
    clean = _SAFE_ASSET.sub("", str(asset or "").upper().replace("USDC", ""))
    return (clean or "ASSET")[:limit]


def fill_identity(wallet: str, payload: dict) -> str:
    """Use Hyperliquid's trade id when available, with a stable fallback."""
    tid = payload.get("tid")
    if tid not in (None, ""):
        return f"HLF-{str(wallet).lower()}-{tid}"
    return "HLF-" + _digest(
        str(wallet).lower(), payload.get("hash"), payload.get("oid"),
        payload.get("time"), payload.get("coin"), payload.get("side"),
        payload.get("sz"), payload.get("px"), size=32,
    )


def position_identity(wallet: str, asset: str, opening_fill_id: str) -> str:
    """One public code for a position chain until close or reversal."""
    digest = _digest(str(wallet).lower(), asset, opening_fill_id, size=10)
    return f"VSM-{asset_slug(asset)}-{digest}"


def event_identity(wallet: str, asset: str, fill_id: str, event_type: str,
                   previous_size: object, new_size: object) -> str:
    return "SME-" + _digest(
        str(wallet).lower(), str(asset).upper(), fill_id, event_type,
        previous_size, new_size, size=20,
    )


def daily_report_identity(day: str) -> str:
    return f"SMRPT-{str(day).replace('-', '')}"
