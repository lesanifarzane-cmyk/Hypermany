"""Regression contract: every futures setup keeps its own initial invalidation.

The common LocalBase adapter may record an advisory proposal, but it may not
replace a raid wick, pattern point, broken-line swing, zone far edge, pin
wick+swing invalidation, or native pattern-engine stop.
"""
from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest

import analysis.setups_v7 as setups
from analysis.execution_integrity_r29 import apply_local_base_stop
from analysis.models import EvidenceItem
from analysis.stop_ownership import claim_setup_stop
from data.fetcher import MarketBundle


def _frame(n: int = 60) -> pd.DataFrame:
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-11-20", periods=n, freq="1h"),
        "open": [100.0] * n,
        "high": [102.0] * n,
        "low": [98.0] * n,
        "close": [101.0] * n,
        "volume": [1000.0] * n,
    })


@pytest.mark.parametrize(
    "code,direction,poi,event,expected_anchor,policy,kind",
    [
        ("LSR", "LONG", {"bottom": 100, "top": 102},
         {"extreme": 95, "index": 41}, 95,
         "LSR_RAID_EXTREME", "LIQUIDITY_RAID_WICK"),
        ("LSR", "SHORT", {"bottom": 98, "top": 100},
         {"extreme": 106, "index": 42}, 106,
         "LSR_RAID_EXTREME", "LIQUIDITY_RAID_WICK"),
        ("SDR", "LONG", {"bottom": 96, "top": 100},
         {"index": 48}, 96,
         "SDR_FLIP_ZONE_FAR_EDGE", "SUPPLY_DEMAND_FLIP_FAR_EDGE"),
        ("IFVG", "SHORT", {"bottom": 100, "top": 104},
         {"index": 47}, 104,
         "IFVG_BREAKER_FAR_EDGE", "INVERSE_FVG_BREAKER_FAR_EDGE"),
        ("P1234", "LONG", {"bottom": 100, "top": 102},
         {"p3": {"price": 94, "index": 35}}, 94,
         "P1234_POINT3_INVALIDATION", "P1234_POINT3"),
        ("P1234", "SHORT", {"bottom": 98, "top": 100},
         {"p3": {"price": 107, "index": 36}}, 107,
         "P1234_POINT3_INVALIDATION", "P1234_POINT3"),
    ],
)
def test_named_setup_anchors_are_not_a_shared_local_base(
        code, direction, poi, event, expected_anchor, policy, kind):
    got = setups._setup_stop_spec(
        code, _frame(), direction, poi, event=event, trigger_tf="1h")

    assert got is not None
    assert got["anchor"] == pytest.approx(expected_anchor)
    assert got["policy"] == policy
    assert got["anchor_kind"] == kind
    assert got["owner"] == f"{code}_DETECTOR"


def test_bos_and_broken_trendline_use_the_last_causal_protective_swing(monkeypatch):
    highs = [
        {"index": 4, "price": 105.0},
        {"index": 9, "price": 108.0},
        {"index": 14, "price": 120.0},  # after the break: non-causal
    ]
    lows = [
        {"index": 3, "price": 97.0},
        {"index": 8, "price": 96.0},
        {"index": 13, "price": 80.0},   # after the break: non-causal
    ]
    monkeypatch.setattr(setups, "pivots", lambda *_args, **_kwargs: (highs, lows))

    bos = setups._setup_stop_spec(
        "BOS1", _frame(), "LONG", {"bottom": 100, "top": 102},
        event={"index": 12}, trigger_tf="15m")
    tlr = setups._setup_stop_spec(
        "TLR", _frame(), "SHORT", {"bottom": 98, "top": 100},
        event={"index": 12}, trigger_tf="1h")

    assert bos is not None
    assert bos["anchor"] == pytest.approx(96.0)
    assert bos["anchor_index"] == 8
    assert bos["policy"] == "BOS1_ORIGIN_SWING"
    assert bos["anchor_kind"] == "BOS_ORIGIN_LAST_SWING"

    assert tlr is not None
    assert tlr["anchor"] == pytest.approx(108.0)
    assert tlr["anchor_index"] == 9
    assert tlr["policy"] == "TLR_RETEST_SWING"
    assert tlr["anchor_kind"] == "BROKEN_TRENDLINE_LAST_SWING"


def test_wrong_side_named_anchor_fails_closed_without_generic_fallback():
    got = setups._setup_stop_spec(
        "P1234", _frame(), "LONG", {"bottom": 100, "top": 102},
        event={"p3": {"price": 103, "index": 35}}, trigger_tf="1h")
    assert got is None


