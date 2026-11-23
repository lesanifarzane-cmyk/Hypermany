"""2026-10-28 pattern-geometry calibration contract.

These regressions lock the user's rules:
* exactly fourteen canonical two-edge pattern geometries;
* geometry, not trade/entry direction, owns the slug;
* one detached principal geometry owns one alert for its whole lifecycle;
* an explicit pivot lineage is never absorbed/quieted by a nearby old lineage;
* PINWALL can associate one strong native pattern—or one real 3-contact
  direction-consistent trendline—that the pin actually touches;
* TLBREAK presentation may prefer a complete stronger shape without changing
  its trade detector; standard wicks remain exact anchors;
* bearish Spot alerts are first-close events and render a downward target.
"""
from __future__ import annotations

import copy
import os
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


EXPECTED_14 = (
    "WEDGE_FALLING",
    "WEDGE_RISING",
    "TRIANGLE_SYMMETRICAL",
    "TRIANGLE_ASCENDING",
    "TRIANGLE_DESCENDING",
    "CHANNEL_ASCENDING",
    "CHANNEL_DESCENDING",
    "CHANNEL_FLAT",
    "RECTANGLE",
    "FLAG_BULL",
    "FLAG_BEAR",
    "PENNANT_BULL",
    "PENNANT_BEAR",
    "BROADENING",
)


def _line(side: str, slope: float, intercept: float, *, x0: int = 0,
          x1: int = 40, touches: int = 3) -> dict:
    pts = [
        {"ts": (pd.Timestamp("2026-01-01") + pd.Timedelta(hours=i)).isoformat(),
         "index": i, "price": float(intercept + slope * i)}
        for i in np.linspace(x0, x1, touches, dtype=int)
    ]
    return {
        "side": side, "slope": float(slope), "intercept": float(intercept),
        "x0": x0, "x1": x1, "points": pts,
    }


def _shape(slug: str, *, pid: str | None = None, touches: int = 3,
           child: bool = False) -> dict:
    return {
        "type": slug,
        "law_slug": slug,
        "pid": pid or f"pid-{slug}",
        "near_break": True,
        "law_valid": True,
        "child": child,
        "lines": [
            _line("HIGH", -0.10, 110.0, touches=touches),
            _line("LOW", 0.06, 90.0, touches=touches),
        ],
    }


def test_registry_is_exactly_the_canonical_fourteen():
    from analysis.pattern_law import CANONICAL_PATTERN_SLUGS, canonical_pattern_slug, pattern_is_live

    assert tuple(CANONICAL_PATTERN_SLUGS) == EXPECTED_14
    assert {k for k in EXPECTED_14 if pattern_is_live(k)} == set(EXPECTED_14)
    assert sum(pattern_is_live(k) for k in (EXPECTED_14 + ("RANGE", "TRIANGLE", "TRENDLINE", "NONE"))) == 14
    assert canonical_pattern_slug("RANGE") == "RECTANGLE"
    assert canonical_pattern_slug("TRIANGLE") is None
    assert not pattern_is_live("RANGE")
    assert not pattern_is_live("TRIANGLE")


def _metrics(**kw):
    base = {
        "ok": True, "common": True, "span": 40,
        "rel_u": -0.10, "rel_l": 0.10,
        "conv_ratio": 0.65, "conv_rel": 0.65, "expand_ratio": 0.65,
        "width_then": 20.0, "width_mid": 14.0, "width_now": 10.0,
        "height_rel": 0.20, "touches_u": 3, "touches_l": 3,
        "apex": 70.0, "tail_u": -0.10, "tail_l": 0.10,
        "pole_rel": 0.0, "pole_atr": 0.0, "entry_side": "ANY",
    }
    base.update(kw)
    return base


