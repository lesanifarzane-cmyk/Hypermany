"""Unit & rendering tests for the isolated Smart Money pattern & smart-zoom engine."""
from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd
import pytest

from analysis.models import SignalCandidate
from smart_money.albrox import attach_chart_geometry
from smart_money.patterns import (
    compute_smart_zoom_x_bars,
    compute_smart_zoom_y_limits,
    detect_best_smart_money_pattern,
    pattern_anchor_timestamps,
)


def _make_df(closes, highs=None, lows=None, *, freq="4h", start="2026-06-01"):
    c = np.asarray(closes, dtype=float)
    n = len(c)
    o = np.empty_like(c)
    o[0] = c[0]
    o[1:] = c[:-1]
    if highs is None:
        h = np.maximum(o, c) * 1.0018
    else:
        h = np.maximum(np.asarray(highs, dtype=float), np.maximum(o, c))
    if lows is None:
        l = np.minimum(o, c) * 0.9982
    else:
        l = np.minimum(np.asarray(lows, dtype=float), np.minimum(o, c))
    stamps = pd.date_range(start, periods=n, freq=freq, tz="UTC")
    return pd.DataFrame({
        "timestamp": stamps,
        "open": o,
        "high": h,
        "low": l,
        "close": c,
        "volume": np.full(n, 1_000.0, dtype=float),
    })


def _wave_between(n, start_i, upper_fn, lower_fn, *, period=26.0, phase=0.0,
                  lead_mode="up", freq="4h"):
    closes = np.zeros(n, dtype=float)
    highs = np.zeros(n, dtype=float)
    lows = np.zeros(n, dtype=float)
    for i in range(start_i, n):
        lu = math.log10(float(upper_fn(i)))
        ll = math.log10(float(lower_fn(i)))
        s = 0.5 * (1.0 + math.sin(2.0 * math.pi * (i - start_i) / period + phase))
        ly = ll + s * (lu - ll)
        val = 10.0 ** ly
        closes[i] = val
        highs[i] = val * (1.0004 if s > 0.96 else 1.0018)
        lows[i] = val * (0.9996 if s < 0.04 else 0.9982)
        if s > 0.985:
            highs[i] = max(highs[i], 10.0 ** lu)
        if s < 0.015:
            lows[i] = min(lows[i], 10.0 ** ll)
    base = closes[start_i]
    for i in range(start_i):
        frac = float(i) / float(max(start_i, 1))
        if lead_mode == "up":
            v = base * (0.65 + 0.35 * frac)
        elif lead_mode == "down":
            v = base * (1.45 - 0.45 * frac)
        else:
            v = base * (0.98 + 0.02 * math.sin(i * 0.4))
        closes[i] = v
        highs[i] = v * 1.002
        lows[i] = v * 0.998
    return _make_df(closes, highs, lows, freq=freq)


def _zigzag_df(n, knots, *, freq="4h"):
    xs = [int(k[0]) for k in knots]
    lys = [math.log10(float(k[1])) for k in knots]
    log_c = np.interp(np.arange(n, dtype=float), xs, lys)
    c = 10.0 ** log_c
    return _make_df(c, freq=freq)


