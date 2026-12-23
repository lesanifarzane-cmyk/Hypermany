"""Locked visual acceptance laws for the final Spot/setup chart surgery."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
from PIL import Image


ROOT = Path(__file__).parents[1]


def _frame(n: int = 180) -> pd.DataFrame:
    x = np.arange(n, dtype=float)
    close = 100.0 + 1.8 * np.sin(x / 8.0) + 0.01 * x
    open_ = close + 0.45 * np.sin(x / 5.0)
    return pd.DataFrame({
        "timestamp": pd.date_range("2025-01-01", periods=n, freq="1D"),
        "open": open_,
        "high": np.maximum(open_, close) + 1.0,
        "low": np.minimum(open_, close) - 1.0,
        "close": close,
        "volume": 1_000.0 + 200.0 * np.cos(x / 7.0),
    })


def _line(side: str, level: float, frame: pd.DataFrame) -> dict:
    return {
        "side": side,
        "slope": 0.0,
        "intercept": float(level),
        "x0": 20,
        "touch_indices": [20, 70, 120],
        "points": [
            {"index": 20, "ts": str(frame["timestamp"].iloc[20]),
             "price": float(level)},
            {"index": 120, "ts": str(frame["timestamp"].iloc[120]),
             "price": float(level)},
        ],
    }


def _candidate(frame: pd.DataFrame, family: str):
    pattern = {
        "type": family,
        "law_slug": family,
        "shape": "parallel",
        "spot_geometry_quality": 99.0,
        "lines": [_line("HIGH", 108.0, frame), _line("LOW", 94.0, frame)],
    }
    return SimpleNamespace(
        symbol="BTCUSDT", trigger_timeframe="1d", status="NEAR_BREAK",
        direction="LONG", signal_id=f"VIVA-SPOT-{family}",
        metadata={
            "chart_view_tf": "1d", "exchange": "OURBIT",
            "render_patterns": [pattern], "pattern_type": family,
            "spot_alert_stage": "NEAR_BREAK",
            "public_code": f"VIVA-SPOT-{family}",
        },
    )


def test_rectangle_is_soft_pink_borderless_and_other_families_keep_edges(monkeypatch):
    import matplotlib.axes
    from analysis.render_contract import STRUCTURE_LINE_WIDTH
    from analysis.spot_pattern_engine import render_cryptocove_spot_chart

    frame = _frame()
    fills = []
    lines = []
    original_fill = matplotlib.axes.Axes.fill_between
    original_plot = matplotlib.axes.Axes.plot

    def spy_fill(self, *args, **kwargs):
        fills.append(dict(kwargs))
        return original_fill(self, *args, **kwargs)

    def spy_plot(self, *args, **kwargs):
        lines.append(dict(kwargs))
        return original_plot(self, *args, **kwargs)

    monkeypatch.setattr(matplotlib.axes.Axes, "fill_between", spy_fill)
    monkeypatch.setattr(matplotlib.axes.Axes, "plot", spy_plot)

    png = render_cryptocove_spot_chart(
        frame, _candidate(frame, "RECTANGLE_BULLISH"), confirmed=False)
    assert len(png) > 1_000
    rectangle_fills = [call for call in fills
                       if str(call.get("facecolor", "")).upper() == "#F3A6B6"]
    assert len(rectangle_fills) == 1
    assert rectangle_fills[0]["edgecolor"] == "none"
    assert float(rectangle_fills[0]["linewidth"]) == 0.0
    assert not [call for call in lines
                if str(call.get("color", "")).upper() == "#1F2328"
                and float(call.get("linewidth", 0.0)) == STRUCTURE_LINE_WIDTH]

    fills.clear()
    lines.clear()
    channel_png = render_cryptocove_spot_chart(
        frame, _candidate(frame, "CHANNEL_DESCENDING"), confirmed=False)
    assert len(channel_png) > 1_000
    assert not [call for call in fills
                if str(call.get("facecolor", "")).upper() == "#F3A6B6"]
    assert len([call for call in lines
                if str(call.get("color", "")).upper() == "#1F2328"
                and float(call.get("linewidth", 0.0)) == STRUCTURE_LINE_WIDTH]) >= 2


def test_black_axis_tags_unique_ids_and_lossless_logo_pipeline_are_source_locked():
    setup = (ROOT / "bot" / "messages_v7.py").read_text(encoding="utf-8")
    spot = (ROOT / "analysis" / "spot_pattern_engine.py").read_text(
        encoding="utf-8")

    assert '_axis_tags.append((float(_live_px), _price(_live_px), "#000000"))' in setup
    assert '"facecolor": "#000000"' in setup
    assert "facecolor='#000000'" in spot
    assert "ID  {_artifact_signal_id(candidate)}" in setup
    assert "f'ID  {_uid}'" in spot
    assert "vivasignals-logo@4x.png" in setup and "vivasignals-logo@4x.png" in spot
    # Setup is resized exactly once with Pillow before Agg; the canvas must not
    # perform a second Lanczos/RGBA pass. Spot keeps its independent pipeline.
    assert "mark = src.resize(size, resampling.LANCZOS)" in setup
    assert 'interpolation="none", resample=False' in setup
    assert "interpolation='lanczos', resample=True" in spot
    assert '.convert("RGB")' in setup

    logo = Image.open(ROOT / "assets" / "vivasignals-logo@4x.png")
    assert logo.mode == "RGBA"
    assert min(logo.size) >= 1_000


def test_spot_render_remains_truecolour_at_reference_resolution():
    from analysis.spot_pattern_engine import render_cryptocove_spot_chart

    frame = _frame()
    png = render_cryptocove_spot_chart(
        frame, _candidate(frame, "RECTANGLE_BULLISH"), confirmed=False)
    with Image.open(BytesIO(png)) as image:
        assert image.size == (2304, 1296)
        assert image.mode in {"RGB", "RGBA"}
        assert image.mode != "P"


def test_logo_pipeline_feeds_matplotlib_a_prescaled_high_res_mark():
    """Owner 2026-12-02 «کیفیت لوگو باید درست بشه و بالا بره»: the header mark is
    Lanczos-downscaled ONCE in PIL to its real pixel box (master asset, not the
    lossy @4x crop) and matplotlib only places it — so the gold ridges stop
    turning to mush at 97 px."""
    import analysis.spot_pattern_engine as engine

    engine._spot_logo_image.cache_clear()
    mark = engine._spot_logo_image()
    height, width = int(mark.shape[0]), int(mark.shape[1])
    assert width >= 96 and height >= 96, (width, height)      # bigger than before
    assert width <= engine.SPOT_HEADER_LOGO_MAX_PX
    assert height <= engine.SPOT_HEADER_LOGO_MAX_PX
    # a pristine pre-scaled bitmap carries high-frequency detail; a soft one does not
    grey = np.asarray(mark[..., :3], dtype=float) @ np.array([0.299, 0.587, 0.114])
    # mpimg hands matplotlib floats in 0..1; a soft mark averages well under 0.005
    assert float(np.abs(np.diff(grey, axis=1)).mean()) > 0.02

    frame = _frame()
    png = engine.render_cryptocove_spot_chart(
        frame, _candidate(frame, "RECTANGLE_BULLISH"), confirmed=False)
    assert len(png) > 1_000


def test_the_credit_block_keeps_its_two_centimetre_inset():
    from analysis.spot_pattern_engine import (
        SPOT_HEADER_LOGO_WIDTH, SPOT_HEADER_RIGHT, SPOT_HEADER_TEXT_GAP,
        _spot_header_credit_positions,
    )

    logo_left, brand_right = _spot_header_credit_positions(16.0)
    assert abs((logo_left + SPOT_HEADER_LOGO_WIDTH) - SPOT_HEADER_RIGHT) < 1e-12
    assert brand_right < logo_left - SPOT_HEADER_TEXT_GAP / 2.0
    assert 0.90 < SPOT_HEADER_RIGHT < 0.95
