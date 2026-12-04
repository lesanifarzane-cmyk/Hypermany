"""Focused proofs for the four production regressions reported 2026-12-04."""
from __future__ import annotations

import inspect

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


def test_setup_header_logo_is_prepared_at_export_dpi_with_full_alpha(monkeypatch):
    import matplotlib.pyplot as plt
    import bot.messages_v7 as M

    monkeypatch.setenv("CHART_DPI", "144")
    requested = []

    def logo(height):
        requested.append(int(height))
        # A realistic near-square transparent mark is sufficient to inspect the
        # actual axes/image contract without modifying the approved asset.
        out = np.ones((int(height), max(1, int(round(height * 0.96))), 4), dtype=float)
        out[..., 3] = 1.0
        return out

    monkeypatch.setattr(M, "_setup_logo_image", logo)
    fig = plt.figure(figsize=(15, 8.5), dpi=100)
    try:
        assert M._add_author_credit(fig) is True
        expected_height = int(round(0.058 * 8.5 * 144))
        assert requested == [expected_height]
        logo_axes = [axis for axis in fig.axes if axis.images]
        assert len(logo_axes) == 1
        image = logo_axes[0].images[0]
        assert image.get_alpha() == 1.0
        output_height = logo_axes[0].get_position().height * 8.5 * 144
        assert abs(output_height - expected_height) <= 0.51
        # Regression fact: preparing from fig.dpi would have produced 49 px and
        # forced the 144-DPI encoder to enlarge it, recreating the dark halo.
        assert expected_height > int(round(0.058 * 8.5 * fig.dpi))
    finally:
        plt.close(fig)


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
    assert (count + safe_pad) - (count - 1) >= 18
    assert safe_pad - M.SETUP_BOX_AXIS_GUARD_COLUMNS >= 16