def test_base_candidate_freezes_named_detector_stop_before_shared_funnel(monkeypatch):
    frame = _frame()
    bundle = MarketBundle(
        symbol="LAWUSDT",
        frames={"ctx": frame, "mid": frame, "trig": frame, "1h": frame},
        ticker={},
    )
    monkeypatch.setattr(setups, "timeframe_profile",
                        lambda _style: ("ctx", "mid", "trig"))
    monkeypatch.setattr(setups, "structure_bias",
                        lambda *_args, **_kwargs: {"bias": "NEUTRAL"})
    monkeypatch.setattr(setups, "premium_discount", lambda _df: {
        "location": "DISCOUNT", "high": 110.0, "low": 90.0})
    monkeypatch.setattr(setups, "atr",
                        lambda df: pd.Series([1.0] * len(df)))
    monkeypatch.setattr(setups, "_structural_targets", lambda *_a, **_k: {
        "tp1": 104.0, "tp2": 110.0, "far_level": 110.0,
        "prev_extreme": 90.0, "path_pct": 8.91, "source": "TEST",
        "no_atr": True, "rr1": 0.5, "rr2": 1.5,
    })
    monkeypatch.setattr(setups, "_market_quality",
                        lambda *_a, **_k: (True, "test", 1))
    monkeypatch.setattr(setups, "detect_rsi_divergence",
                        lambda *_a, **_k: None)
    monkeypatch.setattr(setups, "session_name", lambda *_a, **_k: "TEST")
    monkeypatch.setattr(setups, "detect_zone_trigger",
                        lambda *_a, **_k: None)
    monkeypatch.setattr("analysis.render_kit.enrich_render",
                        lambda *_a, **_k: None)
    monkeypatch.setattr("analysis.pattern_law.engine_stamp",
                        lambda *_a, **_k: None)

    spec = {
        "owner": "LSR_DETECTOR",
        "policy": "LSR_RAID_EXTREME",
        "anchor": 100.2,
        "anchor_kind": "LIQUIDITY_RAID_WICK",
        "anchor_index": 41,
        "anchor_tf": "1h",
        "zone_far_edge": 100.6,
        "setup_code": "LSR",
    }
    candidate = setups._base_candidate(
        bundle, "SWING", "LSR", "LONG", "ctx", "1h",
        {"bias": "BULLISH"},
        {"bottom": 100.6, "top": 100.8, "touches": 0, "type": "TEST"},
        {"index": 50, "level": 103.0, "valid": True,
         "body_atr": 1.0, "volume_ratio": 1.0},
        EvidenceItem("test", "test", "test", True, 1),
        "test_gate", True, stop_spec=spec,
    )

    assert candidate is not None
    assert candidate.sl < 100.2
    from analysis.trade_management import (initial_stop_distance_pct,
                                           min_initial_stop_pct)
    # This exact structural stop is closer than the old 1h percentage floor;
    # ownership keeps it instead of manufacturing or rejecting other geometry.
    assert initial_stop_distance_pct(candidate.planned_entry, candidate.sl) \
        < min_initial_stop_pct("1h")
    assert candidate.metadata["stop_owner"] == "LSR_DETECTOR"
    assert candidate.metadata["stop_owner_policy"] == "LSR_RAID_EXTREME"
    assert candidate.metadata["stop_owner_locked"] is True
    assert candidate.metadata["detector_stop"] == pytest.approx(candidate.sl)
    assert candidate.metadata["stop_anchor"] == pytest.approx(100.2)
    assert candidate.metadata["stop_anchor_kind"] == "LIQUIDITY_RAID_WICK"
    assert candidate.metadata["stop_clamped"] is False