@pytest.mark.parametrize(
    "slug,metrics",
    [
        ("WEDGE_FALLING", _metrics(rel_u=-0.16, rel_l=-0.07, tail_u=-0.16, tail_l=-0.07)),
        ("WEDGE_RISING", _metrics(rel_u=0.07, rel_l=0.16, tail_u=0.07, tail_l=0.16,
                                  entry_side="ABOVE")),
        ("TRIANGLE_SYMMETRICAL", _metrics(rel_u=-0.12, rel_l=0.12,
                                           tail_u=-0.12, tail_l=0.12)),
        ("TRIANGLE_ASCENDING", _metrics(rel_u=0.0, rel_l=0.13,
                                         tail_u=0.0, tail_l=0.13)),
        ("TRIANGLE_DESCENDING", _metrics(rel_u=-0.13, rel_l=0.0,
                                          tail_u=-0.13, tail_l=0.0)),
        ("CHANNEL_ASCENDING", _metrics(rel_u=0.12, rel_l=0.11,
                                        conv_ratio=1.0, conv_rel=1.0, expand_ratio=1.0,
                                        width_mid=20.0, width_now=20.0,
                                        tail_u=0.12, tail_l=0.11)),
        ("CHANNEL_DESCENDING", _metrics(rel_u=-0.12, rel_l=-0.11,
                                         conv_ratio=1.0, conv_rel=1.0, expand_ratio=1.0,
                                         width_mid=20.0, width_now=20.0,
                                         tail_u=-0.12, tail_l=-0.11)),
        ("CHANNEL_FLAT", _metrics(rel_u=0.0, rel_l=0.0,
                                   conv_ratio=1.0, conv_rel=1.0, expand_ratio=1.0,
                                   width_mid=20.0, width_now=20.0,
                                   height_rel=0.02, touches_u=1, touches_l=1,
                                   tail_u=0.0, tail_l=0.0)),
        ("RECTANGLE", _metrics(rel_u=0.0, rel_l=0.0,
                                conv_ratio=1.0, conv_rel=1.0, expand_ratio=1.0,
                                width_mid=20.0, width_now=20.0,
                                height_rel=0.02, tail_u=0.0, tail_l=0.0)),
        ("FLAG_BULL", _metrics(span=18, rel_u=-0.025, rel_l=-0.020,
                                conv_ratio=0.98, conv_rel=0.98, expand_ratio=0.98,
                                width_mid=9.9, width_now=9.8, height_rel=0.025,
                                pole_rel=0.12, pole_atr=2.0,
                                tail_u=-0.025, tail_l=-0.020)),
        ("FLAG_BEAR", _metrics(span=18, rel_u=0.020, rel_l=0.025,
                                conv_ratio=0.98, conv_rel=0.98, expand_ratio=0.98,
                                width_mid=9.9, width_now=9.8, height_rel=0.025,
                                pole_rel=-0.12, pole_atr=2.0,
                                tail_u=0.020, tail_l=0.025)),
        ("PENNANT_BULL", _metrics(span=18, rel_u=-0.04, rel_l=0.03,
                                   conv_ratio=0.78, conv_rel=0.78, expand_ratio=0.78,
                                   width_mid=8.5, width_now=7.8, height_rel=0.025,
                                   pole_rel=0.12, pole_atr=2.0,
                                   tail_u=-0.04, tail_l=0.03)),
        ("PENNANT_BEAR", _metrics(span=18, rel_u=-0.03, rel_l=0.04,
                                   conv_ratio=0.78, conv_rel=0.78, expand_ratio=0.78,
                                   width_mid=8.5, width_now=7.8, height_rel=0.025,
                                   pole_rel=-0.12, pole_atr=2.0,
                                   tail_u=-0.03, tail_l=0.04)),
        ("BROADENING", _metrics(rel_u=0.12, rel_l=-0.11,
                                 conv_ratio=1.35, conv_rel=1.35, expand_ratio=1.35,
                                 width_mid=23.0, width_now=27.0,
                                 tail_u=0.12, tail_l=-0.11)),
    ],
)
def test_each_canonical_geometry_has_one_deterministic_classifier_slug(slug, metrics):
    from analysis.pattern_law import classify_pair
    assert classify_pair(metrics, {}) == slug


