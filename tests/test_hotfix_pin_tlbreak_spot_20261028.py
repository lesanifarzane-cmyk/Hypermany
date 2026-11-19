"""Focused regressions for the 2026-10-28 PIN/TLBREAK/Spot hotfix."""
from __future__ import annotations

import copy
from types import SimpleNamespace

import pandas as pd


def _frame(n: int = 100, freq: str = "1h", close: float = 100.0):
    ts = pd.date_range("2026-10-20", periods=n, freq=freq)
    return pd.DataFrame({
        "timestamp": ts,
        "open": [close] * n,
        "high": [close + 1.0] * n,
        "low": [close - 1.0] * n,
        "close": [close] * n,
        "volume": [1000.0] * n,
    })


def test_tlbreak_serializes_detector_line_without_touching_trade_engine_fields():
    from analysis.tlbreak import (attach_tlbreak_validated_line,
                                  calibrate_tlbreak_render_geometry)
    from analysis.viva_tlbreak import ValidatedLine

    frame = _frame(80, "1h", 100.0)
    points = (
        {"index": 10, "price": 112.0},
        {"index": 45, "price": 107.1},
        {"index": 70, "price": 103.6},
    )
    line = ValidatedLine(
        side="HIGH", slope=-0.14, intercept=113.4, touch_count=3,
        fit_residual_atr=0.1, first_index=10, last_index=70,
        points=points, log_fit=False,
    )
    trade = {
        "pattern_type": "TRENDLINE", "viva_break_line": 103.5,
        "tl_rejection_line": 103.5,
        "alert_lineage_key": "TLBREAK|X|30m|1h|rejection|SHORT|EDGE|a|b",
    }
    cand = SimpleNamespace(direction="SHORT", metadata=copy.deepcopy(trade))
    attach_tlbreak_validated_line(cand, line, frame, side="HIGH", pattern_tf="1h")
    calibrate_tlbreak_render_geometry(cand)

    for key, value in trade.items():
        assert cand.metadata[key] == value
    assert "owned_pattern" not in cand.metadata
    assert "principal_geometry_locked" not in cand.metadata
    command = cand.metadata["tlbreak_display_pattern"]
    assert command["type"] == "TRENDLINE"
    assert command["pattern_tf"] == "1h"
    assert command["geometry_owner"] == "TLBREAK_DETECTOR"
    assert len(command["lines"]) == 1
    rendered = command["lines"][0]
    # The middle pivot is valid touch evidence, not a third defining anchor.
    assert [p["index"] for p in rendered["points"]] == [10, 70]
    assert [p["index"] for p in rendered["touch_evidence"]] == [10, 45, 70]
    assert rendered["exact_anchor_pair"] is True
    assert all(p.get("ts") for p in rendered["points"])
    assert cand.metadata["render_zones"] == []


def test_tlbreak_serializes_complete_exact_detector_pair_downstream_only():
    from analysis.tlbreak import attach_tlbreak_validated_pair
    from analysis.viva_tlbreak import ValidatedLine

    frame = _frame(80, "1h", 100.0)
    upper = ValidatedLine(
        side="HIGH", slope=0.0, intercept=110.0, touch_count=3,
        fit_residual_atr=0.0, first_index=10, last_index=70,
        points=({"index": 10, "price": 110.0},
                {"index": 40, "price": 110.0},
                {"index": 70, "price": 110.0}), log_fit=False,
    )
    lower = ValidatedLine(
        side="LOW", slope=0.0, intercept=90.0, touch_count=3,
        fit_residual_atr=0.0, first_index=12, last_index=72,
        points=({"index": 12, "price": 90.0},
                {"index": 42, "price": 90.0},
                {"index": 72, "price": 90.0}), log_fit=False,
    )
    trade = {"pattern_type": "CHANNEL_FLAT", "viva_break_line": 110.0,
             "alert_lineage_key": "immutable-trade-identity"}
    cand = SimpleNamespace(direction="LONG", metadata=copy.deepcopy(trade))
    attach_tlbreak_validated_pair(
        cand, upper, lower, frame, slug="CHANNEL_FLAT", pattern_tf="1h"
    )

    assert {key: cand.metadata[key] for key in trade} == trade
    command = cand.metadata["tlbreak_display_pattern"]
    assert command["type"] == "CHANNEL_FLAT"
    assert command["geometry_owner"] == "TLBREAK_DETECTOR"
    assert len(command["lines"]) == 2
    for line in command["lines"]:
        assert line["exact_anchor_pair"] is True
        assert line["validated_edge"] is True
        assert len(line["points"]) == 2
        assert len(line["touch_evidence"]) == 3


