"""Surgical PINWALL pattern-association regressions (2026-11-24).

The setup may publish a real native one-rail trendline when the pin wick
actually touches its direction-consistent, 4+ contact boundary. It must never
complete a second rail, accept the opposite side, or turn remote/weak geometry
into a cosmetic pattern.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pinwall_pattern_20261123"
JCT_FIXTURES = (Path(__file__).resolve().parent / "fixtures" /
                "pinval_contact_recovery_20261128")


def _frame(n: int = 60) -> pd.DataFrame:
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=n, freq="1h"),
        "open": [100.0] * n,
        "high": [100.6] * n,
        "low": [99.4] * n,
        "close": [100.0] * n,
        "volume": [1_000.0] * n,
    })


def _trendline(side: str, level: float, contacts: int = 4) -> dict:
    evidence = [
        {"index": 8, "ts": "2026-01-01T08:00:00", "price": level},
        {"index": 21, "ts": "2026-01-01T21:00:00", "price": level},
        {"index": 34, "ts": "2026-01-02T10:00:00", "price": level},
        {"index": 48, "ts": "2026-01-03T00:00:00", "price": level},
    ][:contacts]
    return {
        "type": "TRENDLINE",
        "law_slug": "TRENDLINE",
        "law_valid": True,
        "near_break": True,
        "lines": [{
            "side": side,
            "slope": 0.0,
            "intercept": level,
            "points": evidence[:2],
            "touch_evidence": evidence,
            "touch_count": contacts,
            "validated_edge": True,
        }],
    }


def _frozen_gt_full_detector_candidate(monkeypatch):
    """Run PINVAL's real detector on the frozen GT one-rail production tape."""
    import dataclasses

    import analysis.setups_experimental as setups
    import data.fetcher as fetcher
    from config import get_settings
    from data.fetcher import MarketBundle

    # Keep the exact 200-bar detector tape. The fixture contains the reported
    # 2026-11-23 06:00 bearish pin and the native fitter's five-contact HIGH
    # trendline. Reusing it as context only supplies the detector's mandatory
    # 60-row higher-frame input; every competing location source is disabled
    # below, so context cannot authorize admission.
    trigger = pd.read_csv(
        FIXTURES / "GTUSDT_1h_2026-11-23_0600.csv",
        parse_dates=["timestamp"],
    ).tail(200).reset_index(drop=True)
    frames = {"1h": trigger, "1d": trigger.copy()}
    settings = dataclasses.replace(
        get_settings(),
        full_scan_minutes=10**9,
        pinwall_quality_enabled=True,
        pinv_polarity_gate_enabled=False,
    )
    monkeypatch.setattr(setups, "get_settings", lambda: settings)
    monkeypatch.setattr(
        fetcher, "get_klines",
        lambda _symbol, tf, *_a, **_k: frames.get(str(tf).lower(), trigger),
    )
    monkeypatch.setattr(
        setups, "generate_viva_public_code",
        lambda setup, *_a, **_k: f"VIVA-{setup}-GT0001",
    )
    # No FVG/context zone and no channel tuple may rescue this candidate. The
    # detector must call the unmocked native association and admit one rail.
    monkeypatch.setattr(
        setups, "_channel_zone_geometry",
        lambda _df: (None, "", 0.0, 0.0, None),
    )
    monkeypatch.setattr(setups, "_unmitigated_fvg_edge", lambda *_a, **_k: None)
    monkeypatch.setattr(setups, "_context_zone", lambda *_a, **_k: None)

    return setups.detect_pinbar_zone(
        MarketBundle("GTUSDT", frames, {}), "SWING")


def test_pinwall_accepts_only_strong_direction_consistent_single_trendline():
    from analysis.pinval import associate_pin_pattern

    frame = _frame()
    strong = associate_pin_pattern(
        frame, pin_index=len(frame) - 1, direction="SHORT",
        pin_low=99.4, pin_high=100.45, atr_value=1.0,
        patterns=[_trendline("HIGH", 100.5, contacts=4)],
    )
    assert strong is not None
    assert strong["type"] == "TRENDLINE"
    assert len(strong["lines"]) == 1  # no cosmetic second rail
    assert strong["lines"][0]["side"] == "HIGH"
    assert strong["geometry_owner"] == "PINVAL_NATIVE_ASSOCIATION"
    assert strong["pinval_owned"] is True
    assert strong["pin_association_kind"] == "SINGLE_VALIDATED_TRENDLINE"
    assert strong["pin_association_touch_atr"] == pytest.approx(0.05)

    weak = associate_pin_pattern(
        frame, pin_index=len(frame) - 1, direction="SHORT",
        pin_low=99.4, pin_high=100.45, atr_value=1.0,
        patterns=[_trendline("HIGH", 100.5, contacts=3)],
    )
    assert weak is None

    wrong_side = associate_pin_pattern(
        frame, pin_index=len(frame) - 1, direction="SHORT",
        pin_low=99.4, pin_high=100.45, atr_value=1.0,
        patterns=[_trendline("LOW", 100.5, contacts=4)],
    )
    assert wrong_side is None

    remote = associate_pin_pattern(
        frame, pin_index=len(frame) - 1, direction="SHORT",
        pin_low=99.4, pin_high=100.45, atr_value=1.0,
        patterns=[_trendline("HIGH", 102.0, contacts=4)],
    )
    assert remote is None