def test_entry_side_never_renames_rising_geometry():
    from analysis.pattern_law import classify_pair
    base = _metrics(rel_u=0.07, rel_l=0.16, tail_u=0.07, tail_l=0.16)
    assert classify_pair({**base, "entry_side": "BELOW"}, {}) == "WEDGE_RISING"
    assert classify_pair({**base, "entry_side": "ABOVE"}, {}) == "WEDGE_RISING"


@pytest.mark.parametrize("slug", EXPECTED_14)
def test_principal_geometry_renders_exactly_one_detached_pattern_for_every_slug(slug):
    from analysis.principal_geometry import lock_principal_geometry

    src = _shape(slug)
    before = copy.deepcopy(src)
    md = {"render_patterns": [src], "pattern_law_all": [src]}
    selected = lock_principal_geometry(md, owner="TEST_DETECTOR")

    assert selected["type"] == slug
    assert len(md["render_patterns"]) == 1
    assert md["render_patterns"][0]["type"] == slug
    assert md["owned_pattern"]["geometry_owner"] == "TEST_DETECTOR"
    assert md["principal_geometry_locked"] is True
    assert src == before
    assert md["owned_pattern"] is not src
    md["owned_pattern"]["lines"][0]["points"][0]["price"] = -1
    assert src["lines"][0]["points"][0]["price"] != -1


def test_owned_pattern_beats_cited_refits_and_far_major_context():
    from analysis.principal_geometry import lock_principal_geometry

    owner = _shape("TRIANGLE_DESCENDING", pid="owner")
    md = {
        "owned_pattern": owner,
        "selected_pattern_pid": "owner",
        "pattern_type": "WEDGE_RISING",
        "render_patterns": [_shape("WEDGE_RISING", pid="refit"),
                            _shape("CHANNEL_ASCENDING", pid="far")],
    }
    got = lock_principal_geometry(md, owner="TECHCLASSIC_DETECTOR")
    assert got["pid"] == "owner"
    assert [p["pid"] for p in md["render_patterns"]] == ["owner"]


def test_tlbreak_downstream_selector_prefers_complete_strong_pattern_to_two_pivot_line():
    from analysis.principal_geometry import choose_tlbreak_render_pattern

    local = {
        "type": "TRENDLINE", "law_slug": "NONE", "pid": "local-two",
        "lines": [_line("HIGH", -0.2, 120, x0=32, x1=40, touches=2)],
    }
    complete = _shape("WEDGE_FALLING", pid="strong", touches=3)
    for line in complete["lines"]:
        evidence = list(line["points"])
        line["points"] = [evidence[0], evidence[-1]]
        line["touch_evidence"] = evidence
        line["touch_count"] = len(evidence)
        line["exact_anchor_pair"] = True
        line["validated_edge"] = True
    got = choose_tlbreak_render_pattern([local, complete], baseline=local)
    assert got["pid"] == "strong"
    assert len(got["lines"]) == 2


def test_tlbreak_selector_refuses_ambiguous_legacy_multi_touch_points():
    from analysis.principal_geometry import choose_tlbreak_render_pattern

    baseline = {"type": "TRENDLINE", "pid": "detector-line",
                "lines": [_line("HIGH", -0.2, 120, touches=2)]}
    ambiguous = _shape("TRIANGLE_ASCENDING", pid="legacy", touches=4)
    # No defining-pair identity / exact equation flags: selecting two of four
    # tolerance touches would be renderer-side invention.
    got = choose_tlbreak_render_pattern([ambiguous], baseline=baseline)
    assert got["pid"] == "detector-line"