def test_detects_all_major_classic_pattern_families():
    cases = [
        ("WEDGE_FALLING", "LONG", _wave_between(
            200, 70,
            lambda i: 1.20 * 10 ** (-0.0028 * (i - 70)),
            lambda i: 0.72 * 10 ** (-0.0018 * (i - 70)),
            period=28, phase=1.4)),
        ("WEDGE_RISING", "SHORT", _wave_between(
            200, 70,
            lambda i: 100.0 * 10 ** (0.0014 * (i - 70)),
            lambda i: 68.0 * 10 ** (0.0022 * (i - 70)),
            period=28, phase=-1.4, lead_mode="down")),
        ("CHANNEL_DESCENDING", "LONG", _wave_between(
            200, 60,
            lambda i: 120.0 * 10 ** (-0.0012 * (i - 60)),
            lambda i: 88.0 * 10 ** (-0.0012 * (i - 60)),
            period=26, phase=1.2)),
        ("CHANNEL_ASCENDING", "SHORT", _wave_between(
            200, 60,
            lambda i: 80.0 * 10 ** (0.0012 * (i - 60)),
            lambda i: 58.0 * 10 ** (0.0012 * (i - 60)),
            period=26, phase=-1.2, lead_mode="down")),
        ("TRIANGLE_ASCENDING", "LONG", _wave_between(
            190, 80,
            lambda i: 86800.0,
            lambda i: 74000.0 * 10 ** (0.00042 * (i - 80)),
            period=26, phase=1.2)),
        ("TRIANGLE_DESCENDING", "SHORT", _wave_between(
            190, 80,
            lambda i: 118.0 * 10 ** (-0.00042 * (i - 80)),
            lambda i: 100.0,
            period=26, phase=-1.2, lead_mode="down")),
        ("TRIANGLE_SYMMETRICAL", "LONG", _wave_between(
            190, 80,
            lambda i: 130.0 * 10 ** (-0.00045 * (i - 80)),
            lambda i: 88.0 * 10 ** (0.00040 * (i - 80)),
            period=26, phase=1.2, lead_mode="flat")),
        ("BROADENING", "LONG", _wave_between(
            200, 75,
            lambda i: 110.0 * 10 ** (-0.00055 * (i - 75)),
            lambda i: 92.0 * 10 ** (-0.00145 * (i - 75)),
            period=28, phase=1.4)),
        ("FLAG_BULL", "LONG", _zigzag_df(
            160, [(0, 50), (96, 54), (118, 108), (126, 97), (134, 104),
                  (142, 94), (150, 100.5), (158, 91.2), (159, 92.0)])),
        ("FLAG_BEAR", "SHORT", _zigzag_df(
            160, [(0, 140), (96, 134), (118, 72), (126, 80), (134, 74.5),
                  (142, 82.8), (150, 77.2), (158, 85.4), (159, 84.8)])),
        ("PENNANT_BULL", "LONG", _zigzag_df(
            160, [(0, 60), (90, 64), (112, 114), (120, 96), (128, 110.5),
                  (136, 98.5), (144, 107.0), (152, 101.0), (159, 104.2)])),
        ("RECTANGLE", "LONG", _wave_between(
            180, 75, lambda i: 110.0, lambda i: 94.0, period=26, phase=1.1)),
        ("HEAD_AND_SHOULDERS", "SHORT", _zigzag_df(
            180, [(0, 60), (65, 82), (82, 102), (98, 88), (116, 122),
                  (134, 88), (152, 102), (168, 87), (179, 85)])),
        ("INVERSE_HEAD_AND_SHOULDERS", "LONG", _zigzag_df(
            180, [(0, 140), (65, 118), (82, 98), (98, 112), (116, 78),
                  (134, 112), (152, 98), (168, 113), (179, 115)])),
        ("DOUBLE_TOP", "SHORT", _zigzag_df(
            160, [(0, 60), (80, 90), (105, 118), (128, 102), (150, 117.8), (159, 112)])),
        ("DOUBLE_BOTTOM", "LONG", _zigzag_df(
            160, [(0, 140), (80, 110), (105, 82), (128, 98), (150, 82.2), (159, 88)])),
        ("TRIPLE_TOP", "SHORT", _zigzag_df(
            180, [(0, 65), (60, 90), (78, 112), (96, 96), (114, 111.8),
                  (132, 96), (150, 112.1), (168, 95), (179, 93.5)])),
        ("TRIPLE_BOTTOM", "LONG", _zigzag_df(
            180, [(0, 140), (60, 115), (78, 92), (96, 110), (114, 92.2),
                  (132, 110), (150, 91.9), (168, 111.5), (179, 113.0)])),
    ]
    for expected, direction, df in cases:
        res = detect_best_smart_money_pattern(df, direction=direction, timeframe="4h")
        assert res is not None, f"{expected}: returned None"
        assert res["type"] == expected, f"{expected}: got {res['type']}"
        assert res["engine"] == "SM_PATTERNS_V2"
        assert res["lines"], f"{expected}: missing lines (needed for lock_principal_geometry)"
        for ln in res["lines"]:
            assert ln["log_fit"] is True
            assert len(ln["points"]) >= 2


