"""Shared trend/pattern wick-anchor doctrine.

A standard pivot shadow is market structure and remains the exact anchor.
Only a shadow that is abnormal by *both* robust rulers is demoted to its body:
three times the median comparable wick and one-and-a-half ATR.
"""
from __future__ import annotations

WICK_OUTLIER_MEDIAN_MULT = 3.0
WICK_OUTLIER_ATR_MULT = 1.5


def is_nonstandard_wick(wick: float, median_wick: float, atr: float) -> bool:
    try:
        w = max(0.0, float(wick))
        med = max(float(median_wick), 1e-12)
        unit = max(float(atr), 0.0)
        return bool(unit > 0.0
                    and w >= WICK_OUTLIER_MEDIAN_MULT * med
                    and w >= WICK_OUTLIER_ATR_MULT * unit)
    except (TypeError, ValueError):
        return False
