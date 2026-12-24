"""TLBREAK detector-authority regressions (2026-11-22).

TLBREAK owns its fitted edge.  Presentation may serialize that exact equation,
but it may not refit or veto it with another setup's pivot policy.
"""
from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pandas as pd
import pytest


def _frame(n: int = 90) -> pd.DataFrame:
    ts = pd.date_range("2026-11-01", periods=n, freq="1h")
    return pd.DataFrame({
        "timestamp": ts,
        "open": [100.0] * n,
        "high": [101.0] * n,
        "low": [99.0] * n,
        "close": [100.0] * n,
        "volume": [1000.0] * n,
    })


def test_serializer_uses_stored_defining_pair_not_tolerance_touch_guess():
    from analysis.tlbreak import validated_tlbreak_line_pattern
    from analysis.viva_tlbreak import ValidatedLine

    frame = _frame()
    # These are valid tolerance touches, but none is required to be bit-exact
    # to the equation.  The detector's defining pair is stored independently.
    touches = (
        {"index": 20, "price": 108.01},
        {"index": 40, "price": 106.01},
        {"index": 60, "price": 104.01},
    )
    defining = (
        {"index": 10, "price": 109.0},
        {"index": 70, "price": 103.0},
    )
    line = ValidatedLine(
        side="HIGH", slope=-0.1, intercept=110.0,
        touch_count=3, fit_residual_atr=0.1,
        first_index=20, last_index=60, points=touches,
        defining_points=defining,
    )

    pattern = validated_tlbreak_line_pattern(
        line, frame, side="HIGH", pattern_tf="1h")

    assert pattern is not None
    rendered = pattern["lines"][0]
    assert [point["index"] for point in rendered["points"]] == [10, 70]
    assert [point["index"] for point in rendered["touch_evidence"]] == [20, 40, 60]
    assert rendered["x0"] == 10
    assert rendered["x1"] == 70
    assert rendered["exact_anchor_pair"] is True


def test_time_projection_uses_defining_pair_and_detector_equation():
    from analysis.viva_tlbreak import ValidatedLine, line_price_at_time

    t0 = pd.Timestamp("2026-11-01 00:00:00")
    line = ValidatedLine(
        side="HIGH", slope=1.0, intercept=100.0,
        touch_count=3, fit_residual_atr=0.1,
        first_index=2, last_index=8,
        points=({"index": 2, "price": 102.5, "timestamp": t0 + pd.Timedelta(hours=2)},
                {"index": 5, "price": 105.5, "timestamp": t0 + pd.Timedelta(hours=5)},
                {"index": 8, "price": 108.5, "timestamp": t0 + pd.Timedelta(hours=8)}),
        defining_points=(
            {"index": 0, "price": 100.0, "timestamp": t0},
            {"index": 10, "price": 110.0, "timestamp": t0 + pd.Timedelta(hours=10)},
        ),
    )

    assert line_price_at_time(line, t0 + pd.Timedelta(hours=15)) == 115.0


def test_pure_break_edge_prefers_detector_geometry_over_stale_scalar():
    """The scalar is only the alert-time sample; the sloped detector edge owns
    every later confirmation bar.  Returning the scalar first flattened the
    TLBREAK equation again inside the pure-break override."""
    from analysis.confirm_r62 import pattern_line_edge_at

    candidate = SimpleNamespace(
        setup_code="TLBREAK", direction="LONG",
        metadata={
            "viva_breakout_line": 100.0,
            "break_line_geo": {
                "ts": "2026-11-01 10:00:00", "price": 100.0,
                "price_back": 90.0, "back_bars": 10.0,
                "tf_min": 60.0, "log": False,
            },
        },
    )

    # Five bars later the detector equation is 105.  The persisted 100 scalar
    # must remain a fallback only; otherwise a close at 101 would confirm five
    # hours before it actually crossed the line drawn by the detector.
    projected = pattern_line_edge_at(
        candidate, pd.Timestamp("2026-11-01 15:00:00"))
    assert projected == 105.0


