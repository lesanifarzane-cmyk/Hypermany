"""Owner law 2026-12-03 — the drawn band must be reference-grade.

His words (verbatim): «اینها کوچک‌ترین ارتباطی به رفرنس‌های ماکرو دارند؟؟ …
چارتهای کوتاه مدت کجا رفتند؟؟»

Measured against the five CryptoCove fixture references and his own complaint
charts, a published two-rail pattern has to satisfy:

* the band is 10–15 % of the panel at its narrow end and ≤38 % (+2 %) at its
  wide end (35–42 % on the references, 55.8 % on the rejected USELESS funnel);
* both rails are drawn across ONE span that stops while the band is readable —
  never each rail from its own pivot to the panel edge (that produced the fan
  through the measured-move box);
* the renderer makes the same measurement independently and refuses what the
  detector could not conform;
* a symbol publishes one geometry per (lane, timeframe), so the short 4h lane
  is no longer collapsed into the daily chart;
* an identical rejection is logged once, not 37 times.
"""
from __future__ import annotations

import math
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from analysis import spot_band_law as band_law


def _frame(n: int = 400, panel_log: float = 1.20) -> pd.DataFrame:
    """A tape whose visible log-price panel is exactly ``panel_log`` tall.

    ``panel_log`` is in NATURAL log (what the chart axis covers), so the price
    ramps from ``lo`` to ``lo * e**panel_log`` across the tape.
    """
    x = np.arange(n, dtype=float)
    close = 100.0 * np.exp(0.002 * np.sin(x / 3.0))
    high = close * np.exp(0.004)
    low = close / np.exp(0.004)
    # recurring extremes so ANY window of >= 20 bars has the full panel height
    half = panel_log / 2.0
    high = np.where(np.arange(n) % 20 == 0, 100.0 * np.exp(half), high)
    low = np.where(np.arange(n) % 20 == 10, 100.0 / np.exp(half), low)
    return pd.DataFrame({
        "timestamp": pd.date_range("2025-01-01", periods=n, freq="1D"),
        "open": close, "high": high, "low": low, "close": close,
        "volume": 1000.0,
    })


def _line(side: str, start_price: float, end_price: float, x0: int, x1: int,
          touches=()) -> dict:
    """A log-fit line exactly like the renderer consumes."""
    s = (math.log10(end_price) - math.log10(start_price)) / float(x1 - x0)
    c = math.log10(start_price) - s * x0
    return {"side": side, "log_fit": True, "log_slope": s, "log_intercept": c,
            "x0": x0, "x1": x1, "touch_indices": list(touches)}


