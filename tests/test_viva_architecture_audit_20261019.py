"""Executable acceptance contract for the local VIVA architecture audit.

These tests intentionally describe the owner-approved 11+3 model rather than
legacy suites that expected renderer fitting, generic RANGE/TRENDLINE buckets,
or PINWALL Quality scoring.
"""
from __future__ import annotations

import copy
import inspect
import math
from types import SimpleNamespace

import numpy as np
import pandas as pd


def _points(kind: str, count: int, *, shift: int = 0, slope: float = 0.1,
            intercept: float = 100.0, tf: str = "4h") -> list[dict]:
    out = []
    for pos in range(count):
        index = shift + pos * 20
        stamp = pd.Timestamp("2026-01-01T00:00:00Z") + pd.Timedelta(hours=4 * index)
        out.append({
            "index": index,
            "timestamp": stamp.isoformat(),
            "ts": stamp.isoformat(),
            "price": slope * index + intercept,
            "pivot_type": kind,
            "confirmed": True,
            "timeframe": tf,
            "source_id": f"{kind}:{shift}:{pos}",
        })
    return out


def _line(side: str, kind: str, count: int, *, shift: int = 0,
          slope: float = 0.1, intercept: float = 100.0, tf: str = "4h") -> dict:
    return {
        "side": side,
        "slope": slope,
        "intercept": intercept,
        "log_fit": False,
        "log_slope": 0.0,
        "log_intercept": 0.0,
        "geometry_space": "LINEAR_PRICE",
        "x0": shift,
        "x1": 99,
        "fit_window_length": 100,
        "fit_atr": 10.0,
        "evidence_tolerance_atr": 0.2,
        "fit_residual_atr": 0.0,
        "touch_count": count,
        "points": _points(kind, count, shift=shift, slope=slope,
                          intercept=intercept, tf=tf),
    }


def _command(count: int = 2, *, shift: int = 0, family: str = "CHANNEL_ASCENDING",
             market: str = "PERPETUAL", tf: str = "4h") -> dict:
    from analysis.geometry_contract import stable_pattern_identity

    upper = _line("HIGH", "PH", count, shift=shift, intercept=120.0, tf=tf)
    lower = _line("LOW", "PL", count, shift=shift, intercept=100.0, tf=tf)
    identity = stable_pattern_identity(
        symbol="BTCUSDT", market=market, timeframe=tf, family=family,
        upper=upper, lower=lower,
    )
    assert identity.ok
    return {
        "type": family,
        "law_slug": family,
        "classification_source": "PATTERN_LAW_V1_3",
        "classification_reason": ["test fixture: two canonical parallel edges"],
        "symbol": "BTCUSDT",
        "market": market,
        "tf": tf,
        "lines": [upper, lower],
        "pid": identity.pattern_id,
        "identity_status": "STABLE",
        "identity_version": "v2",
        "formation_stage": "CONFIRMED" if count >= 3 else "CANDIDATE",
        "threshold_status": "CALIBRATION_SEED",
        "near_break": True,
    }


def _candidate(command: dict, sid: str = "audit-snapshot"):
    return SimpleNamespace(
        signal_id=sid,
        setup_code="TECHCLASSIC",
        symbol="BTCUSDT",
        direction="LONG",
        trigger_timeframe="4h",
        entry_zone_bottom=109.0,
        entry_zone_top=111.0,
        planned_entry=110.0,
        sl=105.0,
        tp1=120.0,
        tp2=130.0,
        metadata={
            "market": "PERPETUAL",
            "render_patterns": [copy.deepcopy(command)],
            "render_zones": [],
            "pattern_instance_id": command["pid"],
            "pattern_pid": command["pid"],
            "selected_pattern_pid": command["pid"],
            "pattern_identity_version": "v2",
            "pattern_identity_status": "STABLE",
            "chart_view_tf": "4h",
        },
    )


def test_taxonomy_keeps_eleven_patterns_and_canonical_trendline_identity():
    from analysis.geometry_contract import (
        CANONICAL_PATTERN_FAMILIES, CANONICAL_SINGLE_LINE_TYPES,
    )
    assert len(CANONICAL_PATTERN_FAMILIES) == 11
    assert set(CANONICAL_SINGLE_LINE_TYPES) == {
        "TRENDLINE", "DYNAMIC_ASCENDING", "DYNAMIC_DESCENDING",
        "STATIC_HORIZONTAL"}
    assert len(set(CANONICAL_PATTERN_FAMILIES + CANONICAL_SINGLE_LINE_TYPES)) == 15
    assert "TRENDLINE" in CANONICAL_SINGLE_LINE_TYPES
    assert {"RANGE", "FLAG_BULL", "PENNANT_BEAR"}.isdisjoint(
        CANONICAL_PATTERN_FAMILIES + CANONICAL_SINGLE_LINE_TYPES)


