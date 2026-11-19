"""One volatility ruler for VIVA geometry, setup and execution code.

The owner contract is deliberately narrow: True Range, a trailing arithmetic
mean, and period 14 unless a caller explicitly requests another period.  This
module is the only place that defines ATR semantics; callers may choose price
or natural-log coordinates, but may not substitute high-low range, a median,
or Wilder/EMA smoothing and still call the result ATR.
"""
from __future__ import annotations

import math
from typing import Mapping, Sequence

import numpy as np
import pandas as pd


def true_range(df: pd.DataFrame) -> pd.Series:
    """Conventional True Range, including gaps from the previous close."""
    if df is None or len(df) == 0:
        return pd.Series(dtype=float)
    try:
        high = pd.to_numeric(df["high"], errors="coerce")
        low = pd.to_numeric(df["low"], errors="coerce")
        close = pd.to_numeric(df["close"], errors="coerce")
    except Exception:
        return pd.Series(dtype=float)
    previous_close = close.shift(1)
    values = pd.concat(
        [high - low, (high - previous_close).abs(), (low - previous_close).abs()],
        axis=1,
    ).max(axis=1, skipna=True)
    return values.where(np.isfinite(values) & (values >= 0))


def atr_sma(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Trailing SMA of True Range.

    ``min_periods=1`` keeps partial diagnostic frames causal and usable while
    preserving the exact period-14 trailing mean once 14 bars exist.
    """
    n = max(1, int(period))
    tr = true_range(df)
    if tr.empty:
        return tr
    return tr.rolling(window=n, min_periods=1).mean()


def atr_sma_value(df: pd.DataFrame, period: int = 14) -> float:
    """Latest finite positive value from :func:`atr_sma`, else ``0.0``."""
    try:
        series = atr_sma(df, period)
        value = float(series.iloc[-1]) if len(series) else 0.0
        return value if math.isfinite(value) and value > 0 else 0.0
    except Exception:
        return 0.0


def log_ohlc_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Return OHLC in natural-log coordinates; invalid prices fail closed."""
    if df is None or len(df) == 0:
        return pd.DataFrame(columns=("open", "high", "low", "close"))
    out = pd.DataFrame(index=df.index)
    for key in ("open", "high", "low", "close"):
        values = pd.to_numeric(df[key], errors="coerce")
        out[key] = np.log(values.where(values > 0))
    return out


def atr_log_sma_value(df: pd.DataFrame, period: int = 14) -> float:
    """Latest TR/SMA ATR in natural-log price coordinates."""
    return atr_sma_value(log_ohlc_frame(df), period)


def atr_log_sma_from_arrays(values: Mapping[str, Sequence[float]],
                            period: int = 14) -> float:
    """Array adapter for legacy log-geometry modules.

    ``values`` must already contain natural-log ``high``, ``low`` and ``close``
    arrays.  No coordinate conversion or fallback volatility is invented here.
    """
    try:
        frame = pd.DataFrame({
            "high": np.asarray(values["high"], dtype=float),
            "low": np.asarray(values["low"], dtype=float),
            "close": np.asarray(values["close"], dtype=float),
        })
        return atr_sma_value(frame, period)
    except Exception:
        return 0.0
