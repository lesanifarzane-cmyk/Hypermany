"""Regression tests for offline preview and opt-in PNG palette encoding."""
import io

import numpy as np
import pandas as pd
from PIL import Image

from bot.messages_v7 import _encode_png
from tools.render_perp_white import render


class FlatLine:
    def __init__(self, price):
        self.price = price

    def price_at(self, x):
        return self.price


def test_perp_offline_preview_renders_with_time_axis(tmp_path):
    n = 20
    df = pd.DataFrame({
        "timestamp": pd.date_range("2025-01-01", periods=n, freq="4h", tz="UTC"),
        "open": np.full(n, 100.0), "high": np.full(n, 103.0),
        "low": np.full(n, 97.0), "close": np.full(n, 101.0),
        "volume": np.full(n, 10.0),
    })
    a = {"view": {"x_from": 0, "x_to": 25, "pad_right": 6,
                   "y_min": 90, "y_max": 110},
         "upper": FlatLine(103), "lower": FlatLine(97), "x0": 0,
         "tf": "4h", "breakout": {"status": "WATCH"}, "fa": "test"}
    path = tmp_path / "preview.png"
    assert render(df, a, str(path), "TEST") == str(path)
    with Image.open(path) as image:
        assert image.format == "PNG"
        assert image.width > 0 and image.height > 0


def test_png_is_unchanged_by_default_and_opt_in_available(monkeypatch):
    image = Image.new("RGB", (100, 100), "white")
    original = io.BytesIO()
    image.save(original, "PNG")
    raw = original.getvalue()
    monkeypatch.delenv("VIVA_PNG_PALETTE", raising=False)
    assert _encode_png(raw) == raw
    monkeypatch.setenv("VIVA_PNG_PALETTE", "0")
    assert _encode_png(raw) == raw
    monkeypatch.setenv("VIVA_PNG_PALETTE", "1")
    encoded = _encode_png(raw)
    with Image.open(io.BytesIO(encoded)) as result:
        assert result.size == (100, 100)


def test_zoom_bands_follow_the_2026_11_05_law():
    """Setups 90..230 bars, spot 160..350 bars — pattern-driven inside the band."""
    from analysis.models import SignalCandidate
    from bot import messages_v7 as M
    from tools.render_spot_cryptocove import (spot_window_count, SPOT_CANDLE_FLOOR,
                                              SPOT_CANDLE_CEIL)
    assert (M._SETUP_CANDLE_MIN, M._SETUP_CANDLE_MAX) == (90, 230)
    for tf in ("15m", "1h", "4h", "8h", "12h", "1d", "3d", "1w"):
        for x0 in (0, 50, 150, 250):
            n = spot_window_count(tf, x0, 400)
            assert SPOT_CANDLE_FLOOR <= n <= SPOT_CANDLE_CEIL
    cand = SignalCandidate(
        signal_id="band", symbol="X", style="SWING", setup_code="TLBREAK",
        setup_name="TLBREAK", strategy_fa="f", direction="LONG", score=8,
        status="READY", entry_zone_bottom=1.0, entry_zone_top=1.1,
        planned_entry=1.05, sl=0.9, tp1=1.3, tp2=1.4, rr_tp1=1.0, rr_tp2=2.0,
        bias="LONG", trigger_timeframe="1d", metadata={})
    frame = pd.DataFrame({"close": np.arange(400, dtype=float)})
    for base in (200, 300, 600):
        assert 90 <= M._setup_chart_count(cand, "1d", base, frame) <= 230


# ── 2026-11-05 selector law: pivots → shape → zoom → cluster side ──────────
def _tri_tape(n=260, seed=11, up=True):
    rng = np.random.default_rng(seed)
    base = np.linspace(100, 118 if up else 88, n) + rng.normal(0, 0.35, n).cumsum() * 0.25
    o = base + rng.normal(0, 0.2, n)
    c = base + rng.normal(0, 0.2, n)
    h = np.maximum(o, c) + np.abs(rng.normal(0, 0.25, n))
    l = np.minimum(o, c) - np.abs(rng.normal(0, 0.25, n))
    return pd.DataFrame({"timestamp": pd.date_range("2026-01-01", periods=n, freq="4h"),
                         "open": o, "high": h, "low": l, "close": c,
                         "volume": rng.uniform(10, 40, n)})


def test_selector_uses_this_frames_pivots_only_and_names_a_real_family():
    from analysis import pattern_select as ps
    from analysis.patterns16 import PATTERN16_LIBRARY
    df = _tri_tape(240)
    items = ps.build_structures(df, "4h")
    assert items, "a clean trend tape must yield at least one validated shape"
    for s in items[:5]:
        assert s.slug in PATTERN16_LIBRARY or s.slug == "TRENDLINE"
        assert s.touches >= 2
        assert s.span >= 12
        # every pivot behind the shape lives inside this very frame
        for ln in (s.upper, s.lower):
            if ln is not None:
                assert all(0 <= int(t) < len(df) for t in ln.touches)


def test_selector_dedupes_coincident_edges():
    """«گاهی روی یک پترن چند خط روی هم رسم میشه» — one drawing, one entry."""
    from analysis import pattern_select as ps
    df = _tri_tape(240, seed=5)
    items = ps.build_structures(df, "4h")
    for i, a in enumerate(items):
        for b in items[i + 1:]:
            du = ps._edge_gap(a.upper, b.upper)
            dl = ps._edge_gap(a.lower, b.lower)
            same = ((du is not None and du < 0.02 and a.upper is not None and b.upper is not None)
                    or (dl is not None and dl < 0.02 and a.lower is not None and b.lower is not None))
            assert not (same and a.slug == b.slug), "coincident duplicates survived"


def test_zoom_is_derived_from_the_shape_inside_the_law_band():
    from analysis import pattern_select as ps
    df = _tri_tape(300)
    s = ps.select(df, "4h")
    assert s is not None
    win = ps.window_for(s, len(df))
    eff_hi = max(ps.SETUP_BAND[1], s.span + ps.PAD_LEFT + ps.PAD_RIGHT + 1)
    assert ps.SETUP_BAND[0] <= win["count"] <= eff_hi
    assert win["x_from"] <= s.x0, "the window must include the shape's first pivot"
    assert win["bias"] in ("UP", "DOWN")


def test_cluster_bias_is_the_side_the_price_is_closest_to():
    from analysis import pattern_select as ps
    df = _tri_tape(300)
    s = ps.select(df, "4h")
    assert s is not None
    if s.upper is None or s.lower is None:
        edge = s.upper if s.upper is not None else s.lower
        close = float(np.log(df["close"].iloc[-1]))
        assert s.bias == ("UP" if edge.at(len(df) - 1) > close else "DOWN")
        return
    up = s.upper.at(len(df) - 1)
    lo = s.lower.at(len(df) - 1)
    close = float(np.log(df["close"].iloc[-1]))
    assert s.bias == ("UP" if (up - close) <= (close - lo) else "DOWN")