def test_two_plus_two_is_candidate_three_plus_three_is_confirmed_and_pid_is_stable():
    from analysis.snapshot_lock import _snapshot_geometry_support

    candidate = _command(2)
    confirmed = _command(3)
    assert candidate["formation_stage"] == "CANDIDATE"
    assert confirmed["formation_stage"] == "CONFIRMED"
    assert candidate["pid"] == confirmed["pid"]
    assert _snapshot_geometry_support(
        {"render_patterns": [candidate], "render_zones": []}, "TECHCLASSIC") == (True, "OK")
    assert _snapshot_geometry_support(
        {"render_patterns": [confirmed], "render_zones": []}, "TECHCLASSIC") == (True, "OK")
    assert _command(2, shift=5)["pid"] != candidate["pid"]


def test_geometry_validation_is_equation_and_evidence_backed_fail_closed():
    from analysis.snapshot_lock import _snapshot_geometry_support

    command = _command(3)
    bad = copy.deepcopy(command)
    bad["lines"][0]["intercept"] += 50.0
    assert _snapshot_geometry_support(
        {"render_patterns": [bad], "render_zones": []}, "TECHCLASSIC")[1] \
        == "EDGE_EQUATION_EVIDENCE_MISMATCH"

    missing = copy.deepcopy(command)
    missing["lines"][0].pop("points")
    assert not _snapshot_geometry_support(
        {"render_patterns": [missing], "render_zones": []}, "TECHCLASSIC")[0]

    relabelled = copy.deepcopy(command)
    relabelled["type"] = relabelled["law_slug"] = "CHANNEL_DESCENDING"
    assert not _snapshot_geometry_support(
        {"render_patterns": [relabelled], "render_zones": []}, "TECHCLASSIC")[0]


def test_naming_adapter_never_fits_or_heals_legacy_fields():
    from analysis.pattern_naming import _from_geo, _polyfit, _pts_to_line, name_candidate

    legacy = SimpleNamespace(
        setup_code="TECHCLASSIC",
        metadata={"pattern_geo": {"upper": _points("PH", 2)},
                  "render_patterns": []},
    )
    before = copy.deepcopy(legacy.metadata)
    result = name_candidate(legacy, pd.DataFrame(), "TECHCLASSIC")
    assert not result["written"]
    assert result["reason"] == "NO_DETECTOR_OWNED_GEOMETRY"
    assert legacy.metadata == before
    assert _pts_to_line([], None) is None
    assert _from_geo({}, None) is None
    assert _polyfit([0, 1], [1, 2]) is None

    command = _command(3)
    valid = SimpleNamespace(setup_code="TECHCLASSIC",
                            metadata={"render_patterns": [command], "render_zones": []})
    copied = name_candidate(valid, None, "TECHCLASSIC")
    assert copied["written"] and copied["pattern_instance_id"] == command["pid"]
    assert valid.metadata["pattern_type"] == command["type"]


def test_snapshot_stamps_once_restores_and_never_heals_or_restamps():
    from analysis.snapshot_lock import (
        lock_render_geometry, restamp_render_geometry, snapshot_key,
    )

    command = _command(3)
    candidate = _candidate(command)
    kv = {}

    def get(key):
        return copy.deepcopy(kv.get(key))

    def set_(key, value):
        kv[key] = copy.deepcopy(value)
        return True

    assert lock_render_geometry(candidate, kv_get=get, kv_set=set_) == "STAMPED"
    frozen = copy.deepcopy(kv[snapshot_key(candidate.signal_id)])
    candidate.metadata["render_patterns"][0]["lines"][0]["intercept"] += 999.0
    assert lock_render_geometry(candidate, kv_get=get, kv_set=set_) == "RESTORED"
    assert candidate.metadata["render_patterns"] == frozen["render_patterns"]
    assert restamp_render_geometry(candidate, kv_get=get, kv_set=set_) is False
    assert kv[snapshot_key(candidate.signal_id)] == frozen

    corrupt = copy.deepcopy(frozen)
    corrupt["render_patterns"][0]["lines"][0]["intercept"] += 1.0
    kv[snapshot_key(candidate.signal_id)] = corrupt
    assert lock_render_geometry(candidate, kv_get=get, kv_set=set_) == "CORRUPT"
    assert candidate.metadata["snapshot_supported"] is False
    assert candidate.metadata.get("render_patterns") is None
    # The corrupt stored object remains untouched for audit; no live healing.
    assert kv[snapshot_key(candidate.signal_id)] == corrupt


def test_renderer_projects_only_locked_supported_geometry():
    from bot.messages_v7 import _native_patterns_for_frame

    frame = pd.DataFrame({"close": np.linspace(100, 110, 100)})
    command = _command(3)
    assert _native_patterns_for_frame(
        frame, "LONG", "4h", "sid", [command], locked=False) == []
    projected = _native_patterns_for_frame(
        frame, "LONG", "4h", "sid", [command], locked=True)
    assert projected == [command] and projected is not command
    projected[0]["lines"][0]["intercept"] += 1
    assert command["lines"][0]["intercept"] == 120.0

    bad = copy.deepcopy(command)
    bad["classification_reason"] = []
    assert _native_patterns_for_frame(
        frame, "LONG", "4h", "sid", [bad], locked=True) == []