@pytest.mark.parametrize(
    "setup_code,metadata,owner,policy",
    [
        ("LSR", {}, "LSR_DETECTOR", "LSR_RAID_EXTREME"),
        ("BOS1", {}, "BOS1_DETECTOR", "BOS1_ORIGIN_SWING"),
        ("TLR", {}, "TLR_DETECTOR", "TLR_RETEST_SWING"),
        ("SDR", {}, "SDR_DETECTOR", "SDR_FLIP_ZONE_FAR_EDGE"),
        ("IFVG", {}, "IFVG_DETECTOR", "IFVG_BREAKER_FAR_EDGE"),
        ("P1234", {}, "P1234_DETECTOR", "P1234_POINT3_INVALIDATION"),
        # A stale pre-contract corridor marker is inert; PIN anatomy resolves
        # the current wick+swing policy and never revives a percent stop.
        ("PINVAL", {"pinv": 1, "stop_corridor": {"basis": "SWING_4H"}},
         "PINVAL_DETECTOR", "PIN_EXTREME_SWING"),
        ("PINVAL", {"pinv": 1, "pin_routed_from": "TLBREAK_REJECTION"},
         "PINVAL_DETECTOR", "PIN_TLBREAK_REJECTION_WICK"),
        ("TLBREAK", {"strategy_variant": "VIVA_TLBREAK",
                     "viva_stop_anchor": 95.0},
         "TLBREAK_DETECTOR", "TLBREAK_PATTERN_SWING"),
        ("TLBREAK", {"strategy_variant": "VIVA_TLBREAK",
                     "viva_state": "S0_WATCH", "viva_stop_anchor": 95.0},
         "TLBREAK_DETECTOR", "TLBREAK_WATCH_LAST_SWING"),
        ("TECHCLASSIC", {"tc_clean": True, "stop_ladder": {"tf": "4h"}},
         "TECHCLASSIC_DETECTOR", "TECHCLASSIC_HTF_SWING_LADDER"),
        ("ALBROX", {"albrox_lane": "ALBROX_LANEB"},
         "ALBROX_DETECTOR", "ALBROX_ZONE_FAR_EDGE"),
    ],
)
def test_every_futures_setup_stop_survives_local_base_adapter(
        setup_code, metadata, owner, policy):
    candidate = SimpleNamespace(
        setup_code=setup_code,
        direction="LONG",
        planned_entry=100.0,
        sl=95.0,
        trigger_timeframe="1h",
        market={},
        metadata=dict(metadata),
    )
    claimed = claim_setup_stop(candidate)
    assert claimed["valid"] is True
    assert claimed["owner"] == owner
    assert claimed["policy"] == policy

    result = apply_local_base_stop(
        candidate, _frame(), source_tf="1h",
        base={
            "valid": True,
            "bottom": 98.0,
            "top": 99.0,
            "impulse_low": 97.5,
            "impulse_high": 99.5,
            "source": "TEST_LOCAL_BASE",
        },
    )

    assert result["preserved"] is True
    assert result["owner"] == owner
    assert result["policy"] == policy
    assert candidate.sl == pytest.approx(95.0)
    assert candidate.metadata["detector_stop"] == pytest.approx(95.0)
    assert candidate.metadata["local_base_advisory"]["would_replace_stop"] \
        != pytest.approx(95.0)


@pytest.mark.parametrize(
    "event,expected_anchor,expected_policy",
    [
        ({"setup": "PINVAL", "direction": "LONG", "edge": 105.0,
          "tf": "1h", "pin_low": 98.0, "pin_high": 105.0},
         98.0, "PIN_WATCH_WICK_EXTREME"),
        ({"setup": "ALBROX", "direction": "SHORT", "edge": 100.0,
          "tf": "1h", "zones": [{"bottom": 100.0, "top": 104.0}]},
         104.0, "ALBROX_WATCH_ZONE_FAR_EDGE"),
        ({"setup": "TECHCLASSIC", "direction": "LONG", "edge": 105.0,
          "tf": "2h", "pattern_geo": {"lower": {"price": 96.0}}},
         96.0, "TECHCLASSIC_WATCH_OPPOSITE_RAIL"),
    ],
)
def test_prebreak_watch_uses_own_wick_zone_or_opposite_rail(
        event, expected_anchor, expected_policy):
    from analysis.prebreak_lane import _watch_stop_contract

    got = _watch_stop_contract(event, _frame())
    assert got is not None
    assert got["anchor"] == pytest.approx(expected_anchor)
    assert got["policy"] == expected_policy
    if event["direction"] == "LONG":
        assert got["stop"] < expected_anchor < event["edge"]
    else:
        assert got["stop"] > expected_anchor > event["edge"]


def test_prebreak_watch_without_setup_stop_evidence_fails_closed():
    from analysis.prebreak_lane import _watch_stop_contract

    got = _watch_stop_contract({
        "setup": "TLBREAK", "direction": "LONG", "edge": 101.0,
        "tf": "1h", "pattern_tf": "1h",
    }, None)
    assert got is None