def test_tlbreak_owned_fit_disables_only_the_shared_steepness_veto(monkeypatch):
    import analysis.viva_tlbreak as viva
    from analysis.tlbreak import fit_tlbreak_validated_line

    n = 90
    x = list(range(n))
    # Bodies remain below a steep resistance equation y=20+x.  Three exact
    # detector pivots define it; only R68's generic steepness cap rejects it.
    frame = pd.DataFrame({
        "timestamp": pd.date_range("2026-11-01", periods=n, freq="1h"),
        "open": [18.0 + i for i in x],
        "high": [18.5 + i for i in x],
        "low": [17.0 + i for i in x],
        "close": [18.2 + i for i in x],
        "volume": [1000.0] * n,
    })
    pivots = [
        {"index": 10, "price": 30.0},
        {"index": 40, "price": 60.0},
        {"index": 70, "price": 90.0},
    ]
    monkeypatch.setattr(viva, "pivots", lambda *_a, **_k: (pivots, []))
    monkeypatch.setattr(viva, "_atr", lambda *_a, **_k: 0.5)
    monkeypatch.setenv("TLBREAK_R64_GEOMETRY", "0")
    monkeypatch.setenv("TL_MAX_LIVE_DRAG", "0")
    cfg = dataclasses.replace(
        viva.VivaTLBreakConfig(),
        pivot_left=2, pivot_right=2, min_touches=3,
        log_fit_min_span=99.0,
        slope_sanity_guard=True,
    )

    # Shared/default policy remains unchanged for TECHCLASSIC and generic use.
    assert viva.fit_validated_line(frame, "HIGH", cfg) is None

    # Only the TLBREAK-owned adapter switches off the contradictory slope veto;
    # every other fit and envelope rule remains in force.
    monkeypatch.setattr(viva, "load_config", lambda: cfg)
    line = fit_tlbreak_validated_line(frame, "HIGH")
    assert line is not None
    assert line.slope == 1.0
    assert [p["index"] for p in line.defining_points] == [10, 70]


def test_one_sided_detector_edge_is_drawable_and_confirmation_publishable():
    from analysis.publication_policy import geometry_publication_decision
    from analysis.tlbreak import (attach_tlbreak_validated_line,
                                  attach_tlbreak_validated_pair,
                                  tlbreak_entry_check)
    from analysis.viva_tlbreak import ValidatedLine

    frame = _frame()
    line = ValidatedLine(
        side="HIGH", slope=0.0, intercept=110.0,
        touch_count=3, fit_residual_atr=0.0,
        first_index=10, last_index=70,
        points=({"index": 10, "price": 110.0},
                {"index": 40, "price": 110.0},
                {"index": 70, "price": 110.0}),
        defining_points=({"index": 10, "price": 110.0},
                         {"index": 70, "price": 110.0}),
    )
    candidate = SimpleNamespace(
        signal_id="TLBREAK-ONE-SIDED",
        setup_code="TLBREAK",
        direction="LONG",
        metadata={"strategy_variant": "VIVA_TLBREAK", "tlbreak_owned": True},
    )

    # A missing opposite rail must not erase the detector-approved traded edge.
    attach_tlbreak_validated_pair(
        candidate, line, None, frame, slug="TRENDLINE", pattern_tf="1h")
    assert "tlbreak_display_pattern" not in candidate.metadata
    attach_tlbreak_validated_line(
        candidate, line, frame, side="HIGH", pattern_tf="1h")

    pattern = candidate.metadata["tlbreak_display_pattern"]
    assert len(pattern["lines"]) == 1
    assert geometry_publication_decision(
        candidate, stage="confirmation").allowed is True
    verdict = tlbreak_entry_check(
        broke=True, closed_after_break=True,
        direction="LONG", live=100.0, entry=100.0, tp1=110.0,
        break_age_bars=0, candidate=candidate,
    )
    assert verdict["decision"] == "CONFIRM"


def test_discovery_tally_exposes_the_five_post_detection_exits():
    """Production read seen=7 / low_score=2 / ready_new=0 while five rows had
    no recorded branch. Reconciliation must keep that gap visible, then close
    it once a newly instrumented branch accounts for the same five rows."""
    from main import _reconcile_funnel_tally

    tally = {"TLBREAK": {"seen": 7, "low_score": 2, "ready_new": 0}}
    _reconcile_funnel_tally(tally)
    assert tally["TLBREAK"]["accounted"] == 2
    assert tally["TLBREAK"]["unaccounted"] == 5

    tally["TLBREAK"]["freshness_error"] = 3
    tally["TLBREAK"]["score10_private_hold"] = 2
    _reconcile_funnel_tally(tally)
    assert tally["TLBREAK"]["accounted"] == 7
    assert tally["TLBREAK"]["unaccounted"] == 0


