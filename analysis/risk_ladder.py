"""Structural swing refinement for detector-owned initial stops.

Current contract: a setup's own invalidation geometry is authoritative. A real
confirmed +1/+2-TF protective swing may refine a break/structure setup, but a
missing swing never falls back to 3.5/5 percent. PIN/rejection setups remain
exactly beyond their own wick/zone and latest causal same-TF swing.

The retired percentage corridor has no runtime adapter or fallback here.
"""
from __future__ import annotations

from typing import Callable, Dict, Optional

# Trader-natural hops (not raw TF_ORDER steps): 30m rides the 1h rung,
# 12h/8h ride 1d — the swing that traders actually mark.
PLUS_ONE_TF = {
    "1m": "3m", "3m": "5m", "5m": "15m", "15m": "1h", "30m": "1h",
    "1h": "4h", "2h": "4h", "4h": "1d", "6h": "1d", "8h": "1d",
    "12h": "1d", "1d": "1w", "3d": "1w", "1w": None,
}
BUFFER_ATR_FRAC = 0.10      # small cushion behind the swing, both sides


def _atr(df, n: int = 14) -> float:
    from analysis.volatility import atr_sma_value
    return atr_sma_value(df, n)


def _last_swing(df, direction: str) -> float:
    """Most recent CONFIRMED fractal pivot (2/2) on the closed frame, on the
    protective side of ``direction`` (last swing low for a LONG stop, swing
    high for a SHORT stop). 0.0 when none exists."""
    try:
        lows = df["low"].astype(float).tolist()
        highs = df["high"].astype(float).tolist()
        n = len(lows)
        want_low = str(direction or "").upper() == "LONG"
        for i in range(n - 3, 1, -1):        # i+2 must exist → pivot confirmed
            if i + 2 >= n:
                continue
            if want_low:
                if lows[i] < lows[i - 1] and lows[i] < lows[i - 2] \
                        and lows[i] <= lows[i + 1] and lows[i] <= lows[i + 2]:
                    return float(lows[i])
            else:
                if highs[i] > highs[i - 1] and highs[i] > highs[i - 2] \
                        and highs[i] >= highs[i + 1] and highs[i] >= highs[i + 2]:
                    return float(highs[i])
    except Exception:
        pass
    return 0.0


def _side_ok(direction: str, entry: float, stop: float) -> bool:
    if stop <= 0 or entry <= 0:
        return False
    return stop < entry if str(direction).upper() == "LONG" else stop > entry


def ladder_stop(symbol: str, direction: str, entry: float, trigger_tf: str,
                structural_pct: float,
                get_klines_fn: Optional[Callable] = None,
                n_candles: int = 140) -> Optional[Dict]:
    """Return a real +1/+2-TF protective swing, or ``None``.

    ``structural_pct`` remains in the signature for backward compatibility but
    no percentage fallback is generated. ``None`` means the caller must keep
    its detector-owned rail/pivot/zone stop untouched.
    """
    try:
        entry = float(entry)
        direction = str(direction or "").upper()
        if entry <= 0:
            return None
        tf = str(trigger_tf or "15m").lower()
        hops = []
        cur = tf
        for _ in range(2):
            cur = PLUS_ONE_TF.get(cur)
            if not cur:
                break
            hops.append(cur)
        fetch = get_klines_fn
        for hop, htf in enumerate(hops, start=1):
            if fetch is None:
                break
            try:
                df = fetch(str(symbol), htf, n_candles, closed_only=True, use_cache=True)
            except Exception:
                df = None
            if df is None or len(df) < 30:
                continue
            swing = _last_swing(df, direction)
            if swing <= 0:
                continue
            atr = _atr(df)
            buf = BUFFER_ATR_FRAC * (atr if atr > 0 else abs(swing) * 0.002)
            stop = swing - buf if direction == "LONG" else swing + buf
            if not _side_ok(direction, entry, stop):
                continue
            # sanity: a swing stop farther than 12% is a data fluke — skip it
            if abs(entry - stop) / entry > 0.12:
                continue
            return {
                "stop": float(stop), "anchor": float(swing),
                "buffer": float(buf), "tf": htf, "hop": hop,
                "basis": "SWING",
            }
        return None
    except Exception:
        return None
