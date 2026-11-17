"""The approved geometry inventory has no generic triangle fallback."""
from analysis.pattern_law import classify_pair


def test_unmatched_two_edge_geometry_is_not_promoted_to_generic_triangle():
    m = {
        "ok": True, "common": True, "span": 30,
        "rel_u": 0.02, "rel_l": 0.0,
        "conv_ratio": 1.0, "conv_rel": 1.0, "expand_ratio": 1.0,
        "height_rel": 0.02, "apex": None,
        "width_then": 10.0, "width_mid": 10.0, "width_now": 10.0,
        "band_rel_then": 0.02, "band_rel_now": 0.02,
        "touches_u": 3, "touches_l": 3, "entry_side": "ANY",
        "tail_u": 0.0, "tail_l": 0.0, "pole_rel": 0.0, "pole_atr": 0.0,
    }
    assert classify_pair(m, {}) == "NONE"
