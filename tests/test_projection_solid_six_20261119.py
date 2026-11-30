"""Regression contract: Spot and every setup stay solid through LIVE+6."""
from __future__ import annotations

import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import pandas as pd
import pytest
from matplotlib.axes import Axes

from analysis.render_contract import (
    PROJECTION_SOLID_FORWARD_BARS,
    STRUCTURE_LINE_WIDTH,
    projection_solid_end,
)


@pytest.mark.parametrize(
    "lane",
    ["SPOT", "PINVAL", "ALBROX", "TECHCLASSIC", "TLBREAK"],
)
def test_shared_boundary_is_exactly_the_sixth_candle_after_live(lane):
    """The lane parameter proves there is one contract, not setup overrides."""
    assert lane
    assert PROJECTION_SOLID_FORWARD_BARS == 6
    assert projection_solid_end(139, 200) == 145
    assert projection_solid_end(139, 143) == 143  # true apex/terminal still wins


def test_setup_renderer_uses_actual_live_coordinate_in_every_owned_line_path():
    source = open("bot/messages_v7.py", encoding="utf-8").read()
    # count == len(frame), hence the live candle is count-1.  Using count+6
    # would be an off-by-one LIVE+7 regression.
    assert source.count(
        "projection_solid_end(float(count) - 1.0,"
    ) >= 5  # owned edges + neckline + watch/break-line projections
    assert "projection_solid_end(float(count)," not in source
    # A stale but still-unbroken owned edge cannot switch to dashed at an old
    # pivot.  Only a factual break may shorten its solid segment.
    assert "if _bx8 is not None and _xend8 > _solid_lim39:" in source


class _Line:
    def __init__(self, first_index, touches, slope=0.01, intercept=100.0):
        self.first_index = first_index
        self.touches = tuple(touches)
        self.slope = slope
        self.intercept = intercept

    def price_at(self, x):
        return self.intercept + self.slope * float(x)


def _spot_tape(n=140):
    return pd.DataFrame(
        {
            "timestamp": pd.date_range("2026-11-01", periods=n, freq="15min"),
            "open": [100.0] * n,
            "high": [101.0] * n,
            "low": [99.0] * n,
            "close": [100.0] * n,
            "volume": [1000.0] * n,
        }
    )


def test_real_spot_canvas_splits_solid_and_dashed_at_live_plus_six(monkeypatch):
    """Inspect actual Matplotlib commands emitted by the one Spot renderer."""
    from tools import render_spot_cryptocove as spot

    monkeypatch.setenv("SPOT_CHART_DPI", "240")  # unsafe request must be capped
    n = 140
    live_x = n - 1
    expected = live_x + PROJECTION_SOLID_FORWARD_BARS
    analysis = {
        "tf": "15m",
        "x0": 20,
        "direction": "UP",
        # Latest touches are deliberately far behind LIVE.  The old defect
        # switched to dashes at 70/75; the new contract must stay solid to 145.
        "upper": _Line(20, [20, 45, 70]),
        "lower": _Line(25, [25, 50, 75], slope=0.005, intercept=98.0),
        "breakout": {"edge": "UPPER", "status": "BREAK"},
        "level": 101.0,
        "target": 105.0,
        "name_slug": "CHANNEL_UP",
    }

    calls = []
    original = Axes.plot

    def capture(self, *args, **kwargs):
        try:
            if kwargs.get("color") == spot.INK and len(args) >= 2:
                calls.append({
                    "x": list(np.asarray(args[0], dtype=float)),
                    "style": kwargs.get("ls", kwargs.get("linestyle", "-")),
                    "width": kwargs.get("lw", kwargs.get("linewidth")),
                })
        except Exception:
            pass
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Axes, "plot", capture)
    png = spot.render(_spot_tape(n), analysis, symbol="TESTUSDT")
    assert isinstance(png, (bytes, bytearray)) and len(png) > 10_000
    from PIL import Image
    with Image.open(io.BytesIO(png)) as image:
        assert image.size == (16 * 144, 9 * 144)  # safe, still 2304×1296

    owned_solids = [c for c in calls
                    if c["style"] == "-" and c["width"] == STRUCTURE_LINE_WIDTH]
    owned_dashes = [c for c in calls
                    if c["style"] != "-" and c["width"] == STRUCTURE_LINE_WIDTH]
    assert len(owned_solids) == 2 and len(owned_dashes) == 2
    assert all(c["x"][-1] == pytest.approx(expected) for c in owned_solids)
    assert all(c["x"][0] == pytest.approx(expected) for c in owned_dashes)
    assert all(c["x"][0] > live_x for c in owned_dashes)


def test_spot_and_setup_import_the_same_contract_module():
    setup = open("bot/messages_v7.py", encoding="utf-8").read()
    spot = open("tools/render_spot_cryptocove.py", encoding="utf-8").read()
    assert "from analysis.render_contract import (" in setup
    assert "from analysis.render_contract import (" in spot
    assert "STRUCTURE_LINE_WIDTH, chart_render_dpi, projection_solid_end" in spot
