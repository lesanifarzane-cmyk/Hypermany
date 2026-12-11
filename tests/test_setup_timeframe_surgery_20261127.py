"""Regression locks for the per-setup trigger-timeframe surgery."""
from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest

from analysis.models import SignalCandidate
from analysis.setup_timeframes import (
    FUTURES_SETUP_TRIGGER_TFS,
    detector_setup_code,
    setup_detection_enabled,
    setup_detection_tfs,
    setup_trigger_enabled,
    setup_trigger_tfs,
)


EXPECTED = {
    "TECHCLASSIC": ("1h", "4h"),
    "PINVAL": ("15m", "1h", "4h"),
    "ALBROX": ("30m", "1h", "2h", "4h"),
    "TLBREAK": ("30m", "1h", "4h"),
}


def test_exact_per_setup_contract_and_spot_is_untouched():
    from analysis.spot_engine import SPOT_TRIGGERS

    assert FUTURES_SETUP_TRIGGER_TFS == EXPECTED
    for setup, timeframes in EXPECTED.items():
        assert setup_trigger_tfs(setup) == timeframes
        assert all(setup_trigger_enabled(setup, tf) for tf in timeframes)
    assert setup_trigger_enabled("PINVAL", "30m") is False
    assert setup_trigger_enabled("TECHCLASSIC", "15m") is False
    assert setup_detection_enabled("TECHCLASSIC", "15m") is True
    assert setup_detection_tfs("TECHCLASSIC") == ("15m", "1h", "4h")
    assert setup_trigger_enabled("TECHCLASSIC", "2h") is False
    assert setup_trigger_enabled("ALBROX", "15m") is False
    assert setup_trigger_enabled("TLBREAK", "2h") is False
    assert setup_trigger_enabled("UNRELATED_SETUP", "30m") is True
    assert SPOT_TRIGGERS == ("4h", "1d", "3d", "1w")


def test_techclassic_15m_publication_can_be_rolled_back_by_one_switch(monkeypatch):
    monkeypatch.setenv("VIVA_TECHCLASSIC_15M_GOLDEN_ONLY", "0")
    assert setup_trigger_tfs("TECHCLASSIC") == ("15m", "1h", "4h")
    assert setup_trigger_enabled("TECHCLASSIC", "15m") is True
    assert setup_detection_tfs("TECHCLASSIC") == ("15m", "1h", "4h")


def test_active_detector_names_resolve_to_their_own_family():
    assert detector_setup_code("detect_technoclassic") == "TECHCLASSIC"
    assert detector_setup_code("detect_pinbar_zone") == "PINVAL"
    assert detector_setup_code("detect_albrox") == "ALBROX"
    assert detector_setup_code("detect_trendline_breakout") == "TLBREAK"
    assert detector_setup_code("detect_unrelated") == ""


@pytest.mark.parametrize(
    ("trigger_tf", "expected_called"),
    [
        ("15m", {"detect_technoclassic", "detect_pinbar_zone", "detect_unrelated"}),
        ("30m", {"detect_albrox", "detect_trendline_breakout", "detect_unrelated"}),
        ("1h", {"detect_technoclassic", "detect_pinbar_zone", "detect_albrox",
                "detect_trendline_breakout", "detect_unrelated"}),
        ("2h", {"detect_albrox", "detect_unrelated"}),
        ("4h", {"detect_technoclassic", "detect_pinbar_zone", "detect_albrox",
                "detect_trendline_breakout", "detect_unrelated"}),
        ("1d", {"detect_unrelated"}),
    ],
)
def test_scan_funnel_invokes_only_setup_owners_licensed_on_profile(
        monkeypatch, trigger_tf, expected_called):
    import analysis.setups_v7 as setups

    called = []

    def detector(name):
        def _fn(bundle, style):
            called.append(name)
            return None
        _fn.__name__ = name
        return _fn

    detectors = [detector(name) for name in (
        "detect_technoclassic", "detect_pinbar_zone", "detect_albrox",
        "detect_trendline_breakout", "detect_unrelated")]
    monkeypatch.setattr(setups, "_active_detectors", lambda: detectors)
    monkeypatch.setattr(setups, "timeframe_profile",
                        lambda _style: ("1d", "4h", trigger_tf))

    assert setups.scan_setups(SimpleNamespace(symbol="TESTUSDT"), "SWING") == []
    assert set(called) == expected_called