def test_frozen_ena_native_watch_substitutes_score_floor_but_not_confirmation(monkeypatch):
    """Provider → unbroken edge → owned stop → publication, without score inflation."""
    from pathlib import Path

    from analysis.prebreak_lane import build_watch_candidate, edge_broken, normalize
    from analysis.publication_policy import (geometry_publication_decision,
                                             publication_decision,
                                             tlbreak_native_watch_evidence)
    from analysis.tlbreak import tlbreak_prebreak

    fixture = (Path(__file__).resolve().parent / "fixtures" /
               "regression_20261029" / "tlbreak" /
               "tlbreak_ENAUSDT_1h_to_0300.csv")
    full = pd.read_csv(fixture)
    full["timestamp"] = pd.to_datetime(full["timestamp"])
    # Frozen endpoint: 2026-10-22 16:00. Exactly this prefix produced the
    # production-grade lower/SHORT pre-break edge in the forensic replay.
    frame = full.iloc[:369].reset_index(drop=True)
    assert frame["timestamp"].iloc[-1] == pd.Timestamp("2026-10-22 16:00:00")

    events = tlbreak_prebreak(frame, "1h", symbol="ENAUSDT")
    raw = next(event for event in events
               if event["side"] == "lower" and event["direction"] == "SHORT")
    event = normalize(raw, symbol="ENAUSDT", setup="TLBREAK", tf="1h")
    assert event is not None
    assert event["edge"] == pytest.approx(0.1975210638)
    assert event["distance_atr"] == pytest.approx(0.094)
    assert edge_broken(event, frame) is False

    candidate = build_watch_candidate(event, frame)
    assert candidate.score == 6  # no artificial score upgrade
    assert candidate.sl == pytest.approx(0.20368348)
    assert candidate.metadata["stop_anchor"] == pytest.approx(0.20348)
    assert candidate.metadata["stop_owner"] == "TLBREAK_DETECTOR"
    assert candidate.metadata["stop_owner_locked"] is True
    assert candidate.metadata["tlbreak_watch_evidence"]["edge_unbroken"] is True

    valid, reason = tlbreak_native_watch_evidence(candidate)
    assert (valid, reason) == (True, "TLBREAK_NATIVE_WATCH_EVIDENCE_VALID")
    watch = publication_decision(candidate, stage="alert")
    assert watch.allowed is False
    assert watch.score == 6
    assert watch.minimum == 9
    assert watch.reason == "SCORE_BELOW_PUBLICATION_FLOOR"
    assert geometry_publication_decision(candidate, stage="alert").allowed is True

    # Native geometry remains valid evidence, but no setup/evidence adapter may
    # substitute for the permanent 9/10 public floor at any stage or time.
    monkeypatch.setenv("VIVA_SCORE10_WINDOW_ENABLED", "0")
    blocked = publication_decision(candidate, stage="confirmation")
    assert blocked.allowed is False
    assert blocked.minimum == 9
    candidate.metadata["education_message_id"] = 123
    assert publication_decision(candidate, stage="verdict").allowed is False
    assert publication_decision(candidate, stage="approach").allowed is False
    candidate.score = 9
    assert publication_decision(candidate, stage="confirmation").allowed is True


def test_tlbreak_native_watch_adapter_fails_closed_when_stop_or_edge_is_tampered():
    from pathlib import Path

    from analysis.prebreak_lane import build_watch_candidate, normalize
    from analysis.publication_policy import (
        publication_decision, tlbreak_native_watch_evidence,
    )
    from analysis.tlbreak import tlbreak_prebreak

    fixture = (Path(__file__).resolve().parent / "fixtures" /
               "regression_20261029" / "tlbreak" /
               "tlbreak_ENAUSDT_1h_to_0300.csv")
    frame = pd.read_csv(fixture).iloc[:369].reset_index(drop=True)
    frame["timestamp"] = pd.to_datetime(frame["timestamp"])
    raw = next(event for event in tlbreak_prebreak(frame, "1h", symbol="ENAUSDT")
               if event["side"] == "lower")
    event = normalize(raw, symbol="ENAUSDT", setup="TLBREAK", tf="1h")
    candidate = build_watch_candidate(event, frame)

    candidate.sl = candidate.planned_entry - 0.001  # wrong side for SHORT
    stopped_ok, stopped_reason = tlbreak_native_watch_evidence(candidate)
    assert stopped_ok is False
    assert stopped_reason in {
        "STOP_FIELD_DIVERGENCE", "SHORT_STOP_NOT_BEHIND_STRUCTURE"}
    stopped = publication_decision(candidate, stage="alert")
    assert stopped.allowed is False
    assert stopped.reason == "SCORE_BELOW_PUBLICATION_FLOOR"

    candidate = build_watch_candidate(event, frame)
    candidate.metadata["tlbreak_watch_evidence"]["edge_unbroken"] = False
    broken_ok, broken_reason = tlbreak_native_watch_evidence(candidate)
    assert (broken_ok, broken_reason) == (False, "UNBROKEN_FRAME_PROOF_MISSING")
    broken = publication_decision(candidate, stage="alert")
    assert broken.allowed is False
    assert broken.reason == "SCORE_BELOW_PUBLICATION_FLOOR"
