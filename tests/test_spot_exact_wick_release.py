"""Release guards for the Spot exact-wick/3+2 geometry contract."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from analysis import engine_spot as engine
from analysis import viva_geometry as vg
from analysis.spot_engine import _sane_ohlcv, _spot_count, spot_fetch_limits


def _logged_wave_with_one_spike():
    close = np.array([
        95, 98, 102, 110, 103, 96, 88, 96, 102, 108, 100, 93, 86,
        94, 101, 109, 101, 93, 87, 96, 103, 107, 101, 95, 90,
    ], dtype=float)
    high = close + 1.0
    low = close - 1.0
    high[15] = 150.0
    logged = {
        "open": np.log(close),
        "high": np.log(high),
        "low": np.log(low),
        "close": np.log(close),
        "_ts": np.asarray([str(i) for i in range(len(close))]),
    }
    return logged


def test_standard_wick_only_drops_abnormal_extreme_without_body_anchoring():
    logged = _logged_wave_with_one_spike()
    legacy = vg.zigzag_pivots(logged, 0.03, k=2, confirmed_only=True)
    diagnostic = vg.zigzag_pivots(
        logged, 0.03, k=2, confirmed_only=True, preserve_wick_tips=True
    )
    public = vg.zigzag_pivots(
        logged, 0.03, k=2, confirmed_only=True,
        standard_wick_tips_only=True,
    )
    legacy_high = next(p for p in legacy if p["index"] == 15 and p["kind"] == "H")
    diagnostic_high = next(
        p for p in diagnostic if p["index"] == 15 and p["kind"] == "H")
    assert legacy_high.get("spike_adj") is True
    assert math.isclose(math.exp(legacy_high["price"]), 109.0, rel_tol=1e-12)
    assert "spike_adj" not in diagnostic_high
    assert math.isclose(math.exp(diagnostic_high["price"]), 150.0, rel_tol=1e-12)
    assert not any(p["index"] == 15 and p["kind"] == "H" for p in public)


def test_best_pattern_passes_exact_wick_mode_and_never_ranks_invalid_2_plus_2(monkeypatch):
    seen = []

    def fake_fit(*args, **kwargs):
        seen.append(kwargs)
        return []

    monkeypatch.setattr(vg, "fit_patterns", fake_fit)
    frame = pd.DataFrame({
        "timestamp": pd.date_range("2025-01-01", periods=150, freq="4h"),
        "open": np.linspace(10.0, 12.0, 150),
        "high": np.linspace(10.2, 12.2, 150),
        "low": np.linspace(9.8, 11.8, 150),
        "close": np.linspace(10.0, 12.0, 150),
        "volume": 1.0,
    })
    assert engine.best_pattern(frame, "4h") is None
    assert seen and all(call.get("standard_wick_tips_only") is True
                        for call in seen)
    assert all(call.get("pivot_radius") == 2 for call in seen)
    assert all(call.get("touch_tolerance_atr") == 0.60 for call in seen)
    assert engine.spot_touch_tolerance_atr("4h") == 0.60
    assert engine.spot_touch_tolerance_atr("1d") == 0.60
    assert engine.spot_touch_tolerance_atr("3d") == 0.80
    assert engine.spot_touch_tolerance_atr("1w") == 0.80
    assert all(call.get("start_at_first_touch") is True for call in seen)
    source = open(engine.__file__, encoding="utf-8").read()
    assert "legitimate 2+2 pattern" not in source
    assert "min(len(_tu0), len(_tl0))" not in source
    from analysis import spot_adapter
    adapter_source = open(spot_adapter.__file__, encoding="utf-8").read()
    assert 'if line.get("strict_extension_envelope")' not in adapter_source
    assert "standard_wick_tips_only=True" in adapter_source


def test_sane_ohlcv_drops_anomalous_low_not_only_bad_close():
    frame = pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=4, freq="1D"),
        "open": [10.0, 10.0, 10.0, 10.0],
        "high": [11.0, 11.0, 11.0, 11.0],
        "low": [9.0, 0.1, 9.0, 9.0],
        "close": [10.0, 10.0, 10.0, 10.0],
        "volume": [1.0, 1.0, 1.0, 1.0],
    })
    sane = _sane_ohlcv(frame)
    assert len(sane) == 3
    assert sane["low"].min() == 9.0


def test_deep_windows_and_fetch_budget_reach_frozen_macro_contract():
    assert engine.SPOT_ANALYSIS_WINDOWS == (
        150, 210, 280, 350, 420, 560, 700, 800)
    engine_source = open(engine.__file__, encoding="utf-8").read()
    assert "0.35 * union" in engine_source
    assert "min(union, 420)" not in engine_source
    assert engine.spot_analysis_windows(627)[-1] == 627
    assert engine.spot_analysis_windows(1407)[-1] == 800
    assert _spot_count("1d") == 800
    assert _spot_count("1w") == 420
    assert spot_fetch_limits() == {"4h": 420, "1d": 800, "3d": 420, "1w": 420}


def test_every_timeframe_prefers_its_local_reference_span_not_macro_breadth():
    common = dict(upper_distance_atr=1.8, live_width_atr=3.0,
                  live_supported=True, evidence_quality=420.0)
    daily_reference = engine._spot_live_selection_rank(
        "1d", evidence_union=46, **common)
    daily_stale = engine._spot_live_selection_rank(
        "1d", evidence_union=68, **common)
    assert daily_reference > daily_stale

    three_day_reference = engine._spot_live_selection_rank(
        "3d", evidence_union=46, **common)
    three_day_broad = engine._spot_live_selection_rank(
        "3d", evidence_union=68, **common)
    assert three_day_reference > three_day_broad


def test_renderer_keeps_anchors_with_125_bar_floor_and_no_maximum_cap():
    from analysis.spot_pattern_engine import _spot_render_start

    def visible(n, anchors):
        frame = pd.DataFrame({
            "timestamp": pd.date_range("2020-01-01", periods=n, freq="1D"),
        })
        points = [{"index": i, "timestamp": str(frame["timestamp"].iloc[i])}
                  for i in anchors]
        pattern = {"lines": [{"points": points[:2]}, {"points": points[2:]}]}
        return n - _spot_render_start(frame, pattern)

    assert visible(700, [383, 633, 103, 694]) == 657
    assert visible(700, [648, 663, 672, 688]) == 125
    assert visible(413, [169, 346, 201, 387]) == 269
    assert visible(420, [264, 407, 361, 386]) == 172


def test_live_time_tag_is_a_clean_footer_stamp_not_inside_price_or_volume_axes():
    import matplotlib.pyplot as plt
    from analysis import spot_pattern_engine as renderer

    source = open(renderer.__file__, encoding="utf-8").read()
    assert "ax.text(0, y_min" not in source
    fig, price_ax = plt.subplots()
    volume_ax = fig.add_axes([0.1, 0.1, 0.8, 0.1])
    price_ax.set_xlim(-1, 118)
    newest_x = fig.transFigure.inverted().transform(
        (price_ax.transData.transform((99, price_ax.get_ylim()[0]))[0], 0))[0]
    artist = renderer._spot_draw_live_time_tag(
        fig, price_ax, volume_ax, 100,
        "LIVE: 27 Nov 2026 • 18:01 (Tehran)")
    assert artist.axes is None
    assert artist.get_transform() is fig.transFigure
    assert artist.get_position() == (newest_x, 0.052)
    assert artist.get_text().strip() == "27 Nov 2026 • 18:01"
    assert "LIVE" not in artist.get_text()
    assert artist.get_ha() == "right"
    assert artist.get_clip_on() is False
    plt.close(fig)