def test_pinwall_detector_reads_only_the_outer_profiles_trigger(monkeypatch):
    import analysis.setups_experimental as experimental

    frame = pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=60, freq="1h"),
        "open": [100.0] * 60,
        "high": [101.0] * 60,
        "low": [99.0] * 60,
        "close": [100.0] * 60,
        "volume": [10.0] * 60,
    })

    class Bundle:
        symbol = "TESTUSDT"

        def __init__(self):
            self.asked = []

        def get(self, tf):
            self.asked.append(tf)
            return frame if tf == "1d" else None

    bundle = Bundle()
    monkeypatch.setattr(experimental, "timeframe_profile",
                        lambda _style: ("1d", "4h", "1h"))

    assert experimental.detect_pinbar_zone(bundle, "SWING") is None
    assert "1h" in bundle.asked
    assert not ({"30m", "2h", "4h"} & set(bundle.asked))
    assert experimental.PINVAL_TF_BY_STYLE == {
        "SWING": ("1h", "4h"), "DAYTRADE": ("15m",), "SCALP": ()}


def _candidate(signal_id: str, status: str, setup: str, tf: str) -> SignalCandidate:
    return SignalCandidate(
        signal_id=signal_id,
        symbol="TESTUSDT",
        style="SWING",
        setup_code=setup,
        setup_name=setup,
        strategy_fa=setup,
        direction="LONG",
        score=9,
        status=status,
        entry_zone_bottom=99.0,
        entry_zone_top=100.0,
        planned_entry=100.0,
        sl=98.0,
        tp1=104.0,
        tp2=106.0,
        rr_tp1=2.0,
        rr_tp2=3.0,
        bias="BULLISH",
        trigger_timeframe=tf,
        mandatory_gates={"geometry": True},
        market={"asset_class": "CRYPTO", "universe_role": "CRYPTO",
                "native_crypto": True,
                "eligibility_schema": "OURBIT_NATIVE_ROLE_V1",
                "eligibility_proof": "INDEPENDENT_CRYPTO_WHITELIST"},
        metadata={},
        expires_at="2099-01-01T00:00:00+00:00",
    )


def test_private_techclassic_15m_keeps_lower_confirmation_frame(monkeypatch):
    import main
    from analysis.setup_timeframes import mark_techclassic_private_15m

    candidate = _candidate(
        "private-confirm-frame", "QUALITY_HOLD", "TECHCLASSIC", "15m")
    assert mark_techclassic_private_15m(candidate) is True
    now = pd.Timestamp.now(tz="UTC").floor("min").tz_localize(None)
    frame = pd.DataFrame({
        "timestamp": pd.date_range(end=now, periods=30, freq="1min"),
        "open": [100.0] * 30, "high": [101.0] * 30,
        "low": [99.0] * 30, "close": [100.0] * 30,
        "volume": [10.0] * 30,
    })
    requested = []
    main._SEEN_CLOSED.clear()
    monkeypatch.setattr(main, "_tf_fetch_window", lambda _tf: True)
    monkeypatch.setattr(
        main, "get_klines",
        lambda _symbol, tf, *_a, **_k: requested.append(tf) or frame)

    frames = main._candidate_market_frames([candidate])
    assert candidate.metadata["confirm_tf"] == "5m"
    assert {"5m", "15m"}.issubset(set(requested))
    assert (candidate.symbol, "5m") in frames


