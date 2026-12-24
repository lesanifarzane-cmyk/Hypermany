"""Surgical regressions for the 2026-11-21 PINWALL/ALBROX repair."""
from __future__ import annotations

import pytest

from analysis.models import SignalCandidate


def _candidate(setup: str = "ALBROX", **metadata) -> SignalCandidate:
    md = {
        "atr": 1.0,
        "touched": True,
        "viva_breakout_line": 100.0,
        "break_direction": "UP",
    }
    md.update(metadata)
    return SignalCandidate(
        signal_id=f"{setup}-SURGICAL-1",
        symbol="TESTUSDT",
        style="SWING",
        setup_code=setup,
        setup_name="test",
        strategy_fa="آزمون",
        direction="LONG",
        score=8,
        status="APPROACHING",
        entry_zone_bottom=99.0,
        entry_zone_top=100.0,
        planned_entry=100.0,
        sl=98.4,
        tp1=103.0,
        tp2=104.0,
        rr_tp1=1.0,
        rr_tp2=2.0,
        bias="BULL",
        trigger_timeframe="1h",
        mandatory_gates={"zone": True},
        created_at="2026-09-21T05:11:54+00:00",
        metadata=md,
    )


def _foreign_band() -> dict:
    return {
        "kind": "WEDGE_FALLING",
        "lo": 98.0,
        "hi": 105.0,
        "slope_lo": 0.0,
        "slope_hi": 0.0,
        "ts_last": "2026-09-21 05:00",
        "tf_minutes": 60.0,
    }


def test_albrox_laneb_first_owned_close_ignores_foreign_render_band(monkeypatch):
    """A valid Lane-B zone break is final; an unrelated band cannot delay it."""
    import data.fetcher as fetcher
    from analysis.quality_engine import evaluate_confirmation
    from tests.test_round15_confirm_and_language import _frame

    monkeypatch.setattr(fetcher, "get_klines", lambda *_a, **_k: None)
    candidate = _candidate(
        albrox_lane="ALBROX_LANEB",
        albrox_trigger="ZONE_BREAK_RECLAIM",
        strategy_variant="ALBROX_ZONE",
        pattern_band=_foreign_band(),
    )

    ok, checked, reason = evaluate_confirmation(candidate, _frame([100.4, 100.5]))

    assert ok is True, reason
    assert checked.metadata.get("fast_break_bar")
    assert checked.metadata.get("confirm_level_used") == pytest.approx(100.0)
    assert checked.metadata.get("last_reject_code") != "INSIDE_PATTERN_NO_BREAK"


def test_albrox_first_edge_is_not_replaced_by_farther_major_line(monkeypatch):
    """ALBROX confirms its first owned edge instead of waiting for 102."""
    import data.fetcher as fetcher
    from analysis.quality_engine import evaluate_confirmation
    from tests.test_round15_confirm_and_language import _frame

    monkeypatch.setattr(fetcher, "get_klines", lambda *_a, **_k: None)
    candidate = _candidate(
        albrox_lane="ALBROX_LANEA",
        albrox_trigger="PATTERN_EDGE_BREAK",
        strategy_variant="ALBROX_PATTERN",
        viva_major_break_line=102.0,
    )

    ok, checked, reason = evaluate_confirmation(candidate, _frame([100.4, 100.5]))

    assert ok is True, reason
    assert checked.metadata.get("confirm_edge_source") != "MAJOR_TL"
    assert checked.metadata.get("albrox_major_line_warning") == pytest.approx(102.0)


@pytest.mark.parametrize("setup", ["TLBREAK", "TECHCLASSIC"])
def test_foreign_band_containment_remains_for_non_albrox_setups(monkeypatch, setup):
    """The ALBROX exemption must not leak into the two line-break setups."""
    import data.fetcher as fetcher
    from analysis.quality_engine import evaluate_confirmation
    from tests.test_round15_confirm_and_language import _frame

    monkeypatch.setattr(fetcher, "get_klines", lambda *_a, **_k: None)
    candidate = _candidate(setup, pattern_band=_foreign_band())

    ok, checked, _reason = evaluate_confirmation(candidate, _frame([100.4, 100.5]))

    assert ok is False
    assert checked.metadata.get("last_reject_code") == "INSIDE_PATTERN_NO_BREAK"


