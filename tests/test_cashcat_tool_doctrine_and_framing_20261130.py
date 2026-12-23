"""CASHCAT 1H regression: wrong-side wedge tool and vertical framing.

Production evidence (read-only): CASHCATUSDT TECHCLASSIC was WEDGE_RISING,
observed UPPER/UP, but the doctrine side was LOWER/SHORT. That illegal LONG
used the opposite rail's old 0.04209 pivot as a stop under a 0.05172 entry and
created a clipped 46.75% three-target tool. Both defects are locked here.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from analysis.models import SignalCandidate


ENTRY = 0.05172
STOP = 0.04204791
TARGETS = [0.059780075, 0.06784015, 0.075900225]


def _cashcat(status: str = "APPROACHING") -> SignalCandidate:
    return SignalCandidate(
        signal_id="viva-CASHCAT-SW-TECHCLAS-11300203-BC1D",
        symbol="CASHCATUSDT", style="SWING", setup_code="TECHCLASSIC",
        setup_name="TechnoClassic Native Pattern Break",
        strategy_fa="test", direction="LONG", score=10, status=status,
        entry_zone_bottom=0.050311570707290844,
        entry_zone_top=0.05203425, planned_entry=ENTRY,
        sl=STOP, tp1=TARGETS[0], tp2=TARGETS[-1],
        rr_tp1=5 / 6, rr_tp2=2.5, bias="BULLISH",
        trigger_timeframe="1h",
        market={
            "asset_class": "CRYPTO", "universe_role": "CRYPTO",
            "native_crypto": True,
            "eligibility_schema": "OURBIT_NATIVE_ROLE_V1",
            "eligibility_proof": "INDEPENDENT_CRYPTO_WHITELIST",
        },
        metadata={
            "law_slug": "WEDGE_RISING",
            "viva_pattern": "WEDGE_RISING",
            "pattern_type": "WEDGE_RISING",
            "pattern_break_side": "LOWER",
            "observed_break_edge": "UPPER",
            "observed_break_direction": "UP",
            "break_edge": "UPPER",
            "break_direction": "UP",
            "counter_doctrine": True,
            "doctrine_direction": "SHORT",
            "technoclassic": {
                "kind": "break", "pattern": "WEDGE_RISING", "side": "upper",
            },
            "target_ladder": {
                "targets": list(TARGETS), "weights": [60, 20, 20],
                "path_pct": 46.75217517401393,
            },
            "confirmed_snapshot": {
                "entry": ENTRY, "sl": STOP, "targets": list(TARGETS),
                "weights": [60, 20, 20],
            },
            "stop_anchor": 0.04209,
            "stop_anchor_kind": "NATIVE_OPPOSITE_RAIL_LAST_PIVOT",
        },
        expires_at=(datetime.now(timezone.utc) + timedelta(hours=24)).isoformat(),
    )


def test_one_nature_break_side_is_fail_closed():
    from analysis.pattern_engine import pattern_break_doctrine_eligibility

    assert pattern_break_doctrine_eligibility(
        "WEDGE_RISING", "UPPER", "LONG") == (
            False, "WRONG_PATTERN_BREAK_EDGE:WEDGE_RISING:UPPER!=LOWER")
    assert pattern_break_doctrine_eligibility(
        "WEDGE_RISING", "LOWER", "SHORT")[0] is True
    assert pattern_break_doctrine_eligibility(
        "TRIANGLE_ASCENDING", "LOWER", "SHORT")[0] is False
    assert pattern_break_doctrine_eligibility(
        "TRIANGLE_ASCENDING", "UPPER", "LONG")[0] is True
    assert pattern_break_doctrine_eligibility(
        "TRIANGLE_DESCENDING", "UPPER", "LONG")[0] is False
    assert pattern_break_doctrine_eligibility(
        "TRIANGLE_DESCENDING", "LOWER", "SHORT")[0] is True


def test_persisted_cashcat_facts_are_rejected():
    from analysis.pattern_engine import candidate_pattern_doctrine_eligibility

    ok, reason = candidate_pattern_doctrine_eligibility(_cashcat())
    assert ok is False
    assert reason == "WRONG_PATTERN_BREAK_EDGE:WEDGE_RISING:UPPER!=LOWER"


def test_native_detector_path_cannot_emit_wrong_side_wedge(monkeypatch):
    import analysis.pattern_engine as pe
    import analysis.pattern_law as law
    import analysis.render_kit as render

    n = 60
    close = np.linspace(0.045, 0.052, n)
    frame = pd.DataFrame({
        "timestamp": pd.date_range("2026-11-27", periods=n, freq="1h"),
        "open": close - 0.0001, "high": close + 0.0003,
        "low": close - 0.0003, "close": close,
        "volume": np.full(n, 1_000_000.0),
    })
    upper = {"side": "HIGH", "slope": 0.00005, "intercept": 0.047,
             "points": [{"index": 20, "ts": str(frame.timestamp.iloc[20]),
                         "price": 0.048},
                        {"index": 50, "ts": str(frame.timestamp.iloc[50]),
                         "price": 0.050}]}
    lower = {"side": "LOW", "slope": 0.00007, "intercept": 0.040,
             "points": [{"index": 10, "ts": str(frame.timestamp.iloc[10]),
                         "price": 0.041},
                        {"index": 48, "ts": str(frame.timestamp.iloc[48]),
                         "price": 0.043}]}
    selected = {
        "type": "WEDGE_RISING", "law_slug": "WEDGE_RISING",
        "lines": [upper, lower], "select_state": "FRESH_BREAK",
        "break_state": "FRESH_BREAK", "break_direction": "UP",
        "break_side": "UPPER", "pid": "cashcat-wrong-side",
    }
    monkeypatch.setattr(render, "detect_patterns", lambda *a, **k: [selected])
    monkeypatch.setattr(law, "select_shape", lambda *a, **k: dict(selected))

    has_shape, events = pe._native_classic_shape_events(frame, "1h")
    assert has_shape is True
    assert events == []


def test_final_candidate_boundary_rejects_injected_wrong_side_event():
    import analysis.pattern_engine as pe

    event = {
        "state": pe.STATE_BREAK, "bars_since_break": 0,
        "pattern": "WEDGE_RISING", "side": "upper", "direction": "LONG",
    }
    assert pe._build_candidate(
        None, "SWING", event, None, None, "1h", "1h", None) is None


def test_runtime_retires_cashcat_before_market_fetch(monkeypatch):
    import main

    candidate = _cashcat()
    candidate.metadata["stage_b_chart_mid"] = 12345
    persisted = []
    released = []
    purged = []
    monkeypatch.setattr(main, "_persist_candidate_transition",
                        lambda cand, fingerprints: persisted.append(cand.status) or True)
    monkeypatch.setattr(main, "purge_candidate_alert_posts",
                        lambda cand: purged.append("education") or 1)
    monkeypatch.setattr(main, "purge_pro_watch_post",
                        lambda cand: purged.append("pro") or True)
    monkeypatch.setattr(main, "cancel_staged_confirmation",
                        lambda sid: released.append(("staged", sid)))
    monkeypatch.setattr(main, "release_symbol_lock",
                        lambda symbol, sid: released.append((symbol, sid)))
    monkeypatch.setattr(main, "get_market_bundle",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("wrong-doctrine row reached market fetch")))

    stats = main.monitor_candidates([candidate])
    assert stats["doctrine_retired"] == 1
    assert candidate.status == "CANCELLED"
    assert candidate.metadata["runtime_retired_reason"] == \
        "PATTERN_DOCTRINE_REJECTED"
    assert candidate.metadata["pattern_doctrine_reason"] == \
        "WRONG_PATTERN_BREAK_EDGE:WEDGE_RISING:UPPER!=LOWER"
    assert persisted == ["CANCELLED"]
    assert purged == ["education", "pro"]
    assert released


def test_publication_and_confirmation_persistence_block_cashcat():
    import bot.messages_v7 as messages
    from database.repository_v7 import save_confirmed_signal

    candidate = _cashcat()
    assert messages._publication_score_gate(candidate, "ready") is False
    candidate.status = "CONFIRMED"
    candidate.confirmed_at = datetime.now(timezone.utc).isoformat()
    with pytest.raises(ValueError, match="Pattern doctrine failed.*WRONG_PATTERN_BREAK_EDGE"):
        save_confirmed_signal(candidate)


def _fraction(lo: float, hi: float, value: float) -> float:
    return (np.log(value) - np.log(lo)) / (np.log(hi) - np.log(lo))


def test_cashcat_full_tool_fits_and_candles_are_parked_low():
    from bot.messages_v7 import _position_tool_y_window

    candle_lo, candle_hi = 0.03576, 0.05240
    lo, hi = _position_tool_y_window(
        0.034, 0.060, candle_lo, candle_hi,
        [STOP, ENTRY, *TARGETS], "LONG", log_space=True)

    assert lo < min(candle_lo, STOP)
    assert hi > TARGETS[-1]                 # TP3 is real canvas, never a sky pill
    assert _fraction(lo, hi, candle_hi) <= 0.60
    candle_share = _fraction(lo, hi, candle_hi) - _fraction(lo, hi, candle_lo)
    assert candle_share <= 0.58


def test_short_tool_uses_the_symmetric_lower_profit_space():
    from bot.messages_v7 import _position_tool_y_window

    candle_lo, candle_hi = 95.0, 110.0
    levels = [112.0, 105.0, 90.0, 82.0, 74.0]
    lo, hi = _position_tool_y_window(
        92.0, 112.0, candle_lo, candle_hi, levels, "SHORT", log_space=True)
    assert lo < min(levels)
    assert hi > max(candle_hi, max(levels))
    candle_low_fraction = _fraction(lo, hi, candle_lo)
    assert candle_low_fraction >= 0.40
