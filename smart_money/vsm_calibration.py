"""VSM executed-flow calibration (owner law S10, 2026-12-24 dump).

Why this exists
---------------
The VSM side gate used one fixed number for every symbol: buy share >= 56%
over the last 15m meant LONG, sell share >= 56% meant SHORT.  In volume
trading that is not calibrated: a 57/43 split on $8k of executed flow is
mostly noise (a handful of prints), while the same 53/47 split on $2M of
executed flow is thousands of trades disagreeing with the noise band.

This module scales the required imbalance with the size of the executed
window it was measured on -- the bigger the real executed sample, the
closer to 50/50 a genuine edge is allowed to be:

* ``side_threshold(window_usd, base)`` -- the share the heavy side must
  carry.  Thin windows are pushed UP (more imbalance demanded), deep
  windows are relaxed slightly.  Always clamped to [0.53, 0.68] so the
  configured base (0.56 accum / 0.62 breakout) can never degenerate.
* ``dominance_threshold(window_usd)`` -- the opposing share that counts
  as REAL dominance for the post-TP1/TP2 sell warning (S9) and for the
  severe flow-fade emergency exit.  Monotone decreasing in window size.

Honesty boundary: these tiers are volume-trading sample-size heuristics
(imbalance significance grows with executed notional), NOT fitted from a
labelled production outcome dataset -- the repo contains gate telemetry
(reject reasons) but no per-signal forward-return labels to fit against.
When such labels exist, refit the tier edges; the functions' contract
(monotone, clamped, deterministic) must stay.
"""
from __future__ import annotations

# Executed-window USD tiers (last-15m executed notional for the side gate,
# last-4-bars executed notional for the fade/warning checks).
_TIERS: tuple[tuple[float, float, float], ...] = (
    # (window_usd_below, side_adjustment, dominance_threshold)
    (10_000.0, 0.06, 0.62),
    (50_000.0, 0.03, 0.59),
    (250_000.0, 0.00, 0.56),
    (1_000_000.0, -0.01, 0.54),
    (float("inf"), -0.02, 0.52),
)

SIDE_THRESHOLD_MIN = 0.53
SIDE_THRESHOLD_MAX = 0.68

# A dominance reading on dust flow is not information: the opposing side
# must also carry at least this much executed USD before anyone warns/exits.
MIN_DOMINANCE_NET_USD = 1_000.0


def _tier(window_usd: float) -> tuple[float, float]:
    w = max(0.0, float(window_usd or 0.0))
    for below, adjust, dominance in _TIERS:
        if w < below:
            return adjust, dominance
    return _TIERS[-1][1], _TIERS[-1][2]


def side_threshold(window_usd: float, base: float) -> float:
    """Share the heavy side must carry given the executed window size."""
    adjust, _ = _tier(window_usd)
    value = float(base or 0.0) + adjust
    return min(SIDE_THRESHOLD_MAX, max(SIDE_THRESHOLD_MIN, value))


def dominance_threshold(window_usd: float) -> float:
    """Opposing-share level that counts as real dominance (S9 / fade)."""
    _, dominance = _tier(window_usd)
    return dominance