def test_albrox_wrong_break_direction_and_rejection_lane_are_not_bypassed(monkeypatch):
    """Only a valid owned close is exempt; direction and Lane-C laws survive."""
    import data.fetcher as fetcher
    from analysis.quality_engine import evaluate_confirmation
    from tests.test_round15_confirm_and_language import _frame

    monkeypatch.setattr(fetcher, "get_klines", lambda *_a, **_k: None)
    wrong_side = _candidate(
        albrox_lane="ALBROX_LANEB",
        albrox_trigger="ZONE_BREAK_RECLAIM",
        strategy_variant="ALBROX_ZONE",
        break_direction="DOWN",
        pattern_band=_foreign_band(),
    )
    ok, checked, _reason = evaluate_confirmation(wrong_side, _frame([100.4, 100.5]))
    assert ok is False
    assert checked.metadata.get("last_reject_code") == "BREAK_SIDE_MISMATCH"

    rejection = _candidate(
        albrox_lane="ALBROX_LANEC",
        albrox_trigger="ZONE_REJECTION",
        strategy_variant="ALBROX_REJECTION",
        rejection_scalp=True,
        viva_major_break_line=102.0,
        pattern_band=_foreign_band(),
    )
    ok, checked, _reason = evaluate_confirmation(rejection, _frame([100.4, 100.5]))
    assert ok is False
    assert checked.metadata.get("last_reject_code") == "WAIT_TOHOM_SCALP"

    # Even after its separate TOHOM requirement is met, Lane C retains both
    # the major-line upgrade and pattern containment; neither A/B exemption
    # may leak into the rejection lane.
    rejection.metadata["tohom"] = {"confirmed": True}
    ok, checked, _reason = evaluate_confirmation(rejection, _frame([100.4, 100.5]))
    assert ok is False
    assert checked.metadata.get("confirm_edge_source") == "MAJOR_TL"
    assert checked.metadata.get("last_reject_code") == "INSIDE_PATTERN_NO_BREAK"


def test_pinwall_quality_annotates_the_same_pinval_without_a_twin():
    from analysis.semantic_identity import semantic_key
    from analysis.setups_experimental import _annotate_pinwall_quality

    candidate = _candidate("PINVAL")
    candidate.signal_id = "viva-pinv-TESTUSDT-1h-2026-09-21 05:00"
    candidate.metadata.update({
        "pin_ts": "2026-09-21 05:00:00",
        "pin_high": 100.0,
        "pin_low": 97.6,
        "pin_shape": "HAMMER",
        "public_code": "VIVA-PINVAL-K123456",
    })
    before = semantic_key(candidate)
    original_id = candidate.signal_id
    original_score = candidate.score

    qualified = _annotate_pinwall_quality(
        candidate,
        67.0,
        {"anatomy": 28.0, "location": 22.0, "context": 10.0,
         "bias": 7.0, "total": 67.0},
        60.0,
    )

    assert qualified is True
    assert candidate.setup_code == "PINVAL"
    assert candidate.signal_id == original_id
    assert candidate.score == original_score
    assert candidate.metadata["public_code"] == "VIVA-PINVAL-K123456"
    assert candidate.metadata["pinwall_quality_qualified"] is True
    assert candidate.metadata["pinwall_quality_identity"] == "PINVAL"
    assert "pinwall_quality_promoted" not in candidate.metadata
    assert semantic_key(candidate) == before


def test_pinwall_classic_survives_below_quality_floor():
    from analysis.setups_experimental import _annotate_pinwall_quality

    candidate = _candidate("PINVAL")
    original_id = candidate.signal_id

    assert _annotate_pinwall_quality(
        candidate, 59.99, {"total": 59.99}, 60.0) is False
    assert candidate.setup_code == "PINVAL"
    assert candidate.signal_id == original_id
    assert candidate.metadata["pinwall_quality_qualified"] is False
    assert candidate.metadata["pinwall_quality_identity"] == "PINVAL"


