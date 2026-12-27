"""VIP VSM universe (owner 2026-12-27).

The VIP lane runs the EXACT VSM rules (ALBROX chart, entries, money,
exits) but only for the owner's symbol list (~30 coins) and its
statistics are kept completely separate from VSM in the webapp.

The owner supplies the list; until then ``VIP_SYMBOLS`` stays empty and
the VIP page honestly shows "not configured yet" (no phantom symbols).

To activate: put the base symbols here (with or without the USDT
suffix, any case), e.g. ``("BTC", "ETH", "SOLUSDT")``, and deploy.
"""
from __future__ import annotations

# Owner VIP symbol list — filled by the owner (2026-12-27: "نمادها رو من میگم").
VIP_SYMBOLS: tuple[str, ...] = ()


def base_of(symbol: str) -> str:
    """BTCUSDT -> BTC (tolerant of bare bases and lowercase)."""
    s = str(symbol or "").strip().upper()
    return s[:-4] if s.endswith("USDT") else s


def vip_set() -> set[str]:
    """Normalised VIP base-symbol set."""
    return {base_of(s) for s in VIP_SYMBOLS if base_of(s)}


def is_vip(symbol: str) -> bool:
    return base_of(symbol) in vip_set()