def _cand(lineage: str, *, signal_id: str = "c", zone: float = 100.0):
    from analysis.models import SignalCandidate
    return SignalCandidate(
        signal_id=signal_id, symbol="XLMUSDT", style="DAYTRADE",
        setup_code="TECHCLASSIC", setup_name="tc", strategy_fa="tc",
        direction="LONG", score=8, status="EDUCATIONAL",
        entry_zone_bottom=zone - 0.1, entry_zone_top=zone + 0.1,
        planned_entry=zone, sl=99, tp1=101, tp2=102, rr_tp1=1, rr_tp2=2,
        bias="BULLISH", trigger_timeframe="15m",
        metadata={"alert_lineage_key": lineage, "zone_kind": "TRIANGLE", "atr": 1.0},
    )


def test_distinct_explicit_pivot_lineages_never_absorb_in_same_zone():
    from database.candidate_store import same_alert_lineage

    old = _cand("pivots-A", signal_id="old")
    new = _cand("pivots-B", signal_id="new", zone=100.01)
    same = _cand("pivots-A", signal_id="same", zone=100.01)
    assert not same_alert_lineage(old, new)
    assert same_alert_lineage(old, same)


def test_standard_wicks_are_exact_pivots_and_only_extreme_wicks_use_body():
    from analysis.indicators import pivots

    n = 41
    x = np.arange(n)
    base = 100 + 0.05 * x
    df = pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=n, freq="15min"),
        "open": base, "close": base + 0.10,
        "high": base + 0.35, "low": base - 0.35,
    })
    # Standard pivot wick: exact high must remain the anchor.
    df.loc[12, ["open", "close", "high", "low"]] = [101.2, 101.4, 102.0, 101.0]
    # Abnormal liquidation wick: body top must replace it.
    df.loc[28, ["open", "close", "high", "low"]] = [101.0, 101.2, 108.0, 100.8]

    highs, _ = pivots(df, 2, 2, wick_noise_filter=True, wick_policy="hybrid")
    by_i = {p["index"]: p for p in highs}
    assert by_i[12]["anchor"] == "wick"
    assert by_i[12]["price"] == pytest.approx(102.0)
    assert by_i[28]["anchor"] == "body"
    assert by_i[28]["price"] == pytest.approx(101.2)


def _pin_frame() -> pd.DataFrame:
    n = 60
    close = np.full(n, 100.0)
    df = pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=n, freq="1h"),
        "open": close - 0.05, "close": close + 0.05,
        "high": close + 0.45, "low": close - 0.45,
        "volume": np.full(n, 1000.0),
    })
    return df


def test_pin_association_accepts_one_strong_native_pattern_touching_the_pin(monkeypatch):
    from analysis.pinval import associate_pin_pattern

    df = _pin_frame()
    pat = _shape("CHANNEL_ASCENDING", pid="pin-native")
    # Put the lower edge exactly on the bullish pin's low at bar 40.
    pat["lines"][1] = _line("LOW", 0.0, 99.55, x0=10, x1=50, touches=3)
    pat["lines"][0] = _line("HIGH", 0.0, 101.5, x0=10, x1=50, touches=3)
    monkeypatch.setattr("analysis.render_kit.detect_patterns", lambda *a, **k: [pat])

    got = associate_pin_pattern(df, pin_index=40, direction="LONG", pin_low=99.55,
                                pin_high=100.45, atr_value=1.0)
    assert got["pid"] == "pin-native"
    assert got["geometry_owner"] == "PINVAL_NATIVE_ASSOCIATION"


def test_pin_association_rejects_weak_two_by_two_stub_at_the_pin(monkeypatch):
    from analysis.pinval import associate_pin_pattern

    df = _pin_frame()
    weak = _shape("TRIANGLE_ASCENDING", pid="weak-2x2")
    weak["lines"][1] = _line("LOW", 0.0, 99.55, x0=28, x1=40, touches=2)
    weak["lines"][0] = _line("HIGH", 0.0, 101.5, x0=28, x1=40, touches=2)
    monkeypatch.setattr("analysis.render_kit.detect_patterns", lambda *a, **k: [weak])

    assert associate_pin_pattern(
        df, pin_index=40, direction="LONG", pin_low=99.55,
        pin_high=100.45, atr_value=1.0,
    ) is None