def test_live_pin_detector_keeps_quality_winner_in_pinval_identity(monkeypatch):
    """The wired detector records quality without creating a second setup."""
    import dataclasses
    from pathlib import Path

    import pandas as pd

    import analysis.setups_experimental as setups
    import analysis.pinval as pinval
    import data.fetcher as fetcher
    from config import get_settings
    from data.fetcher import MarketBundle

    fixture_dir = (Path(__file__).parent / "fixtures" /
                   "regression_20261029" / "pin")
    trigger = pd.read_csv(fixture_dir / "K119619_ETCUSDT_15m.csv",
                          parse_dates=["timestamp"])
    context = pd.read_csv(
        fixture_dir / "pin_ETCUSDT_4h_context_to_20261028_0400.csv",
        parse_dates=["timestamp"],
    )
    frames = {"15m": trigger, "4h": context}
    settings = dataclasses.replace(
        get_settings(),
        full_scan_minutes=10**9,
        pinwall_quality_enabled=True,
        pinwall_quality_min_score=60.0,
        pinv_polarity_gate_enabled=False,
    )
    monkeypatch.setattr(setups, "get_settings", lambda: settings)
    monkeypatch.setattr(fetcher, "get_klines",
                        lambda _symbol, tf, *_a, **_k: frames.get(str(tf).lower(), trigger))
    monkeypatch.setattr(setups, "generate_viva_public_code",
                        lambda setup, *_a, **_k: f"VIVA-{setup}-K123456")
    monkeypatch.setattr(
        setups,
        "_pinwall_quality_score",
        lambda *_a, **_k: (
            67.0,
            {"anatomy": 28.0, "location": 22.0, "context": 10.0,
             "bias": 7.0, "total": 67.0},
        ),
    )
    # Keep this test focused on quality identity while satisfying the current
    # non-negotiable PINVAL admission boundary: one detector-owned independent
    # TRENDLINE with four real contacts.
    contact_indices = (5, 15, 25, 35)
    contact_price = float(trigger["low"].iloc[contact_indices[0]])
    strong_pattern = {
        "type": "TRENDLINE", "law_slug": "TRENDLINE",
        "law_valid": True, "geometry_owner": "PINVAL_NATIVE_ASSOCIATION",
        "pinval_owned": True, "pin_association": True,
        "lines": [{
            "side": "LOW", "slope": 0.0, "intercept": contact_price,
            "points": [
                {"index": contact_indices[0], "price": contact_price},
                {"index": contact_indices[-1], "price": contact_price},
            ],
            "touch_count": 4,
            "touch_evidence": [
                {"index": index, "price": contact_price}
                for index in contact_indices
            ],
        }],
    }
    association_calls = []
    monkeypatch.setattr(
        pinval, "associate_pin_pattern",
        lambda *_args, **_kwargs: association_calls.append(_kwargs) or strong_pattern)
    # Force a genuinely one-rail-only admission: no FVG/context zone and no
    # two-rail channel tuple may rescue the detector. The native 4-contact
    # association itself must make TL_SUPPORT reachable.
    monkeypatch.setattr(setups, "_channel_zone_geometry",
                        lambda _df: (None, "", 0.0, 0.0, None))
    monkeypatch.setattr(setups, "_unmitigated_fvg_edge",
                        lambda *_a, **_k: None)
    monkeypatch.setattr(setups, "_context_zone", lambda *_a, **_k: None)

    candidate = setups.detect_pinbar_zone(
        MarketBundle("ETCUSDT", frames, {}), "DAYTRADE")

    assert candidate is not None
    assert candidate.setup_code == "PINVAL"
    assert candidate.metadata["pinwall_quality_qualified"] is True
    assert candidate.metadata["pinwall_quality_identity"] == "PINVAL"
    assert candidate.metadata["pinwall_quality_total"] == pytest.approx(67.0)
    assert candidate.metadata["public_code"] == "VIVA-PINVAL-K123456"
    assert candidate.metadata["pin_zone_kind"] == "TL_SUPPORT"
    assert candidate.metadata["pinval_detected_pattern"] is not None
    assert len(candidate.metadata["pinval_detected_pattern"]["lines"]) == 1
    assert association_calls, "one-rail association must run before zone admission"
    assert setups.PINWALL_QUALITY_DETECTORS == []


def test_pinwallq_results_callback_filters_before_database_limit(monkeypatch):
    """A busy global journal may not make a low-volume setup look empty."""
    import bot.commands as commands
    import database.db as db

    observed = {}

    def _recent(limit, source=""):
        observed.update({"limit": limit, "source": source})
        return []

    monkeypatch.setattr(db, "get_recent_signals", _recent)
    monkeypatch.setattr(commands, "send_message", lambda *_a, **_k: None)

    commands.handle_setup_results("chat", "pinwallq")

    assert observed == {"limit": 80, "source": "PINWALLQ"}