def test_frozen_production_replay_recovers_gt_line_but_invents_nothing_for_xrp_bb():
    from analysis.candle_counts import render_count
    from analysis.pinval import associate_pin_pattern

    cases = [
        {
            "fixture": "GTUSDT_1h_2026-11-23_0600.csv",
            "tf": "1h", "direction": "SHORT",
            "pin_low": 6.728, "pin_high": 6.9,
            "atr": 0.11171428571428572,
            "expected": "TRENDLINE",
        },
        {
            "fixture": "XRPUSDT_1h_2026-11-23_0600.csv",
            "tf": "1h", "direction": "SHORT",
            "pin_low": 0.9376, "pin_high": 0.9459,
            "atr": 0.0075642857142857135,
            "expected": None,
        },
        {
            "fixture": "BBUSDT_15m_2026-11-23_0630.csv",
            "tf": "15m", "direction": "LONG",
            "pin_low": 0.005024, "pin_high": 0.005065,
            "atr": 0.00003085714285714286,
            "expected": None,
        },
    ]

    for case in cases:
        full = pd.read_csv(FIXTURES / case["fixture"])
        frame = full.tail(render_count(case["tf"], 200)).reset_index(drop=True)
        got = associate_pin_pattern(
            frame, pin_index=len(frame) - 1,
            direction=case["direction"],
            pin_low=case["pin_low"], pin_high=case["pin_high"],
            atr_value=case["atr"],
        )
        if case["expected"] is None:
            assert got is None, case["fixture"]
            continue
        assert got is not None
        assert got["type"] == case["expected"]
        assert got["pin_association_kind"] == "SINGLE_VALIDATED_TRENDLINE"
        assert len(got["lines"]) == 1
        assert got["lines"][0]["side"] == "HIGH"
        assert max(
            int(got["lines"][0].get("touch_count") or 0),
            len(got["lines"][0].get("touch_evidence") or []),
        ) >= 4
        assert got["pin_association_touch_atr"] <= 0.75


def test_frozen_gt_one_rail_reaches_full_detector_without_a_rescue_zone(monkeypatch):
    """Regression for the detector-level blind spot, not just association."""
    from analysis.publication_policy import geometry_publication_decision

    candidate = _frozen_gt_full_detector_candidate(monkeypatch)

    assert candidate is not None
    assert candidate.setup_code == "PINVAL"
    assert candidate.signal_id == "viva-pinv-GTUSDT-1h-2026-11-23 06:00"
    assert candidate.direction == "SHORT"
    assert candidate.metadata["pin_zone_kind"] == "TL_RESIST"
    assert candidate.metadata["pin_authorizing_zone"] is None
    pattern = candidate.metadata["pinval_detected_pattern"]
    assert pattern["pin_association_kind"] == "SINGLE_VALIDATED_TRENDLINE"
    assert pattern["pin_association_side"] == "HIGH"
    assert pattern["lines"][0]["touch_count"] == 5
    assert len(pattern["lines"]) == 1
    assert len(candidate.metadata["owned_pattern"]["lines"]) == 1
    assert candidate.metadata["pinval_render_contract"] == "SETUP_OWNED_NATIVE_V2"
    assert geometry_publication_decision(
        candidate, stage="confirmation").allowed is True
    # Frozen detector numerics guard against a cosmetic admission-only fix.
    assert candidate.planned_entry == pytest.approx(6.764)
    assert candidate.sl == pytest.approx(7.052045)
    assert candidate.tp1 == pytest.approx(6.671333333333333)
    assert candidate.tp2 == pytest.approx(6.486)