def test_single_major_trendline_log10_aligned_and_ignores_flash_wick():
    # Exact log10 rising support line spanning 1800 -> 3532 across 160 bars
    # with wildly irregular tops so only ONE trendline is valid.
    tl = _zigzag_df(200, [
        (0, 2600), (35, 1800), (60, 2900), (88, 2246),
        (118, 3950), (140, 2792), (165, 3420), (195, 3532), (199, 3620),
    ], freq="D")
    res = detect_best_smart_money_pattern(tl, direction="LONG", timeframe="1d")
    assert res is not None
    assert res["type"] == "TRENDLINE"
    assert len(res["lines"]) == 1
    assert res["pattern_span"] >= 140
    assert res["touch_count"] >= 3
    ln = res["lines"][0]
    for pt in ln["points"]:
        pred = ln["log_slope"] * float(pt["index"]) + ln["log_intercept"]
        assert abs(pred - math.log10(float(pt["price"]))) < 1e-6

    # Extreme 1-bar +18% flash-wick inside a falling wedge must not destroy it.
    wf = _wave_between(
        200, 70,
        lambda i: 1.20 * 10 ** (-0.0028 * (i - 70)),
        lambda i: 0.72 * 10 ** (-0.0018 * (i - 70)),
        period=28, phase=1.4,
    )
    wf.loc[112, "high"] = float(wf.loc[112, "high"]) * 1.18
    res_wf = detect_best_smart_money_pattern(wf, direction="LONG", timeframe="4h")
    assert res_wf is not None
    assert res_wf["type"] == "WEDGE_FALLING"
    assert res_wf["touch_count"] >= 8


def test_fresh_breakout_and_noise_micro_line_rejection():
    # Fresh breakout from ascending triangle.
    at = _wave_between(
        190, 80,
        lambda i: 86800.0,
        lambda i: 74000.0 * 10 ** (0.00042 * (i - 80)),
        period=26, phase=1.2,
    )
    for k in range(186, 190):
        at.loc[k, ["open", "high", "low", "close"]] = [
            86700 + (k - 186) * 550,
            87500 + (k - 186) * 550,
            86500 + (k - 186) * 500,
            87350 + (k - 186) * 550,
        ]
    res_brk = detect_best_smart_money_pattern(at, direction="LONG", timeframe="4h")
    assert res_brk is not None
    assert res_brk["type"] == "TRIANGLE_ASCENDING"
    assert res_brk["status"] == "FRESH_BREAK"
    assert res_brk["break_direction"] == "UP"

    # Flat constant tape & short tape return None (no invented geometry).
    flat = _make_df(np.full(140, 100.0))
    assert detect_best_smart_money_pattern(flat, direction="LONG", timeframe="4h") is None
    short = _make_df(np.linspace(100.0, 105.0, 30))
    assert detect_best_smart_money_pattern(short, direction="LONG", timeframe="4h") is None

    # Tiny 10-bar 2-touch micro-line at the end of a flat tape is rejected.
    c = np.full(150, 100.0)
    c[140:] = [100.0, 101.2, 100.1, 100.9, 100.2, 100.7, 100.3, 100.5, 100.35, 100.4]
    micro = _make_df(c)
    res_m = detect_best_smart_money_pattern(micro, direction="SHORT", timeframe="1h")
    if res_m is not None:
        assert res_m["pattern_span"] >= 18