def _converging(band_at_open: float, band_at_end: float, x0: int = 20,
                x1: int = 380, panel: float = 1.20) -> dict:
    """Two rails whose band is ``band_at_*`` × panel wide at each end."""
    frame = _frame(panel_log=panel)
    mid0 = float(frame["close"].iloc[x0])
    mid1 = float(frame["close"].iloc[x1])
    half0 = math.exp(panel * band_at_open / 2.0)
    half1 = math.exp(panel * band_at_end / 2.0)
    upper = _line("HIGH", mid0 * half0, mid1 * half1, x0, x1,
                  touches=(x0, (x0 + x1) // 2, x1))
    lower = _line("LOW", mid0 / half0, mid1 / half1, x0, x1,
                  touches=(x0, x0 + int((x1 - x0) * 0.78), x1))
    return {"type": "TRIANGLE_ASCENDING", "lines": [upper, lower],
            "x0": x0, "x1": x1}


def test_law_constants_match_the_reference_sheets():
    assert (band_law.APEX_MIN, band_law.APEX_MAX) == (0.10, 0.15)
    assert band_law.OPEN_MAX == 0.38
    assert band_law.OPEN_TOLERANCE == 0.02          # his «۳۸٪ + ۲٪»


def test_a_reference_grade_band_passes_and_a_panel_filling_funnel_fails():
    good = _converging(0.32, 0.12)
    verdict = band_law.measure(good, _frame())
    assert verdict["ok"], verdict["reason"]
    assert 0.10 <= verdict["apex"] <= 0.15
    assert verdict["open"] <= 0.40

    # the USELESSUSDT complaint shape: 0.56 → 1.52 of the panel
    funnel = _converging(1.52, 0.56)
    declined = band_law.measure(funnel, _frame())
    assert not declined["ok"]
    assert declined["reason"].startswith("BAND_")


def test_conform_keeps_both_rails_evidenced_and_returns_a_legal_span():
    # wide at the left, legal further right: the trim must move the WIDE end
    wide = _converging(0.60, 0.12)
    kept = band_law.conform(wide, _frame(), family="TRIANGLE_ASCENDING")
    assert kept["ok"], kept["reason"]
    assert kept["x0"] > wide["x0"]
    assert kept["x1"] == wide["x1"]
    assert kept["apex"] <= 0.15 + 1e-9
    assert kept["open"] <= 0.40 + 1e-9
    for side_touches in kept["touches"]:
        assert len(side_touches) >= 2


def test_channel_keeps_a_legal_span_and_a_uniformly_wide_one_is_refused():
    frame = _frame()
    x0, x1 = 100, 380
    mid0 = float(frame["close"].iloc[x0])
    mid1 = float(frame["close"].iloc[x1])
    # parallel rails 30 % of the panel apart (a legal channel band)
    upper = _line("HIGH", mid0 * math.exp(1.20 * 0.30), mid1 * math.exp(1.20 * 0.30),
                  x0, x1, touches=(x0, 250, 360))
    lower = _line("LOW", mid0, mid1, x0, x1, touches=(x0, 200, x1))
    pattern = {"type": "CHANNEL_DESCENDING", "lines": [upper, lower],
               "x0": x0, "x1": x1}
    kept = band_law.conform(pattern, frame, family="CHANNEL_DESCENDING")
    assert kept["ok"], kept["reason"]
    assert kept["open"] <= 0.40 + 1e-9
    assert kept["bars"] >= band_law._MIN_BARS

    # a channel whose rails are uniformly 0.58 of the panel apart is NOT
    # fixable by trimming both ends: refuse it instead of drawing a funnel
    wide_upper = _line("HIGH", mid0 * math.exp(1.20 * 0.58), mid1 * math.exp(1.20 * 0.58),
                       x0, x1, touches=(x0, 250, 360))
    too_wide = {"type": "CHANNEL_DESCENDING", "lines": [wide_upper, lower],
                "x0": x0, "x1": x1}
    assert band_law.conform(too_wide, frame,
                            family="CHANNEL_DESCENDING")["ok"] is False


def test_renderer_refuses_a_band_it_cannot_conform():
    from analysis.spot_pattern_engine import render_cryptocove_spot_chart

    frame = _frame(300)
    # rails ~1.5 panels apart at the live candle: the rejected funnels
    x0, x1 = 220, 299
    upper = _line("HIGH", float(frame["close"].iloc[x0]) * math.exp(0.62),
                  float(frame["close"].iloc[x1]) * math.exp(0.62), x0, x1)
    lower = _line("LOW", float(frame["close"].iloc[x0]) / math.exp(0.58),
                  float(frame["close"].iloc[x1]) / math.exp(0.58), x0, x1)
    pattern = {"type": "TRIANGLE_DESCENDING", "law_slug": "TRIANGLE_DESCENDING",
               "shape": "converging", "lines": [upper, lower], "x0": x0, "x1": x1,
               # the refusal applies to PUBLISHABLE commands, i.e. those that
               # carry the eleven-family contract stamp
               "spot_geometry_contract": "ELEVEN_3_PLUS_2_WICK_V1"}
    candidate = SimpleNamespace(
        symbol="FUNNELUSDT", trigger_timeframe="1d", status="NEAR_BREAK",
        direction="LONG", signal_id="VIVA-SPOT-FUNNEL",
        metadata={"chart_view_tf": "1d", "exchange": "OURBIT",
                  "render_patterns": [pattern],
                  "pattern_type": "TRIANGLE_DESCENDING",
                  "spot_alert_stage": "NEAR_BREAK",
                  "public_code": "VIVA-SPOT-FUNNEL"})
    assert render_cryptocove_spot_chart(frame, candidate) == b""


def test_short_timeframe_lane_is_not_collapsed_into_the_daily_chart():
    from analysis import spot_engine

    rows = []
    for tf, quality in (("4h", 20.0), ("1d", 60.0), ("3d", 40.0)):
        rows.append({"symbol": "BTCUSDT", "tf": tf, "stage": "TOUCH",
                     "pattern_commands": [{"spot_geometry_quality": quality}]})
    chosen = spot_engine.select_best_spot_timeframe(rows)
    assert {row["tf"] for row in chosen} == {"4h", "1d", "3d"}


def test_identical_rejection_is_logged_once_not_thirty_seven_times(capsys):
    from analysis import decision_trace

    decision_trace._DEDUPE.clear()
    for _ in range(37):
        decision_trace.trace_gate("spot_band_conform", decision="REJECT",
                                  reason_code="BAND_NOT_CONFORMABLE",
                                  symbol="GRASSUSDT", trigger_tf="4h")
    lines = [ln for ln in capsys.readouterr().out.splitlines()
             if "spot_band_conform" in ln]
    assert 1 <= len(lines) <= 3          # first line + at most the 25th repeat
    assert "repeats" in lines[-1]