def test_pin_contract_keeps_exact_authorising_zone_and_immutable_supply_bias():
    from analysis.pinval import pinval_apply_render_contract
    from bot.messages_v7 import (pin_setup_owned_zone_contract,
                                 pin_zone_presentation_bias)

    exact = {
        "kind": "SUPPLY", "bottom": 0.2152, "top": 0.2208,
        "x0": 12, "ts0": "2026-01-01 00:00:00", "tf": "1d",
        "bias": "SUPPLY", "source": "POLARITY_PIVOT",
    }
    generic = {"kind": "DEMAND", "bottom": 0.19, "top": 0.20,
               "bias": "DEMAND"}
    cand = SimpleNamespace(metadata={
        "pin_authorizing_zone": exact,
        "pin_zone_bias": "SUPPLY",
        "pin_zone_locked": True,
        "pin_setup_owned_zones": True,
        "pinval_detected_pattern": None,
        "render_zones": [generic],
        "htf_zones": [generic],
        "render_patterns": [{"type": "TRENDLINE", "lines": []}],
    })
    pinval_apply_render_contract(cand, _frame())

    assert len(cand.metadata["render_zones"]) == 1
    frozen = cand.metadata["render_zones"][0]
    assert (frozen["bottom"], frozen["top"], frozen["bias"]) == (
        exact["bottom"], exact["top"], "SUPPLY")
    assert frozen["pin_authorizing"] is True
    assert cand.metadata["htf_zones"] == []
    assert cand.metadata["render_patterns"] == []
    assert cand.metadata["pin_render_contract_locked"] is True
    assert pin_setup_owned_zone_contract(cand.metadata, "PINVAL") is True
    # Price moving above or below the zone may never relabel a valid short
    # supply as demand.
    assert pin_zone_presentation_bias(cand.metadata, "SHORT", 0.218, 0.250) == "SUPPLY"
    assert pin_zone_presentation_bias(cand.metadata, "SHORT", 0.218, 0.180) == "SUPPLY"
    # The PIN-only bypass cannot leak into the two protected setup families.
    assert pin_setup_owned_zone_contract(cand.metadata, "TECHCLASSIC") is False
    assert pin_setup_owned_zone_contract(cand.metadata, "ALBROX") is False


def test_spot_adapter_serializes_complete_broad_structure_not_major_trendline():
    from analysis.spot_adapter import analysis_to_render_pattern
    from analysis.viva_geometry import Line, PatternResult, Leg

    frame = _frame(120, "8h", 100.0)
    # Two falling, diverging log-space rails. The dedicated Spot engine names
    # this broad descending channel; the canonical live vocabulary is BROADENING.
    upper = Line(-0.0010, 4.80, "HIGH", (15, 55, 90), 15,
                 ((15, float(__import__("math").exp(4.785))),
                  (90, float(__import__("math").exp(4.710)))))
    lower = Line(-0.0030, 4.58, "LOW", (18, 62, 100), 18,
                 ((18, float(__import__("math").exp(4.526))),
                  (100, float(__import__("math").exp(4.280)))))
    result = PatternResult("CHANNEL_DESCENDING_BROAD", upper, lower, 15, 110,
                           42.0, Leg(), {})
    analysis = {
        "tf": "8h", "slug": "CHANNEL_DESCENDING_BROAD",
        "name_slug": "CHANNEL_DESCENDING_BROAD", "result": result,
        "upper": upper, "lower": lower, "x0": 15, "x1": 110,
        "direction": "DOWN", "breakout": {"status": "INSIDE"},
    }
    command = analysis_to_render_pattern(analysis, frame)
    assert command is not None
    assert command["type"] == "BROADENING"
    assert command["spot_complete_structure"] is True
    assert command["geometry_owner"] == "SPOT_ENGINE"
    assert len(command["lines"]) == 2
    assert {line["side"] for line in command["lines"]} == {"HIGH", "LOW"}
    assert all(line["log_fit"] for line in command["lines"])
    assert all(line["exact_anchor_pair"] for line in command["lines"])
    assert all(len(line["points"]) == 2 for line in command["lines"])
    assert all(line["touch_count"] == 3 for line in command["lines"])
    assert "TRENDLINE" not in {command["type"], command["law_slug"]}