def test_generate_chart_contains_no_detector_fitter_or_restamp_call():
    import bot.messages_v7 as messages

    source = inspect.getsource(messages.generate_chart)
    forbidden = (
        "detect_patterns(", "detect_zones(", "enrich_render(",
        "fit_validated_line(", "polyfit(", "engine_spot.analyze(",
        "restamp_render_geometry(",
    )
    assert all(token not in source for token in forbidden)


def test_zone_ownership_and_exact_timeframe_are_enforced():
    from analysis.setup_engines import setup_has_zones
    from analysis.snapshot_lock import _snapshot_geometry_support

    assert setup_has_zones("ALBROX") is True
    assert all(not setup_has_zones(code)
               for code in ("PINVAL", "TLBREAK", "TECHCLASSIC", "SPOT", "PINWALLQ"))
    zone = {
        "kind": "DEMAND", "bottom": 98.0, "top": 100.0,
        "timeframe": "4h", "ts0": "2026-01-01T00:00:00Z",
        "source": "DETECTOR", "owner": "ALBROX",
    }
    payload = {
        "render_patterns": [], "render_zones": [zone],
        "candidate_fields": {"trigger_timeframe": "4h"},
    }
    assert _snapshot_geometry_support(payload, "ALBROX") == (True, "OK")
    assert _snapshot_geometry_support(payload, "PINVAL")[1] == "ZONE_OWNER_MISMATCH"
    wrong_tf = copy.deepcopy(payload)
    wrong_tf["render_zones"][0]["timeframe"] = "1h"
    assert _snapshot_geometry_support(wrong_tf, "ALBROX")[1] == "ZONE_TIMEFRAME_MISMATCH"


def test_pinwall_quality_is_single_candidate_identity_not_duplicate_detector():
    from config import get_settings
    from analysis import setups_experimental as experimental

    settings = get_settings()
    assert settings.pinwall_quality_enabled is True
    assert settings.pinwall_quality_min_score == 60.0
    # Quality is routed by the classic detector; a second detector pass would
    # duplicate one physical pin under two setup names.
    assert experimental.PINWALL_QUALITY_DETECTORS == []
    assert experimental.detect_pinwall_quality(SimpleNamespace(), "SWING") is None


def test_atr_is_true_range_trailing_arithmetic_sma_14():
    from analysis.volatility import atr_sma, true_range

    frame = pd.DataFrame({
        "high": [10.0, 15.0, 14.0],
        "low": [8.0, 13.0, 10.0],
        "close": [9.0, 14.0, 11.0],
        "open": [8.5, 13.5, 13.0],
    })
    # TR: 2, max(2, |15-9|, |13-9|)=6, max(4,0,4)=4.
    assert true_range(frame).tolist() == [2.0, 6.0, 4.0]
    assert atr_sma(frame, 14).tolist() == [2.0, 4.0, 4.0]


def test_prebreak_requires_canonical_positive_atr_and_does_not_invent_one():
    from analysis.prebreak_lane import normalize

    event = {"edge": 100.0, "distance_atr": 0.4, "side": "upper"}
    assert normalize(event, symbol="BTCUSDT", setup="TLBREAK", tf="4h") is None
    event["atr"] = 2.5
    assert normalize(event, symbol="BTCUSDT", setup="TLBREAK", tf="4h")["atr"] == 2.5


def test_setup_capacity_is_scoped_per_setup():
    from analysis.tiered_scan import count_open_by_setup, concurrent_ok_for_setup

    rows = [SimpleNamespace(setup_code="ALBROX", status="EDUCATIONAL")
            for _ in range(2)]
    rows += [SimpleNamespace(setup_code="TLBREAK", status="APPROACHING")
             for _ in range(3)]
    rows += [SimpleNamespace(setup_code="ALBROX", status="QUALITY_HOLD")
             for _ in range(40)]
    counts = count_open_by_setup(rows)
    assert counts == {"ALBROX": 2, "TLBREAK": 3}
    assert concurrent_ok_for_setup("PINVAL", counts) is True


def test_unify_trade_geometry_is_a_provenance_only_noop():
    from analysis.snapshot_lock import unify_trade_geometry

    command = _command(3)
    md = {
        "render_patterns": [copy.deepcopy(command)],
        "render_patterns_trade": [{"type": "LEGACY"}],
        "viva_upper_points": [{"price": 1}, {"price": 2}],
    }
    before = copy.deepcopy(md)
    assert unify_trade_geometry(md) is False
    assert md["render_patterns"] == before["render_patterns"]
    assert md["render_patterns_trade"] == before["render_patterns_trade"]
    assert md["viva_upper_points"] == before["viva_upper_points"]
    assert md["render_geometry_source"] == "DETECTOR"
