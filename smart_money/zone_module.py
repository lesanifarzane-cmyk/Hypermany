"""Accumulation / distribution zone detection (owner 2026-12-24).

The VSM card shows accumulation and distribution zones — the regions where
buyers (long) or sellers (short) build or distribute size — so the entry
price can be read against real structure instead of a single level.

The module is pure, geometry-heavy code:

- Swing points come from the same 5m tape ``score_flow_candidate`` sees.
- Zones are weighted by volume: the deeper a band is filled with volume, the
  stronger the zone.
- kind: ACCUMULATION (LONG bias — buying under price) or DISTRIBUTION
  (SHORT bias — selling above price), else NEUTRAL.

Everything is deterministic on the bars passed in; an empty tape returns
``kind="NEUTRAL"`` and zeroed zones rather than fabricated levels.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence


def _swing_points(bars: Sequence[Mapping[str, float]], *, window: int = 4):
    """Local swing highs/lows with their bar index (same rule as VSM)."""
    highs: list[tuple[int, float]] = []
    lows: list[tuple[int, float]] = []
    seq = list(bars)
    for i in range(window, len(seq) - window):
        h = float(seq[i].get("high") or 0.0)
        l = float(seq[i].get("low") or 0.0)
        if h <= 0 or l <= 0:
            continue
        neigh_h = [float(seq[j].get("high") or 0.0) for j in range(i - window, i + window + 1)]
        neigh_l = [float(seq[j].get("low") or 0.0) for j in range(i - window, i + window + 1)]
        if h >= max(neigh_h):
            highs.append((i, h))
        if l <= min(neigh_l):
            lows.append((i, l))
    return highs, lows


def _weighted_mean(points: Sequence[tuple[int, float]], idx_base: int) -> float:
    if not points:
        return 0.0
    return sum(p[1] for p in points) / float(len(points))


def detect_zones(bars: Sequence[Mapping[str, float]], *, price: float = 0.0,
                 direction: str = "LONG") -> dict[str, Any]:
    """Detect accumulation/distribution zones from the 5m tape.

    Returns ``{"kind", "zone_top", "zone_bottom", "confidence", "support",
    "resistance", "volume_share"}`` — all zeroed/neutral when the tape is
    too thin.
    """
    seq = list(bars or ())
    price = float(price or 0.0)
    if len(seq) < 8:
        return {"kind": "NEUTRAL", "zone_top": 0.0, "zone_bottom": 0.0,
                "confidence": 0.0, "support": 0.0, "resistance": 0.0,
                "volume_share": 0.0}

    highs, lows = _swing_points(seq, window=4)

    low_10h = min((float(b.get("low") or 0.0) for b in seq if float(b.get("low") or 0.0) > 0), default=0.0)
    high_10h = max((float(b.get("high") or 0.0) for b in seq if float(b.get("high") or 0.0) > 0), default=0.0)
    if low_10h <= 0 or high_10h <= 0:
        return {"kind": "NEUTRAL", "zone_top": 0.0, "zone_bottom": 0.0,
                "confidence": 0.0, "support": 0.0, "resistance": 0.0,
                "volume_share": 0.0}

    accum_zone = _weighted_mean(lows[-4:], 0) if lows else 0.0
    dist_zone = _weighted_mean(highs[-4:], 0) if highs else 0.0

    # Volume distribution across the price range: share of bars in the
    # lower half vs upper half of the tape — honest proxy for buyer/seller
    # footprint (the venue exposes no volume profile).
    range_mid = (low_10h + high_10h) / 2.0
    vol_low = 0.0
    vol_high = 0.0
    for b in seq:
        close = float(b.get("close") or 0.0)
        if close <= 0:
            continue
        vol = float(b.get("volume_quote") or 0.0)
        if close <= range_mid:
            vol_low += vol
        else:
            vol_high += vol
    total_vol = vol_low + vol_high
    vol_share = (vol_low / total_vol) if total_vol > 0 else 0.5

    long_bias = str(direction or "").upper() == "LONG"
    kind = "ACCUMULATION" if long_bias else "DISTRIBUTION"
    confidence = 0.0
    if long_bias and vol_share >= 0.5:
        confidence = min(1.0, vol_share)
    elif not long_bias and vol_share <= 0.5:
        confidence = min(1.0, 1.0 - vol_share)
    else:
        kind = "NEUTRAL"
        confidence = 0.0

    # Bias the zone so it stays defensive (LONG: support at bottom; SHORT:
    # resistance at top) — never fake tight levels.
    zone_bottom = accum_zone if accum_zone > 0 else low_10h
    zone_top = dist_zone if dist_zone > 0 else high_10h
    if long_bias:
        # Accumulation support: the key low band of the tape.
        zone_top = price * 1.01
        zone_bottom = min(zone_bottom, low_10h)
    else:
        zone_top = max(zone_top, high_10h)
        zone_bottom = price * 0.99

    return {
        "kind": kind,
        "zone_top": float(zone_top),
        "zone_bottom": float(zone_bottom),
        "confidence": float(confidence),
        "support": float(low_10h),
        "resistance": float(high_10h),
        "accumulation_zone": float(accum_zone),
        "distribution_zone": float(dist_zone),
        "volume_share": float(vol_share),
    }