def test_frozen_gt_one_rail_tohom_rebuilds_entry_stop_targets_and_rr(monkeypatch):
    """Replay detector → real TOHOM → immutable canonical execution package."""
    import analysis.tohom as tohom
    import main
    from analysis.publication_policy import minimum_reward_decision
    from analysis.quality_engine import (
        apply_confirmed_snapshot,
        canonicalize_confirmation_plan,
        freeze_confirmed_snapshot,
    )

    candidate = _frozen_gt_full_detector_candidate(monkeypatch)
    assert candidate is not None
    canonicalize_confirmation_plan(candidate)
    detector_stop = candidate.sl

    # Twenty-six pre-alert bars establish volume history. Exactly three CLOSED
    # post-alert 5m candles progress SHORT with rising volume and a power-candle
    # finish beyond the pin's own 6.728 edge. The final row is forming and main
    # must drop it before PINVAL's real TOHOM home sees the frame.
    candidate.created_at = "2026-11-23T06:00:30+00:00"
    candidate.confirmed_at = ""
    candidate.status = "APPROACHING"
    candidate.metadata.pop("technical_confirmation_complete", None)
    rows = [{
        "timestamp": stamp, "open": 6.77, "high": 6.78,
        "low": 6.75, "close": 6.76, "volume": 100.0,
    } for stamp in pd.date_range(
        "2026-11-23 03:55:00", periods=26, freq="5min")]
    for stamp, open_, close, volume in (
        ("2026-11-23 06:05:00", 6.76, 6.74, 120.0),
        ("2026-11-23 06:10:00", 6.75, 6.73, 140.0),
        ("2026-11-23 06:15:00", 6.74, 6.72, 160.0),
        ("2026-11-23 06:20:00", 6.72, 6.71, 170.0),  # forming
    ):
        rows.append({
            "timestamp": pd.Timestamp(stamp), "open": open_,
            "high": open_ + 0.003, "low": close - 0.003,
            "close": close, "volume": volume,
        })
    live = pd.DataFrame(rows)
    monkeypatch.setattr(main, "get_klines", lambda *_a, **_k: live)
    monkeypatch.setattr(tohom, "tohom_frame_tf", lambda _candidate: "5m")
    main._TOHOM_FETCH_BARS.clear()
    main._TOHOM_CLOSED_BARS.clear()

    stats = {}
    ok, got, reason = main._r62_tohom_attempt(candidate, 0.0, stats)
    assert ok is True and got is candidate
    assert "تأیید زودهنگام توهم" in reason
    assert stats == {"tohom_confirms": 1}
    assert candidate.metadata["tohom_owner"] == "PINVAL"
    assert candidate.metadata["tohom_policy"] == "PINVAL_PIN_EDGE_V1"
    assert candidate.metadata["tohom_subs"] == 3
    assert candidate.metadata["tohom_confirm_bar"] == "2026-11-23 06:15:00"
    assert candidate.metadata["tohom_confirm_close"] == pytest.approx(6.72)
    assert candidate.metadata["entry_source"] == "TOHOM_SUB_CLOSE"
    assert candidate.planned_entry == pytest.approx(6.72)
    assert candidate.sl == pytest.approx(detector_stop)

    snapshot = freeze_confirmed_snapshot(candidate, new_position_tool=True)
    ladder = candidate.metadata["target_ladder"]
    expected_targets = [
        6.443295833333333,
        6.166591666666666,
        5.8898875,
    ]
    assert candidate.sl == pytest.approx(7.052045)  # detector-owned, not clamped
    assert ladder["targets"] == pytest.approx(expected_targets)
    assert ladder["weights"] == [60.0, 20.0, 20.0]
    assert ladder["target_r"] == pytest.approx([5 / 6, 5 / 3, 2.5])
    assert ladder["final_reward_r"] == pytest.approx(2.5)
    assert ladder["minimum_reward_applied"] is True
    assert ladder["target_cap_overridden_for_min_r"] is True
    assert candidate.tp1 == pytest.approx(expected_targets[0])
    assert candidate.tp2 == pytest.approx(expected_targets[-1])
    assert candidate.rr_tp1 == pytest.approx(5 / 6)
    assert candidate.rr_tp2 == pytest.approx(2.5)
    assert snapshot["entry"] == pytest.approx(6.72)
    assert snapshot["sl"] == pytest.approx(7.052045)
    assert snapshot["targets"] == pytest.approx(expected_targets)
    assert len(snapshot["pinval_detected_pattern"]["lines"]) == 1
    # The detector-owned stop remains immutable, but its 2.5R path is 12.35%
    # from the TOHOM entry on a 1h plan.  The production horizon is 5%, so the
    # technically confirmed snapshot must remain analysis-only rather than
    # publishing an implausible target or moving the structural stop.
    decision = minimum_reward_decision(candidate, stage="confirmation")
    assert decision.allowed is False
    assert decision.reason == "STOP_TARGET_HORIZON_CONFLICT"

    # A later absorb/retry cannot revive detector-era RR or pre-TOHOM prices.
    candidate.planned_entry, candidate.sl = 1.0, 2.0
    candidate.tp1, candidate.tp2 = 3.0, 4.0
    candidate.rr_tp1, candidate.rr_tp2 = 99.0, 199.0
    assert apply_confirmed_snapshot(candidate) is True
    assert candidate.planned_entry == pytest.approx(6.72)
    assert candidate.sl == pytest.approx(7.052045)
    assert candidate.tp1 == pytest.approx(expected_targets[0])
    assert candidate.tp2 == pytest.approx(expected_targets[-1])
    assert candidate.rr_tp1 == pytest.approx(5 / 6)
    assert candidate.rr_tp2 == pytest.approx(2.5)


