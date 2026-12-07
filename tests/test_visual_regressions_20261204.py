"""Focused production-raster proofs for regressions reported 2026-12-04."""
from __future__ import annotations

import inspect
import math

import numpy as np


def test_spot_watermark_uses_native_raster_not_small_header_bitmap():
    import analysis.spot_pattern_engine as S

    native = S._spot_watermark_image()
    header = S._spot_logo_image()
    assert native.shape[0] >= header.shape[0] * 8
    assert native.shape[1] >= header.shape[1] * 8

    source = inspect.getsource(S.render_cryptocove_spot_chart)
    watermark = source.split("# 4. Draw Official Viva Signals Watermark", 1)[1]
    watermark = watermark.split("# 5. Candlesticks", 1)[0]
    assert "_spot_watermark_image()" in watermark
    assert "mark_ax.imshow(_spot_logo_image()" not in watermark


def test_setup_header_logo_is_final_81px_opaque_rgb_with_no_canvas_resample(monkeypatch):
    import matplotlib.pyplot as plt
    import bot.messages_v7 as M

    monkeypatch.setenv("CHART_DPI", "144")
    requested = []

    def logo(height):
        requested.append(int(height))
        return np.full((int(height), 78, 3), 255, dtype=np.uint8)

    monkeypatch.setattr(M, "_setup_logo_image", logo)
    fig = plt.figure(figsize=(15, 8.5), dpi=100)
    try:
        assert M._add_author_credit(fig) is True
        assert requested == [M.SETUP_HEADER_LOGO_HEIGHT_PX] == [81]
        logo_axes = [axis for axis in fig.axes if axis.images]
        assert len(logo_axes) == 1
        axis = logo_axes[0]
        image = axis.images[0]
        assert image.get_array().shape == (81, 78, 3)
        assert image.get_alpha() is None
        assert image.get_interpolation() == "none"
        output_height = axis.get_position().height * 8.5 * 144
        output_width = axis.get_position().width * 15.0 * 144
        assert abs(output_height - 81.0) <= 0.01
        assert abs(output_width - 78.0) <= 0.01
        assert axis.get_frame_on() is False
        assert axis.patch.get_visible() is False
    finally:
        plt.close(fig)


def test_real_at4x_logo_raster_is_opaque_frameless_and_has_no_dark_border():
    import bot.messages_v7 as M

    M._setup_logo_image.cache_clear()
    mark = M._setup_logo_image(M.SETUP_HEADER_LOGO_HEIGHT_PX)
    try:
        # Width follows the approved @4x asset after its alpha-bounds crop;
        # no master-logo substitution is allowed to change the aspect ratio.
        from PIL import Image
        source = Image.open(M.CHART_LOGO_PATH).convert("RGBA")
        bounds = source.getchannel("A").getbbox()
        if bounds:
            source = source.crop(bounds)
        expected_width = round(source.width * M.SETUP_HEADER_LOGO_HEIGHT_PX
                               / source.height)
        assert mark.shape == (81, expected_width, 3)
        assert mark.dtype == np.uint8
        assert int(mark[0, 0].min()) >= 250
        nonwhite = np.any(mark < 248, axis=2)
        assert nonwhite.any()
        ys, xs = np.where(nonwhite)
        assert xs.min() <= 1 and xs.max() >= mark.shape[1] - 2
        assert ys.min() <= 1 and ys.max() >= mark.shape[0] - 2
        # Reject a continuous black/dark frame on every outer edge.
        dark = np.max(mark, axis=2) < 45
        for edge in (dark[0], dark[-1], dark[:, 0], dark[:, -1]):
            assert float(edge.mean()) < 0.08
    finally:
        M._setup_logo_image.cache_clear()