def test_boot_hygiene_retires_only_private_holds_on_retired_frames(monkeypatch):
    import main

    retired = _candidate("retired", "QUALITY_HOLD", "PINVAL", "30m")
    legal = _candidate("legal", "QUALITY_HOLD", "PINVAL", "1h")
    private_tc = _candidate("private-tc", "QUALITY_HOLD", "TECHCLASSIC", "15m")
    from analysis.setup_timeframes import mark_techclassic_private_15m
    assert mark_techclassic_private_15m(private_tc) is True
    public = _candidate("public", "EDUCATIONAL", "PINVAL", "30m")
    persisted = []

    monkeypatch.setattr(main, "get_active_candidates",
                        lambda: [retired, legal, private_tc, public])
    monkeypatch.setattr(main, "_candidate_persist_fingerprint",
                        lambda candidate: candidate.signal_id)
    monkeypatch.setattr(main, "_backfill_quality_hold_expiry",
                        lambda candidate, now=None: False)
    monkeypatch.setattr(main, "is_expired", lambda candidate: False)

    def persist(candidate, fingerprints):
        persisted.append((candidate.signal_id, candidate.status,
                          candidate.metadata.get("runtime_retired_reason")))
        return True

    monkeypatch.setattr(main, "_persist_candidate_transition", persist)
    stats = main._retire_private_runtime_backlog()

    assert stats["disabled_tf_quality_hold"] == 1
    assert persisted == [(
        "retired", "EXPIRED", "QUALITY_HOLD_TRIGGER_TIMEFRAME_RETIRED")]
    assert legal.status == "QUALITY_HOLD"
    assert private_tc.status == "QUALITY_HOLD"  # detector-only GOLDEN lane survives
    assert public.status == "EDUCATIONAL"  # existing public chain survives


def _private_confirmed_candidate(tier: str) -> SignalCandidate:
    from analysis.setup_timeframes import mark_techclassic_private_15m

    candidate = _candidate(
        f"private-{tier.lower() or 'plain'}", "QUALITY_HOLD",
        "TECHCLASSIC", "15m")
    assert mark_techclassic_private_15m(candidate) is True
    candidate.confirmed_at = "2026-10-19T12:00:00+00:00"
    candidate.metadata.update({
        "atr": 1.0,
        "confirm_tf": "5m",
        "technical_confirmation_complete": True,
        "signal_tier": tier,
        "confirmed_snapshot": {
            "entry": 100.0, "sl": 98.0,
            "targets": [103.0, 104.0, 106.0],
            "weights": [60, 20, 20],
            "confirmed_at": candidate.confirmed_at,
        },
        "target_ladder": {
            "entry": 100.0, "original_sl": 98.0,
            "targets": [103.0, 104.0, 106.0],
            "weights": [60, 20, 20],
        },
    })
    return candidate


def _patch_private_confirmation_monitor(monkeypatch, main, candidate, *,
                                        reserve, events):
    frame = pd.DataFrame({
        "timestamp": pd.date_range("2026-10-19T10:00:00Z", periods=60, freq="5min"),
        "open": [99.8] * 60, "high": [100.1] * 60,
        "low": [99.6] * 60, "close": [99.9] * 60,
        "volume": [10.0] * 60,
    })
    market = (frame, frame, 99.9)
    monkeypatch.setattr(main, "universe_market_eligibility", lambda *_a, **_k: (True, ""))
    monkeypatch.setattr(
        main, "candidate_pattern_doctrine_eligibility",
        lambda *_a, **_k: (True, ""))
    monkeypatch.setattr(main, "is_expired", lambda _candidate: False)
    monkeypatch.setattr(main, "is_invalidated", lambda *_a, **_k: False)
    monkeypatch.setattr(
        main, "_candidate_market_frames",
        lambda *_a, **_k: {
            (candidate.symbol, "5m"): market,
            (candidate.symbol, "15m"): market,
        })
    monkeypatch.setattr(main, "_live_price_map", lambda: {candidate.symbol: 99.9})
    monkeypatch.setattr(main, "_persist_candidate_transition", lambda *_a, **_k: True)
    monkeypatch.setattr(main, "update_symbol_lock", lambda *_a, **_k: True)
    monkeypatch.setattr(main, "release_symbol_lock", lambda *_a, **_k: True)
    monkeypatch.setattr(
        main, "cancel_staged_confirmation",
        lambda *_a, **_k: events.append("cancel-stage") or True)
    monkeypatch.setattr(
        main, "send_candidate_cancelled",
        lambda *_a, **_k: events.append("cancel-message") or True)
    monkeypatch.setattr(main, "reserve_public_code", reserve)
    monkeypatch.setattr(
        main, "save_confirmed_signal",
        lambda item: events.append("stage") or True)
    monkeypatch.setattr(main, "is_confirmation_published", lambda _sid: False)
    monkeypatch.setattr(
        main, "_send_confirmed_with_cadence",
        lambda item, frame: events.append("send") or True)
    monkeypatch.setattr(
        main, "mark_confirmation_published",
        lambda _sid: events.append("commit") or True)
    monkeypatch.setattr(main, "record_telegram_event", lambda *_a, **_k: 0)
    monkeypatch.setattr(main, "set_pro_message_id", lambda *_a, **_k: None)

    from analysis import quality_engine, techclassic
    from analysis import publication_policy
    from database import repository_v7
    from bot import messages_v7

    monkeypatch.setattr(
        techclassic, "tc_apply_terminal_geometry_veto",
        lambda _candidate: (True, "", ""))
    monkeypatch.setattr(quality_engine, "enforce_confirmed_snapshot", lambda _c: None)
    monkeypatch.setattr(
        quality_engine, "freeze_confirmed_snapshot", lambda *_a, **_k: {})
    monkeypatch.setattr(repository_v7, "recent_geometry_duplicate", lambda *_a, **_k: False)
    monkeypatch.setattr(
        publication_policy, "confirmation_timing_decision",
        lambda *_a, **_k: SimpleNamespace(
            allowed=True, reason="", entry=100.0, live=99.9,
            gap_pct=0.001, gap_atr=0.1, direction="LONG"))
    monkeypatch.setattr(
        publication_policy, "minimum_reward_decision",
        lambda *_a, **_k: SimpleNamespace(
            allowed=True, reason="", reward_r=3.0, minimum_r=2.5))
    monkeypatch.setattr(messages_v7, "send_verdict_reply", lambda *_a, **_k: True)


