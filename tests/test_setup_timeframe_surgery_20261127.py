"""Regression locks for the per-setup trigger-timeframe surgery."""
from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest

from analysis.models import SignalCandidate
from analysis.setup_timeframes import (
    FUTURES_SETUP_TRIGGER_TFS,
    detector_setup_code,
    setup_trigger_enabled,
    setup_trigger_tfs,
)


EXPECTED = {
    "TECHCLASSIC": ("15m", "1h", "4h"),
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
    assert setup_trigger_enabled("TECHCLASSIC", "2h") is False
    assert setup_trigger_enabled("ALBROX", "15m") is False
    assert setup_trigger_enabled("TLBREAK", "2h") is False
    assert setup_trigger_enabled("UNRELATED_SETUP", "30m") is True
    assert SPOT_TRIGGERS == ("4h", "1d", "3d", "1w")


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
        market={"asset_class": "CRYPTO", "universe_role": "CRYPTO",
                "native_crypto": True,
                "eligibility_schema": "OURBIT_NATIVE_ROLE_V1",
                "eligibility_proof": "INDEPENDENT_CRYPTO_WHITELIST"},
        metadata={},
        expires_at="2099-01-01T00:00:00+00:00",
    )


def test_boot_hygiene_retires_only_private_holds_on_retired_frames(monkeypatch):
    import main

    retired = _candidate("retired", "QUALITY_HOLD", "PINVAL", "30m")
    legal = _candidate("legal", "QUALITY_HOLD", "PINVAL", "1h")
    public = _candidate("public", "EDUCATIONAL", "PINVAL", "30m")
    persisted = []

    monkeypatch.setattr(main, "get_active_candidates",
                        lambda: [retired, legal, public])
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
    assert public.status == "EDUCATIONAL"  # existing public chain survives
