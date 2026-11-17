"""Approved pattern inventory and strict boundary-contact regression tests."""
from analysis.pattern_law import classify_pair


def _metrics(**overrides):
    base = {
        "ok": True, "common": True, "span": 20, "rel_u": 0.0001,
        "rel_l": 0.0001, "conv_ratio": 1.0, "conv_rel": 1.0,
        "expand_ratio": 1.0, "height_rel": 0.01, "apex": None,
        "width_then": 10.0, "width_mid": 10.0, "width_now": 10.0,
        "band_rel_then": 0.01, "band_rel_now": 0.01,
        "touches_u": 3, "touches_l": 3, "entry_side": "ANY",
        "tail_u": 0.0, "tail_l": 0.0, "pole_rel": 0.0, "pole_atr": 0.0,
        "parallel_z": 0.0, "width_drift_z": 0.0,
        "horizontal_z_u": 0.0, "horizontal_z_l": 0.0,
    }
    base.update(overrides)
    return base


def test_rectangular_flag_is_classified_as_rectangle_not_flag():
    m = _metrics(touches_u=2, touches_l=2, pole_rel=0.10, pole_atr=2.0)
    assert classify_pair(m, {}) == "RECTANGLE"


def test_converging_pennant_is_excluded():
    m = _metrics(rel_u=-0.02, rel_l=0.02, conv_ratio=0.80,
                 conv_rel=0.80, width_mid=8.0, height_rel=0.03,
                 pole_rel=0.10, pole_atr=2.0)
    assert classify_pair(m, {}) == "NONE"


def test_channel_requires_three_independent_touches_on_each_edge():
    m = _metrics(rel_u=0.02, rel_l=0.018, touches_u=2, touches_l=3)
    assert classify_pair(m, {}) == "NONE"


def test_valid_parallel_channel_with_three_touches_each_survives():
    m = _metrics(rel_u=0.02, rel_l=0.018, touches_u=3, touches_l=3)
    assert classify_pair(m, {}) == "CHANNEL_ASCENDING"


def test_three_touch_rectangular_flag_rejects_statistically_sloped_edge():
    m = _metrics(touches_u=3, touches_l=3, pole_rel=0.10, pole_atr=2.0,
                 horizontal_z_u=3.0, horizontal_z_l=0.5)
    assert classify_pair(m, {}) == "NONE"