def test_pin_association_rejects_unrelated_pattern_even_if_named_and_valid(monkeypatch):
    from analysis.pinval import associate_pin_pattern

    df = _pin_frame()
    far = _shape("WEDGE_FALLING", pid="far")
    far["lines"] = [_line("HIGH", 0.0, 120.0), _line("LOW", 0.0, 115.0)]
    monkeypatch.setattr("analysis.render_kit.detect_patterns", lambda *a, **k: [far])
    assert associate_pin_pattern(df, pin_index=40, direction="LONG", pin_low=99.55,
                                 pin_high=100.45, atr_value=1.0) is None


def test_spot_break_down_requires_first_close_and_builds_short_display_candidate():
    from analysis.spot_engine import _stage_for_pattern, build_spot_alert_candidate

    n = 30
    df = pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=n, freq="4h"),
        "open": np.full(n, 100.0), "high": np.full(n, 100.5),
        "low": np.full(n, 99.0), "close": np.full(n, 100.0),
        "volume": np.full(n, 1000.0),
    })
    pat = _shape("RECTANGLE")
    pat["shape"] = "parallel"
    pat["lines"] = [_line("HIGH", 0.0, 105.0), _line("LOW", 0.0, 99.5)]
    # First close below: prior close was inside.
    df.loc[n - 1, ["open", "high", "low", "close"]] = [100.0, 100.1, 98.8, 99.0]
    hit = _stage_for_pattern(pat, df, atr=1.0, n=n - 1)
    assert hit and hit["stage"] == "BREAK_DOWN"
    # A second close below is not another break event.
    df.loc[n - 2, "close"] = 99.0
    assert _stage_for_pattern(pat, df, atr=1.0, n=n - 1) is None

    item = {
        "stage": "BREAK_DOWN", "side": "LOW", "symbol": "ETHUSDT", "tf": "4h",
        "pattern": "RECTANGLE", "pattern_fa": "مستطیل", "rule_fa": "rule",
        "close": 99.0, "edge": 99.5, "atr": 1.0, "box_target": 94.0,
        "pattern_commands": [pat], "bar_ts": str(df["timestamp"].iloc[-1]),
    }
    cand = build_spot_alert_candidate(item)
    assert cand.direction == "SHORT"
    assert cand.sl > cand.planned_entry
    assert cand.metadata["spot_box_target"] < cand.planned_entry


def test_albrox_trend_style_is_slightly_darker_and_thicker_than_default():
    from bot.messages_v7 import _setup_pattern_line_style

    default = _setup_pattern_line_style("PINVAL", "HIGH", "#F23645")
    albrox = _setup_pattern_line_style("ALBROX", "HIGH", "#F23645")
    assert albrox[1] > default[1]
    # Red-channel luminance proxy: darker means lower sum of RGB channels.
    rgb = lambda h: sum(int(h[i:i + 2], 16) for i in (1, 3, 5))
    assert rgb(albrox[0]) < rgb(default[0])


def test_chart_renderer_uses_a_detached_candidate_clone(monkeypatch):
    """Even an early render exit may not mutate the caller's geometry/metadata."""
    import bot.messages_v7 as M

    cand = _cand("immutable", signal_id="immutable-render")
    pat = _shape("TRIANGLE_ASCENDING")
    cand.metadata.update({"owned_pattern": pat, "render_patterns": [pat],
                          "principal_geometry_locked": True})
    before = cand.to_dict()
    df = _pin_frame()

    # Stop after cloning, before matplotlib: _frame_with_live_candle observes the
    # render candidate and deliberately mutates its metadata. The caller must stay pure.
    def _probe(frame, render_candidate):
        render_candidate.metadata["render_probe_mutation"] = True
        raise RuntimeError("probe after detached clone")

    monkeypatch.setattr(M, "_frame_with_live_candle", _probe)
    with pytest.raises(RuntimeError):
        M.generate_chart(df, cand)
    assert cand.to_dict() == before
