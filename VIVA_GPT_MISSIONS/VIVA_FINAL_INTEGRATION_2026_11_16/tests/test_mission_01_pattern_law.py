"""Mission 01 — Pattern Law 11 enforcement. Run: PYTHONPATH=/tmp/Zaramonad1 pytest VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/tests/test_mission_01_pattern_law.py -v"""
from analysis.pattern_law import PATTERN_LAW, pattern_is_live, normalize_pattern_slug, classify_pair

def test_deprecated_aliases_normalize():
    assert normalize_pattern_slug("WEDGE_EXPANDING_ASC") == "ASC_BROADENING"
    assert normalize_pattern_slug("WEDGE_EXPANDING_DESC") == "DESC_BROADENING"
    assert PATTERN_LAW["WEDGE_EXPANDING_ASC"]["canonical_slug"] == "ASC_BROADENING"

def test_broadening_same_direction():
    assert "ASC_BROADENING" in PATTERN_LAW
    assert PATTERN_LAW["ASC_BROADENING"]["need"]["rel_u"][0] > 0
    assert PATTERN_LAW["ASC_BROADENING"]["need"]["rel_l"][0] > 0
    assert PATTERN_LAW["DESC_BROADENING"]["need"]["rel_u"][1] < 0
    assert PATTERN_LAW["DESC_BROADENING"]["need"]["rel_l"][1] < 0

def test_live_is_exactly_11():
    live = [k for k in PATTERN_LAW if pattern_is_live(k)]
    assert len(live) == 11, f"live={live} len={len(live)}"
    assert not pattern_is_live("WEDGE_EXPANDING_ASC")
    assert not pattern_is_live("WEDGE_EXPANDING_DESC")
    assert not pattern_is_live("RANGE")
    assert not pattern_is_live("CHANNEL_HORIZONTAL")
    assert not pattern_is_live("RECTANGLE")

def test_rectangle_prior_trend_gate():
    m = {"ok":True,"touches_u":2,"touches_l":2,"flat_u":True,"flat_l":True,"ru":0.001,"rl":0.001,"conv_rel":0,"expand":1.0,"rel_u":0.001,"rel_l":0.001,"span":20,"conv_ratio":0,"expand_ratio":1.0}
    assert classify_pair(m, prior_trend={"direction":"UP"}) == "BULL_RECT"
    assert classify_pair(m, prior_trend={"direction":"DOWN"}) == "BEAR_RECT"
    assert classify_pair(m, prior_trend=None) == "RECTANGLE"

def test_broadening_rejects_opposite_sign():
    m = {"ok":True,"touches_u":2,"touches_l":2,"flat_u":False,"flat_l":False,"ru":0.005,"rl":-0.005,"conv_rel":0,"expand":1.5,"rel_u":0.005,"rel_l":-0.005,"span":20,"conv_ratio":-1.0,"expand_ratio":1.5,"height_rel":0.01,"common":True,"window":{"span":20,"ratio":0.9}}
    res = classify_pair(m)
    assert res != "ASC_BROADENING" and res != "DESC_BROADENING"

def test_legacy_aliases_resolve_to_live_canonical_patterns():
    aliases = {
        "FALLING_WEDGE": "WEDGE_FALLING",
        "RISING_WEDGE": "WEDGE_RISING",
        "ASC_TRIANGLE": "TRIANGLE_ASCENDING",
        "DESC_TRIANGLE": "TRIANGLE_DESCENDING",
        "SYM_TRIANGLE": "TRIANGLE_SYMMETRICAL",
        "ASC_CHANNEL": "CHANNEL_ASCENDING",
        "DESC_CHANNEL": "CHANNEL_DESCENDING",
    }
    for alias, canonical in aliases.items():
        assert normalize_pattern_slug(alias) == canonical
        assert pattern_is_live(alias) is True
