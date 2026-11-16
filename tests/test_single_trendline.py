"""Behavioral tests for the independent Single Trendline primitive."""
import math
from dataclasses import FrozenInstanceError

import pytest

from analysis.single_trendline import (
    TrendlinePivot,
    classify_direction,
    detect_single_trendline,
    evaluate_event,
    is_same_structure_new_id,
    stable_trendline_id,
    validate_no_body_cross,
)


def pivot(x, price, kind="PL", atr_log=0.01, timestamp=None):
    return TrendlinePivot(
        x=x,
        y_log=math.log(price),
        price=price,
        kind=kind,
        timestamp=timestamp or f"2026-01-{(x % 27) + 1:02d}T00:00:00Z",
        atr_log=atr_log,
    )


def rising_pivots():
    return [pivot(5, 100), pivot(20, 105), pivot(35, 110)]


def falling_pivots():
    return [pivot(5, 110, "PH"), pivot(20, 105, "PH"), pivot(35, 100, "PH")]


def test_three_independent_lows_create_confirmed_ascending_snapshot():
    snapshot = detect_single_trendline(rising_pivots(), "SPOT", "4h")
    assert snapshot is not None
    assert snapshot.direction == "ASCENDING"
    assert snapshot.state == "CONFIRMED"
    assert snapshot.touches == 3
    assert snapshot.anchors == tuple(rising_pivots())


def test_two_independent_pivots_are_provisional_not_confirmed():
    snapshot = detect_single_trendline(rising_pivots()[:2], "SPOT", "4h")
    assert snapshot is not None
    assert snapshot.state == "PROVISIONAL"
    assert snapshot.touches == 2


def test_adjacent_pivots_do_not_count_as_independent_touches():
    assert detect_single_trendline(
        [pivot(5, 100), pivot(7, 100.2)], "SPOT", "4h"
    ) is None


def test_weak_positive_slope_deadband_is_not_misclassified_as_descending():
    assert classify_direction(0.0017, 0.01) is None
    assert detect_single_trendline(
        [pivot(5, 100), pivot(20, math.exp(math.log(100) + 0.025))],
        "SPOT", "4h",
    ) is None


def test_descending_lows_are_rejected_as_invalid_support_geometry():
    assert detect_single_trendline(
        [pivot(5, 110), pivot(20, 105), pivot(35, 100)],
        "SPOT", "4h",
    ) is None


def test_ascending_highs_are_rejected_as_invalid_resistance_geometry():
    assert detect_single_trendline(
        [pivot(5, 100, "PH"), pivot(20, 105, "PH"), pivot(35, 110, "PH")],
        "SPOT", "4h",
    ) is None


def test_three_independent_highs_create_confirmed_descending_snapshot():
    snapshot = detect_single_trendline(falling_pivots(), "PERP", "1d")
    assert snapshot is not None
    assert snapshot.direction == "DESCENDING"
    assert snapshot.state == "CONFIRMED"


def test_horizontal_structure_is_static():
    snapshot = detect_single_trendline(
        [pivot(5, 100, "PH"), pivot(20, 100.02, "PH"), pivot(35, 99.99, "PH")],
        "SPOT", "4h",
    )
    assert snapshot is not None
    assert snapshot.direction == "STATIC"


def test_mixed_pivot_kinds_are_rejected():
    assert detect_single_trendline(
        [pivot(5, 100, "PL"), pivot(20, 105, "PH")], "SPOT", "4h"
    ) is None


def test_invalid_price_log_pair_is_rejected():
    bad = TrendlinePivot(20, math.log(105), 104, "PL", atr_log=0.01)
    assert detect_single_trendline([pivot(5, 100), bad], "SPOT", "4h") is None


def test_body_crossing_is_rejected_by_actual_boolean_result():
    anchors = [pivot(5, 100, "PH"), pivot(20, 100, "PH"), pivot(35, 100, "PH")]
    candles = [
        {"x": x, "open": 99.5, "close": 100.5, "high": 101, "low": 99}
        for x in range(5, 36)
    ]
    assert validate_no_body_cross(anchors, 0.0, math.log(100), candles, 0.01) is False