def test_tlbreak_prebreak_watch_uses_latest_protective_swing(monkeypatch):
    from analysis.prebreak_lane import _watch_stop_contract

    monkeypatch.setattr(
        "analysis.indicators.pivots",
        lambda *_a, **_k: (
            [{"index": 9, "price": 108.0}],
            [{"index": 5, "price": 94.0}, {"index": 10, "price": 97.0}],
        ),
    )
    got = _watch_stop_contract(
        {"setup": "TLBREAK", "direction": "LONG", "edge": 101.0,
         "tf": "1h", "pattern_tf": "1h"},
        _frame(),
    )
    assert got is not None
    assert got["anchor"] == pytest.approx(97.0)
    assert got["anchor_index"] == 10
    assert got["policy"] == "TLBREAK_WATCH_LAST_SWING"
    assert got["stop"] < 97.0


def test_detector_stop_recovery_is_not_mislabeled_as_zero_percent_clamp():
    from analysis.trade_management import apply_initial_stop_policy

    candidate = SimpleNamespace(
        setup_code="LSR",
        direction="LONG",
        planned_entry=100.0,
        sl=98.0,  # simulated stale generic overwrite
        trigger_timeframe="1h",
        market={},
        metadata={
            "stop_owner": "LSR_DETECTOR",
            "stop_owner_policy": "LSR_RAID_EXTREME",
            "stop_owner_locked": True,
            "detector_stop": 95.0,
        },
    )
    apply_initial_stop_policy(candidate)
    assert candidate.sl == pytest.approx(95.0)
    assert candidate.metadata["stop_policy"] == "LSR_RAID_EXTREME"
    assert candidate.metadata["stop_restored_from_detector"] is True
    assert "stop_clamped" not in candidate.metadata
    assert "stop_clamped_fa" not in candidate.metadata


def test_canonical_policy_never_rewrites_a_malformed_locked_contract():
    from analysis.trade_management import apply_initial_stop_policy

    candidate = SimpleNamespace(
        setup_code="PINVAL", direction="LONG", planned_entry=100.0,
        sl=101.0, trigger_timeframe="1h", market={},
        metadata={
            "stop_owner": "PINVAL_DETECTOR",
            "stop_owner_policy": "PIN_EXTREME_SWING",
            "stop_owner_locked": True,
            "detector_stop": 101.0,
        },
    )
    apply_initial_stop_policy(candidate)
    assert candidate.sl == pytest.approx(101.0)
    assert candidate.metadata["stop_policy"] == "OWNED_STOP_INVALID"
    assert candidate.metadata["stop_contract_error"] == "STOP_OWNER_VALUE_INVALID"
    assert "stop_clamped" not in candidate.metadata


def test_canonical_policy_fails_closed_when_ownership_check_itself_errors(monkeypatch):
    from analysis.trade_management import apply_initial_stop_policy

    candidate = SimpleNamespace(
        setup_code="PINVAL", direction="LONG", planned_entry=100.0,
        sl=95.0, trigger_timeframe="1h", market={},
        metadata={
            "stop_owner": "PINVAL_DETECTOR",
            "stop_owner_policy": "PIN_EXTREME_SWING",
            "stop_owner_locked": True,
            "detector_stop": 95.0,
        },
    )

    def _broken_contract(_subject):
        raise RuntimeError("simulated ownership parser failure")

    monkeypatch.setattr(
        "analysis.stop_ownership.owned_stop_contract", _broken_contract)
    apply_initial_stop_policy(candidate)

    assert candidate.sl == pytest.approx(95.0)
    assert candidate.metadata["stop_policy"] == "OWNED_STOP_INVALID"
    assert candidate.metadata["stop_contract_error"] == "STOP_OWNER_CHECK_FAILED"
    assert "stop_clamped" not in candidate.metadata


def test_unowned_unknown_setup_still_uses_safety_local_base():
    candidate = SimpleNamespace(
        setup_code="UNKNOWN",
        direction="LONG",
        planned_entry=100.0,
        sl=95.0,
        trigger_timeframe="1h",
        market={},
        metadata={},
    )
    result = apply_local_base_stop(
        candidate, _frame(), source_tf="1h",
        base={
            "valid": True,
            "bottom": 98.0,
            "top": 99.0,
            "impulse_low": 97.5,
            "impulse_high": 99.5,
            "source": "TEST_LOCAL_BASE",
        },
    )
    assert result["valid"] is True
    assert not result.get("preserved")
    assert candidate.sl != pytest.approx(95.0)
    assert candidate.metadata["stop_policy"] == "LATEST_LOCAL_BASE"