def test_smart_zoom_x_and_y_framing_invariants():
    wf = _wave_between(
        260, 90,
        lambda i: 1.40 * 10 ** (-0.0022 * (i - 90)),
        lambda i: 0.85 * 10 ** (-0.0014 * (i - 90)),
        period=28, phase=1.4,
    )
    res = detect_best_smart_money_pattern(wf, direction="LONG", timeframe="4h")
    assert res is not None
    meta = {
        "owned_pattern": res,
        "render_patterns": [res],
        "smart_money_pattern_span": res["pattern_span"],
    }
    assert pattern_anchor_timestamps(meta)

    vis_n = compute_smart_zoom_x_bars(wf, meta, timeframe="4h")
    assert res["pattern_span"] + 10 <= vis_n <= len(wf)
    assert compute_smart_zoom_x_bars(wf, {}, timeframe="4h") == 120

    vis = wf.tail(vis_n).reset_index(drop=True)
    # Add an isolated extreme flash-wick spike to verify Y-zoom resists crushing candles.
    vis_spike = vis.copy()
    vis_spike.loc[40, "high"] = float(vis_spike.loc[40, "high"]) * 1.9
    last = float(vis["close"].iloc[-1])
    tools = [last * 0.94, last, last * 0.975, last * 1.03, last * 1.06, last * 1.10]
    yl, yh = compute_smart_zoom_y_limits(vis_spike, tools, direction="LONG")
    assert yl < min(tools) and yh > max(tools)
    # Candle block share on the clean tape stays comfortably bounded (<= 0.68).
    clean_span = math.log10(float(vis["high"].max()) / float(vis["low"].min()))
    pane_span = math.log10(yh / yl)
    assert clean_span / pane_span <= 0.68


def test_viva_points_xs_handles_tz_aware_and_tz_naive_and_renders_cleanly(monkeypatch, tmp_path, capsys):
    from bot import messages_v7 as m7
    from database import db as db_mod

    monkeypatch.setenv("VIVA_NO_FREEZE_WRITE", "1")
    monkeypatch.setattr(db_mod, "DB_PATH", str(tmp_path / "test_signals.db"))

    hs = _zigzag_df(
        180, [(0, 60), (65, 82), (82, 102), (98, 88), (116, 122),
              (134, 88), (152, 102), (168, 87), (179, 85)],
    )
    # Both tz-aware and tz-naive frame indices must resolve without TypeError.
    for tz_aware in (True, False):
        f_idx = pd.DatetimeIndex(hs["timestamp"])
        if not tz_aware:
            f_idx = f_idx.tz_convert("UTC").tz_localize(None)
        f = hs.set_index(f_idx)
        xs = m7._viva_points_xs(
            [{"timestamp": hs["timestamp"].iloc[82].isoformat(), "price": 102.0},
             {"timestamp": hs["timestamp"].iloc[116].isoformat(), "price": 122.0}],
            f,
        )
        assert xs == [pytest.approx(82.0), pytest.approx(116.0)]

    last = float(hs["close"].iloc[-1])
    cand = SignalCandidate(
        signal_id="sm-test-hs-render", symbol="ZECUSDT", style="SWING",
        setup_code="ALBROX", setup_name="Smart Money Cohort",
        strategy_fa="test", direction="SHORT", score=84, status="CONFIRMED",
        entry_zone_bottom=last, entry_zone_top=last * 1.02,
        planned_entry=last, sl=last * 1.05, tp1=last * 0.965, tp2=last * 0.935,
        rr_tp1=1.2, rr_tp2=2.0, bias="BEARISH", trigger_timeframe="4h",
        market={"venue": "OURBIT"},
        metadata={
            "smart_money_aggregate": True,
            "smart_money_zones_locked": True,
            "aggregate_tier_label": "GOLD",
            "target_ladder": {"targets": [last * 0.965, last * 0.935, last * 0.90], "weights": [50, 25, 25]},
            "pattern_type": "SMART_MONEY_STRUCTURAL",
        },
    )
    slug = attach_chart_geometry(cand, hs, timeframe="4h", replace_structural_label=True)
    assert slug == "HEAD_AND_SHOULDERS"
    assert cand.metadata["smart_money_pattern_engine"] == "SM_PATTERNS_V2"
    # JSON round-trip safe.
    roundtripped = json.loads(json.dumps(cand.metadata))
    assert roundtripped["owned_pattern"]["pivots_ts"]
    assert roundtripped["owned_pattern"]["lines"]

    png = m7.generate_chart(hs, cand, confirmed=True, immutable_frame=True)
    out = capsys.readouterr().out
    assert "R63 pivot draw warning" not in out
    assert isinstance(png, (bytes, bytearray)) and png[:8] == b"\x89PNG\r\n\x1a\n"
