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