def test_private_techclassic_first_non_golden_confirmation_is_silent_terminal(
        monkeypatch):
    import main

    candidate = _private_confirmed_candidate("")
    events = []

    def reserve(_candidate):
        events.append("reserve")
        return "SHOULD-NOT-HAPPEN"

    _patch_private_confirmation_monitor(
        monkeypatch, main, candidate, reserve=reserve, events=events)
    stats = main.monitor_candidates([candidate])

    assert candidate.status == "CANCELLED"
    assert candidate.metadata["confirmation_consumed"] is True
    assert candidate.metadata["techclassic_private_terminal_reason"] == \
        "FIRST_VALID_CONFIRMATION_NOT_GOLDEN"
    assert "public_code" not in candidate.metadata
    assert stats["techclassic_15m_non_golden_suppressed"] == 1
    assert events == ["cancel-stage"]  # no Telegram cancellation, identity or staging


def test_private_techclassic_golden_confirmation_stages_before_publication(
        monkeypatch):
    import main

    candidate = _private_confirmed_candidate("GOLDEN")
    events = []

    def reserve(item):
        assert "public_code" not in item.metadata
        events.append("reserve")
        item.metadata["public_code"] = "VIVA-TECE-T123456"
        return item.metadata["public_code"]

    _patch_private_confirmation_monitor(
        monkeypatch, main, candidate, reserve=reserve, events=events)
    stats = main.monitor_candidates([candidate])

    assert events == ["reserve", "stage", "send", "commit"]
    assert candidate.status == "CONFIRMED"
    assert candidate.metadata["confirmation_sent"] is True
    assert candidate.metadata["public_code"] == "VIVA-TECE-T123456"
    assert candidate.metadata["publish_score"] == 9
    assert "techclassic_private_golden_release_pending" not in candidate.metadata
    assert stats["confirmed"] == 1


def test_private_techclassic_golden_identity_failure_retries_without_publication(
        monkeypatch):
    import main

    candidate = _private_confirmed_candidate("GOLDEN")
    events = []

    def reserve(_candidate):
        events.append("reserve")
        raise RuntimeError("registry unavailable")

    _patch_private_confirmation_monitor(
        monkeypatch, main, candidate, reserve=reserve, events=events)
    stats = main.monitor_candidates([candidate])

    assert events == ["reserve"]
    assert candidate.status == "QUALITY_HOLD"
    assert candidate.metadata["technical_confirmation_complete"] is True
    assert "public_code" not in candidate.metadata
    assert candidate.metadata["techclassic_private_golden_release_pending"] is True
    assert candidate.metadata["publication_retry_after"]
    assert "registry unavailable" in candidate.metadata["publication_last_error"]
    assert stats["techclassic_15m_golden_release_retry"] == 1
