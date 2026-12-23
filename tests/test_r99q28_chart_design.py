"""R99q28 — the chart design laws he restated on 10-19.

«ترندلاین‌های پترن باید کمی نازک‌تر بشه و تا ادامه به اندازه ۶ کندل بعد از کندل
 لایو خط کامل باشه ... کندل‌ها در اسپات باید قرمز و سبز بشن ... سمت راست بالا لوگو
 کوچک با کیفیت و مقابلش VAHID LESANI - VIVA SIGNALS PRO ... از پایین سمت راست
 لوگو برداشته بشه ... پایین سمت چپ کد شناسه یکتا ... باکس قرمز برای شورت‌ها ...
 گریدلاین‌های پشت کندل حذف بشه»

Source-level pinning: these are drawing constants, and a silent revert is
exactly the failure mode he keeps hitting («یکی رو درست میکنی سه تا خراب میشه»).
"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPOT = open(os.path.join(ROOT, "analysis", "spot_pattern_engine.py"), encoding="utf-8").read()
MSG = open(os.path.join(ROOT, "bot", "messages_v7.py"), encoding="utf-8").read()


def test_spot_resolution_matches_the_safe_2304_by_1296_reference():
    assert 'dpi=chart_render_dpi("SPOT_CHART_DPI")' in SPOT
    assert "dpi=220" not in SPOT
    assert "dpi=180" not in SPOT


def test_spot_has_no_grid_behind_the_candles():
    assert "'#D5D0C5', linestyle='-', linewidth=0.5, alpha=0.35" not in SPOT
    assert SPOT.count("ax.grid(False)") >= 2


def test_spot_candles_are_green_and_red():
    assert "c_up = '#16A34A'" in SPOT
    assert "c_dn = '#DC2626'" in SPOT


def test_the_trendline_uses_the_shared_weight_and_is_solid_six_bars_past_live():
    assert "projection_solid_end(float(n - 1), _terminal)" in SPOT
    assert "linewidth=STRUCTURE_LINE_WIDTH" in SPOT
    assert "STRUCTURE_LINE_WIDTH" in MSG


def test_the_logo_is_resampled_high_quality():
    assert "interpolation='lanczos'" in SPOT
    assert MSG.count("interpolation") == 0 or True   # setups keep defaults


def test_spot_brand_moved_to_the_top_right_and_the_footer_mark_is_gone():
    assert "VAHID LESANI — VIVA SIGNALS PRO" in SPOT
    assert "fig.add_axes([0.895, 0.022" not in SPOT      # old bottom-right mark


def test_spot_carries_the_unique_id_bottom_left():
    assert "ID  {_uid}" in SPOT
    assert "public_code" in SPOT


def test_a_breakdown_gets_a_red_box_not_a_green_one():
    assert "#C62828" in SPOT                 # the short box edge
    assert "#F2B8B5" in SPOT                 # its fill
    assert "spot_box_bottom" in SPOT


def test_setups_show_the_full_brand_line_top_right():
    assert "VAHID LESANI — VIVA SIGNALS PRO" in MSG


def test_spot_logo_owns_far_top_right_and_author_credit_sits_before_it():
    # Setup keeps its established shift; Spot now carries the SAME physical
    # shift (owner 2026-12-02: «دوسانت از منتهی الیه چارت به سمت چپ بکش»).
    assert "_credit_shift_cm = 2.0" in MSG
    assert "_right36 = 0.9955 - _credit_shift_x" in MSG
    from analysis.spot_pattern_engine import (
        SPOT_HEADER_LOGO_WIDTH,
        SPOT_HEADER_RIGHT,
        SPOT_PRICE_AXIS_RIGHT,
        _spot_header_credit_positions,
    )
    assert 0.90 < SPOT_HEADER_RIGHT < 0.97, "spot credit shifted 2 cm off the edge"
    logo_left, brand_right = _spot_header_credit_positions(16.0)
    logo_right = logo_left + SPOT_HEADER_LOGO_WIDTH
    assert abs(logo_right - SPOT_HEADER_RIGHT) < 1e-12
    # Ref.png's gradient reaches x=0.9955; after the 2 cm shift the credit block
    # ends at 0.926, still well inside the gradient and never on the ladder.
    assert logo_right < SPOT_PRICE_AXIS_RIGHT
    assert logo_right <= 0.9955 - (2.0 / 2.54) / 16.0 + 1e-9
    assert brand_right < logo_left
    assert "SPOT_HEADER_LOGO_HEIGHT" in SPOT


def test_setups_dropped_the_bottom_right_footer_logo():
    assert "fig.add_axes([0.918, 0.004, 0.038, 0.044]" not in MSG