def test_bodies_clear_of_line_pass_body_cross_validation():
    anchors = [pivot(5, 100), pivot(20, 105), pivot(35, 110)]
    m = (math.log(110) - math.log(100)) / 30
    b = math.log(100) - m * 5
    candles = [
        {"x": x, "open": 130, "close": 131, "high": 132, "low": 129}
        for x in range(5, 36)
    ]
    assert validate_no_body_cross(anchors, m, b, candles, 0.01) is True


def test_ascending_touch_uses_price_unit_atr_from_snapshot():
    snapshot = detect_single_trendline(rising_pivots(), "SPOT", "4h")
    line = snapshot.price_at(40)
    candle = {"x": 40, "close": line + line * 0.001, "high": line + 5, "low": line - 5}
    assert evaluate_event(snapshot, candle) == "TOUCH"


def test_wick_excursion_without_close_confirmation_is_not_a_break():
    snapshot = detect_single_trendline(rising_pivots(), "SPOT", "4h")
    line = snapshot.price_at(40)
    candle = {
        "x": 40,
        "close": line + line * 0.001,
        "high": line + line * 0.20,
        "low": line - line * 0.20,
    }
    assert evaluate_event(snapshot, candle) != "BREAK"


def test_ascending_break_requires_close_beyond_atr_buffer():
    snapshot = detect_single_trendline(rising_pivots(), "SPOT", "4h")
    line = snapshot.price_at(40)
    atr_price = line * math.expm1(0.01)
    assert evaluate_event(snapshot, {"x": 40, "close": line - 0.5 * atr_price}) == "BREAK"


def test_descending_break_requires_close_above_resistance_buffer():
    snapshot = detect_single_trendline(falling_pivots(), "PERP", "4h")
    line = snapshot.price_at(40)
    atr_price = line * math.expm1(0.01)
    assert evaluate_event(snapshot, {"x": 40, "close": line + 0.5 * atr_price}) == "BREAK"


def test_missing_atr_fails_closed_instead_of_using_constant_price_value():
    anchors = [
        TrendlinePivot(5, math.log(100), 100, "PL"),
        TrendlinePivot(20, math.log(105), 105, "PL"),
    ]
    assert detect_single_trendline(anchors, "SPOT", "4h") is None


def test_market_and_timeframe_are_part_of_trendline_identity():
    anchors = rising_pivots()
    spot = detect_single_trendline(anchors, "SPOT", "4h")
    perp = detect_single_trendline(anchors, "PERP", "4h")
    daily = detect_single_trendline(anchors, "SPOT", "1d")
    assert len({spot.trendline_id, perp.trendline_id, daily.trendline_id}) == 3


def test_snapshot_geometry_is_immutable():
    snapshot = detect_single_trendline(rising_pivots(), "SPOT", "4h")
    with pytest.raises(FrozenInstanceError):
        snapshot.m = snapshot.m + 1


def test_new_independent_anchor_means_new_structure_not_same_id_refit():
    anchors = rising_pivots()
    snapshot = detect_single_trendline(anchors, "SPOT", "4h")
    extended = anchors + [pivot(50, 115)]
    assert is_same_structure_new_id(snapshot, extended) is True
    assert stable_trendline_id(
        snapshot.direction, "SPOT", "4h", extended
    ) != snapshot.trendline_id


def test_market_and_timeframe_inputs_are_validated():
    assert detect_single_trendline(rising_pivots(), "MARGIN", "4h") is None
    assert detect_single_trendline(rising_pivots(), "SPOT", "") is None

def test_direction_classification_requires_real_positive_atr():
    assert classify_direction(0.01, 0) is None
    assert classify_direction(float("nan"), 0.01) is None


def test_supplied_but_unusable_candle_sample_fails_closed():
    anchors = rising_pivots()
    assert validate_no_body_cross(anchors, 0.003, 4.59, [{"x": "bad"}], 0.01) is False