def test_production_equivalent_canvas_has_pixel_clearance_before_price_axis(monkeypatch):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.figure as mfig
    import pandas as pd
    from analysis.models import SignalCandidate
    import bot.messages_v7 as M

    monkeypatch.setenv("CHART_DPI", "144")
    n = 150
    rng = np.random.default_rng(17)
    px, rows = 82_000.0, []
    for i in range(n):
        drift = -0.0012 if i < 80 else 0.0015
        opened = px
        closed = max(1.0, opened * math.exp(drift + rng.normal(0, 0.002)))
        high = max(opened, closed) * (1.0 + abs(rng.normal(0, 0.001)))
        low = min(opened, closed) * (1.0 - abs(rng.normal(0, 0.001)))
        rows.append((opened, high, low, closed, 100.0))
        px = closed
    frame = pd.DataFrame(rows, columns=("open", "high", "low", "close", "volume"))
    frame.insert(0, "timestamp", pd.date_range("2026-10-01", periods=n, freq="4h"))
    lo = float(frame["low"].tail(60).min())
    hi = float(frame["high"].tail(60).max())
    entry = lo * 1.002
    targets = [entry + (hi * 1.06 - entry) * fraction
               for fraction in (1 / 3, 2 / 3, 1)]
    candidate = SignalCandidate(
        signal_id="visual-raster-clearance", symbol="BTCUSDT", style="PINWALL",
        setup_code="PINVAL", setup_name="PINVAL", strategy_fa="f",
        direction="LONG", score=8, status="CONFIRMED",
        entry_zone_bottom=lo, entry_zone_top=lo * 1.004,
        planned_entry=entry, sl=lo * 0.95, tp1=targets[0], tp2=targets[-1],
        rr_tp1=1.2, rr_tp2=2.0, bias="LONG", trigger_timeframe="4h",
        market={"asset_class": "CRYPTO", "venue": "BYBIT"},
        metadata={"market": "FUTURES", "engine": "SWING", "public_code": "VIS-R2",
                  "target_ladder": {"targets": targets, "weights": [60, 20, 20]}})

    measured = {}
    original = mfig.Figure.savefig

    def spy(fig, *args, **kwargs):
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        axis = [item for item in fig.axes if item.get_position().height > 0.30][0]
        axis_right_px = float(axis.get_window_extent(renderer).x1)
        live_px = float(axis.transData.transform((n - 1, entry))[0])
        box_right_x = M._setup_box_right_x(n, axis.get_xlim()[1])
        box_right_px = float(axis.transData.transform((box_right_x, entry))[0])
        bars_px = abs(float(axis.transData.transform((n, entry))[0]) - live_px)
        tool_labels = [text.get_window_extent(renderer)
                       for text in axis.texts
                       if str(text.get_text()).startswith("TP")]
        measured.update(axis_right_px=axis_right_px, live_px=live_px,
                        box_right_px=box_right_px, bars_px=bars_px,
                        tool_label_right_px=max((float(box.x1) for box in tool_labels),
                                                default=float("-inf")))
        return original(fig, *args, **kwargs)

    monkeypatch.setattr(mfig.Figure, "savefig", spy)
    png = M.generate_chart(frame, candidate, confirmed=True)
    assert isinstance(png, (bytes, bytearray)) and len(png) > 20_000
    assert measured["axis_right_px"] - measured["live_px"] \
        >= (M.SETUP_LIVE_AXIS_MIN_CANDLE_WIDTHS - 0.01) * measured["bars_px"]
    assert measured["box_right_px"] - measured["live_px"] \
        >= (M.SETUP_BOX_FUTURE_COLUMNS - 0.01) * measured["bars_px"]
    assert measured["axis_right_px"] - measured["box_right_px"] \
        >= (M.SETUP_BOX_AXIS_GUARD_COLUMNS - 0.01) * measured["bars_px"]
    assert measured["tool_label_right_px"] <= (measured["axis_right_px"]
                                                - 0.99 * measured["bars_px"])


def test_setup_future_space_upgrades_legacy_freezes_without_losing_left_edge():
    import bot.messages_v7 as M

    count = 120
    old_span, old_pad = 128, 8
    safe_pad = M._setup_future_space_bars(count, old_pad)
    safe_span = old_span + (safe_pad - old_pad)
    old_left = count + old_pad - old_span
    safe_left = count + safe_pad - safe_span
    assert safe_pad >= 18
    assert safe_left == old_left
    axis_right = count + safe_pad
    box_right = M._setup_box_right_x(count, axis_right)
    assert axis_right - (count - 1) >= 18
    assert box_right - (count - 1) == 16
    assert axis_right - box_right >= M.SETUP_BOX_AXIS_GUARD_COLUMNS


def test_box_terminus_is_independent_of_axis_right_and_preserves_real_guard():
    import bot.messages_v7 as M

    for count in (20, 60, 120, 300, 600):
        future = M._setup_future_space_bars(count)
        axis_right = float(count + future)
        box_right = M._setup_box_right_x(count, axis_right)
        live = float(count - 1)
        assert box_right - live == float(M.SETUP_BOX_FUTURE_COLUMNS)
        assert axis_right - box_right >= float(M.SETUP_BOX_AXIS_GUARD_COLUMNS)
        assert box_right < axis_right


def test_log_fit_projection_is_straight_in_display_space_at_terminus():
    """A log fit on a log-price canvas must be one straight screen-space edge."""
    import matplotlib.pyplot as plt
    from analysis.render_kit import line_xy

    fig, ax = plt.subplots(figsize=(8, 4), dpi=144)
    try:
        ax.set_yscale("log")
        ax.set_xlim(0.0, 140.0)
        ax.set_ylim(50.0, 500.0)
        line = {"log_fit": True, "log_slope": 0.003,
                "log_intercept": np.log10(80.0)}
        xs, ys = line_xy(line, 10.0, 136.0, steps=257)
        ax.plot(xs, ys)
        fig.canvas.draw()
        display = ax.transData.transform(np.column_stack([xs, ys]))
        start, end = display[0], display[-1]
        chord = end - start
        denom = float(np.hypot(chord[0], chord[1]))
        signed = ((display[:, 0] - start[0]) * chord[1]
                  - (display[:, 1] - start[1]) * chord[0]) / denom
        assert float(np.max(np.abs(signed))) < 0.05
        tail = display[-20:]
        steps = np.diff(tail, axis=0)
        cross = steps[:-1, 0] * steps[1:, 1] - steps[:-1, 1] * steps[1:, 0]
        assert float(np.max(np.abs(cross))) < 0.05
    finally:
        plt.close(fig)