def test_spot_principal_selector_does_not_compete_retired_pivot_families(monkeypatch):
    from analysis import engine_spot
    from analysis.viva_geometry import Leg, Line, PatternResult

    upper = Line(0.0, 4.7, "HIGH", (10, 60), 10,
                 ((10, __import__("math").exp(4.7)),
                  (60, __import__("math").exp(4.7))))
    lower = Line(0.0, 4.5, "LOW", (12, 65), 12,
                 ((12, __import__("math").exp(4.5)),
                  (65, __import__("math").exp(4.5))))
    complete = PatternResult("CHANNEL_FLAT", upper, lower, 10, 90, 40.0, Leg(), {})
    monkeypatch.setattr(engine_spot.vg, "fit_patterns", lambda *_a, **_k: [complete])
    monkeypatch.setattr(
        engine_spot.vg, "detect_pivot_patterns",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("retired pivot families must not enter Spot selection")
        ),
    )
    assert engine_spot.best_pattern(_frame(100, "8h"), "8h", 100) is complete


def test_spot_adapter_fails_closed_when_detector_anchor_pair_is_missing():
    from analysis.spot_adapter import analysis_to_render_pattern
    from analysis.viva_geometry import Leg, Line, PatternResult

    frame = _frame(100, "8h", 100.0)
    # Tolerance touches are evidence only; they may not be promoted into
    # synthetic defining anchors when detector-owned anchor_points are absent.
    upper = Line(0.0, 4.7, "HIGH", (10, 60), 10)
    lower = Line(0.0, 4.5, "LOW", (12, 65), 12)
    result = PatternResult("CHANNEL_FLAT", upper, lower, 10, 90, 40.0, Leg(), {})
    analysis = {"tf": "8h", "slug": "CHANNEL_FLAT", "name_slug": "CHANNEL_FLAT",
                "result": result, "upper": upper, "lower": lower,
                "x0": 10, "x1": 90, "direction": "UP",
                "breakout": {"status": "INSIDE"}}
    assert analysis_to_render_pattern(analysis, frame) is None


def test_spot_alert_scanner_consumes_only_dedicated_principal_hook(monkeypatch):
    import analysis.render_kit as generic
    import analysis.spot_engine as spot

    frame = _frame(100, "12h", 100.0)
    frame.loc[frame.index[-1], ["open", "high", "low", "close"]] = [100.0, 104.9, 99.5, 104.7]
    high = {"side": "HIGH", "slope": 0.0, "intercept": 105.0,
            "x0": 10, "x1": 99,
            "points": [{"ts": str(frame.timestamp.iloc[10]), "price": 105.0},
                       {"ts": str(frame.timestamp.iloc[70]), "price": 105.0}]}
    low = {"side": "LOW", "slope": 0.0, "intercept": 95.0,
           "x0": 12, "x1": 99,
           "points": [{"ts": str(frame.timestamp.iloc[12]), "price": 95.0},
                      {"ts": str(frame.timestamp.iloc[75]), "price": 95.0}]}
    complete = {"type": "RECTANGLE", "law_slug": "RECTANGLE",
                "shape": "parallel", "lines": [high, low],
                "spot_complete_structure": True}

    def forbidden_generic(*_args, **_kwargs):
        raise AssertionError("generic render-kit detection must not own Spot")

    monkeypatch.setattr(generic, "detect_patterns", forbidden_generic)
    monkeypatch.setattr(spot, "_fresh", lambda *_: True)
    monkeypatch.setattr(spot, "_spot_principal_patterns", lambda *_: [copy.deepcopy(complete)])
    items = spot.scan_spot_alerts("TESTUSDT", {"12h": frame})
    assert len(items) == 1
    assert items[0]["pattern"] == "RECTANGLE"
    assert len(items[0]["pattern_commands"][0]["lines"]) == 2