def test_frozen_jct_misses_stay_misses_because_nearby_lines_are_broken():
    """The two reported JCT pins may not revive historical geometry."""
    from analysis.candle_counts import render_count
    from analysis.pinval import associate_pin_pattern

    cases = [
        ("JCTUSDT_15m_to_2026-11-28_0030.csv", "15m", "LONG",
         0.001555, 0.001578, 1.82142857e-05),
        ("JCTUSDT_1h_to_2026-11-27_2200.csv", "1h", "LONG",
         0.001545, 0.001583, 3.59285714e-05),
    ]
    for fixture, tf, direction, pin_low, pin_high, atr_value in cases:
        full = pd.read_csv(JCT_FIXTURES / fixture)
        frame = full.tail(render_count(tf, 200)).reset_index(drop=True)
        got = associate_pin_pattern(
            frame, pin_index=len(frame) - 1, direction=direction,
            pin_low=pin_low, pin_high=pin_high, atr_value=atr_value,
        )
        assert got is None, fixture


def test_upstream_pin_location_geometry_rejects_two_contact_and_broken_rails(monkeypatch):
    """Close the detector-side bypass that ran before strict association."""
    import analysis.viva_tlbreak as viva
    from analysis.setups_experimental import _channel_zone_geometry

    frame = _frame(80)

    def line(side: str, *, touches: int, broken: bool):
        level = 101.0 if side == "HIGH" else 99.0
        return SimpleNamespace(
            side=side, slope=0.0, intercept=level, log_fit=False,
            log_slope=0.0, log_intercept=0.0,
            touch_count=touches, break_index=(70 if broken else None),
            points=tuple({"index": idx, "price": level}
                         for idx in ([8, 38, 68] if touches >= 3 else [8, 68])),
            price_at=lambda _idx, _level=level: _level,
        )

    monkeypatch.setattr(
        viva, "fit_validated_line",
        lambda _df, side, _cfg: line(side, touches=2, broken=False),
    )
    assert _channel_zone_geometry(frame) == (None, "", 0.0, 0.0, None)

    monkeypatch.setattr(
        viva, "fit_validated_line",
        lambda _df, side, _cfg: line(side, touches=3, broken=True),
    )
    assert _channel_zone_geometry(frame) == (None, "", 0.0, 0.0, None)


def test_recovered_trendline_reaches_the_principal_renderer_without_refit():
    from analysis.pinval import associate_pin_pattern, pinval_apply_render_contract
    from analysis.principal_geometry import detached_principal_patterns

    frame = _frame()
    associated = associate_pin_pattern(
        frame, pin_index=len(frame) - 1, direction="SHORT",
        pin_low=99.4, pin_high=100.45, atr_value=1.0,
        patterns=[_trendline("HIGH", 100.5, contacts=4)],
    )
    candidate = SimpleNamespace(metadata={
        "pinval_detected_pattern": associated,
        "pin_authorizing_zone": {
            "kind": "SUPPLY", "bottom": 100.2, "top": 100.8,
            "bias": "SUPPLY", "source": "FROZEN_TEST",
            "x0": 8, "ts0": "2026-01-01T08:00:00", "tf": "1h",
        },
        "pin_zone_bias": "SUPPLY",
    })
    pinval_apply_render_contract(candidate, frame)

    md = candidate.metadata
    assert md["principal_geometry_locked"] is True
    assert md["geometry_owner"] == "PINVAL_DETECTOR"
    assert len(md["render_patterns"]) == 1
    drawn = detached_principal_patterns(md)
    assert len(drawn) == 1
    assert drawn[0]["type"] == "TRENDLINE"
    assert len(drawn[0]["lines"]) == 1
    assert drawn[0]["lines"][0]["points"] == associated["lines"][0]["points"]
