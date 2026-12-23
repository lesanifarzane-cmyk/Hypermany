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
        assert all(not setup_trigger_enabled(setup, tf)
                   for tf in ("1d", "3d", "1w"))
    assert setup_trigger_enabled("PINVAL", "30m") is False
    assert setup_trigger_enabled("TECHCLASSIC", "1d") is False
    assert setup_trigger_enabled("TECHCLASSIC", "15m") is False
    assert setup_detection_enabled("TECHCLASSIC", "15m") is True
    assert setup_detection_tfs("TECHCLASSIC") == ("15m", "1h", "4h")
    assert setup_trigger_enabled("TECHCLASSIC", "2h") is False
    assert setup_trigger_enabled("ALBROX", "15m") is False
    assert setup_trigger_enabled("TLBREAK", "2h") is False
    assert setup_trigger_tfs("GRAND") == ()
    assert setup_trigger_enabled("GRAND", "1d") is False
    assert setup_detection_enabled("GRAND", "1d") is False
    assert setup_trigger_enabled("UNRELATED_SETUP", "30m") is True
    assert SPOT_TRIGGERS == ("4h", "1d", "3d", "1w")


def test_futures_daily_is_context_only_and_spot_daily_grid_is_preserved(monkeypatch):
    import main
    import analysis.setups_v7 as setups
    import analysis.quality_engine as quality
    from analysis import tiered_scan
    from analysis.spot_engine import SPOT_TRIGGERS, spot_fetch_limits

    assert "1d" not in tiered_scan.SETUP_TRIGGER_TFS
    assert "1d" in tiered_scan.BIAS_TFS
    assert "1d" not in main._DISCOVERY_TRIGGER_TFS
    assert main._discovery_detection_tfs(("1d",)) == ()
    assert "1d" in main._discovery_detection_tfs(("1h",))
    # Retain the serialized legacy profile for old chains, but never call its
    # detector from either full or incremental analysis.
    assert setups.TIMEFRAME_PROFILES["GRAND"] == ("1d", "4h", "1d")
    grand_calls = []
    monkeypatch.setattr(quality, "scan_setups",
                        lambda *args, **kwargs: grand_calls.append(args))
    assert quality.GrandEngine().scan(object()) == []
    assert quality.GrandEngine().scan(object(), trigger_tfs=("1d",)) == []
    detector_calls = []
    monkeypatch.setattr(setups, "_active_detectors",
                        lambda: detector_calls.append("GRAND") or [])
    assert setups.scan_setups(object(), "GRAND") == []
    assert grand_calls == [] and detector_calls == []
    assert SPOT_TRIGGERS == ("4h", "1d", "3d", "1w")
    assert spot_fetch_limits()["1d"] == 800


def test_daily_context_view_is_a_direct_tape_for_each_market_category(monkeypatch):
    import pandas as pd
    from data import fetcher

    calls = []

    def fake_klines(symbol, timeframe, limit, *, closed_only=True, category="linear"):
        calls.append((symbol, timeframe, limit, category, closed_only))
        return pd.DataFrame({
            "timestamp": [pd.Timestamp("2026-12-11", tz="UTC")],
            "open": [100.0], "high": [101.0], "low": [99.0],
            "close": [100.5], "volume": [10.0],
        })

    monkeypatch.setattr(fetcher, "get_klines", fake_klines)
    futures = fetcher.get_market_bundle(
        "TESTUSDT", ("1d",), limits={"1d": 300}, category="linear")
    spot = fetcher.get_market_bundle(
        "TESTUSDT", ("1d",), limits={"1d": 800}, category="spot")

    assert futures.get("1d") is not None and len(futures.get("1d")) == 1
    assert spot.get("1d") is not None and len(spot.get("1d")) == 1
    assert [(row[1], row[3], row[2]) for row in calls] == [
        ("1d", "linear", 300), ("1d", "spot", 800)]
    assert all(row[4] is True for row in calls)


def test_daily_is_rejected_at_legacy_and_immediate_futures_mint_boundaries(monkeypatch):
    import analysis.quality_engine as quality
    import analysis.setups_v7 as setups
    import analysis.pattern_engine as patterns
    import analysis.prebreak_lane as prebreak
    import analysis.engine_perp as legacy_perp
    import analysis.setups_experimental as experimental

    # Instant analysis is scan_bundle(); even an accidentally 1d-labelled
    # engine result is vetoed at detect_bundle's futures boundary.
    bad_daily = SimpleNamespace(trigger_timeframe="1d", style="SWING")
    bad_grand = SimpleNamespace(trigger_timeframe="4h", style="GRAND")
    monkeypatch.setattr(quality, "_live_styles", lambda: ["SWING"])
    monkeypatch.setattr(quality, "ENGINES", {
        "SWING": SimpleNamespace(scan=lambda _bundle: [bad_daily, bad_grand])
    })
    assert quality.detect_bundle(object()) == []

    # An explicit legacy GRAND instant/full scan is also an empty result.
    monkeypatch.setattr(quality, "_live_styles", lambda: ["GRAND"])
    monkeypatch.setattr(quality, "ENGINES", {"GRAND": quality.GrandEngine()})
    monkeypatch.setattr(quality, "enrich_bundle_candidates",
                        lambda _bundle, candidates: list(candidates))
    assert quality.scan_bundle(object()) == []

    # The shared v7 candidate constructor and the old standalone TechClassic
    # detector both fail closed before they ask the bundle for a daily tape.
    assert setups._base_candidate(
        bundle=object(), style="SWING", setup_code="PINVAL", direction="LONG",
        context_tf="4h", trigger_tf="1d", context={}, poi={}, impulse={},
        special_evidence=None, special_gate_name="", special_gate_value=True,
    ) is None
    assert setups._base_candidate(
        bundle=object(), style="GRAND", setup_code="GRAND", direction="LONG",
        context_tf="1d", trigger_tf="4h", context={}, poi={}, impulse={},
        special_evidence=None, special_gate_name="", special_gate_value=True,
    ) is None
    monkeypatch.setattr(patterns, "_s",
                        lambda: SimpleNamespace(technoclassic_enabled=True))
    assert patterns.detect_technoclassic(object(), "GRAND") is None
    assert experimental.detect_pattern_1234(object(), "GRAND") is None
    assert experimental.detect_viva_tlbreak(object(), "GRAND") is None
    assert experimental.detect_trendline_breakout(object(), "GRAND") is None
    assert experimental.detect_pinbar_zone(object(), "GRAND") is None
    assert experimental._albrox_zone_lane(object(), "GRAND") is None

    # Pre-break watches and the old stage-2 futures report are independent
    # candidate/report builders, so protect their direct call surfaces too.
    with pytest.raises(ValueError, match="retired futures pre-break trigger"):
        prebreak.build_watch_candidate({"setup": "PINVAL", "tf": "1d"})
    with pytest.raises(ValueError, match="retired futures pre-break trigger"):
        prebreak.build_watch_candidate({"setup": "GRAND", "tf": "4h"})
    assert legacy_perp.analyze(None, "1d", "TECHCLASSIC") is None
    assert legacy_perp.BRANDS["TECHCLASSIC"]["pat_tf"] != "1d"


def test_optional_legacy_techclassic_preview_never_scans_daily_pattern(monkeypatch):
    from analysis import pattern_engine as patterns
    from data import fetcher

    pattern_tfs = []
    fetch_tfs = []
    frame = pd.DataFrame({
        "timestamp": pd.date_range("2026-12-01", periods=80, freq="h", tz="UTC"),
        "open": [100.0] * 80, "high": [101.0] * 80,
        "low": [99.0] * 80, "close": [100.5] * 80,
        "volume": [10.0] * 80,
    })
    monkeypatch.setattr(patterns, "_s", lambda: SimpleNamespace(
        technoclassic_enabled=True, technoclassic_preview_alerts=True,
        technoclassic_pattern_tfs="1d,4h"))

    def fake_klines(_symbol, tf, _limit, **_kwargs):
        fetch_tfs.append(tf)
        return frame.copy()

    monkeypatch.setattr(fetcher, "get_klines", fake_klines)
    monkeypatch.setattr(patterns, "evaluate_prebreak",
                        lambda _symbol, _pattern, _trigger, tf, **_kw:
                        pattern_tfs.append(tf) or [])
    bundle = SimpleNamespace(symbol="TESTUSDT", ticker={}, get=lambda _tf: None)
    result = patterns.send_prebreak_alerts(bundle)

    assert result == {"near": 0, "ready": 0, "sent": 0}
    assert pattern_tfs == ["4h"]
    assert "1d" not in fetch_tfs

    # A direct legacy publisher call also cannot create a new daily chain; the
    # early guard runs before chart fetch, while a live old chain can still be
    # updated through the existing path.
    import bot.messages_v7 as messages
    from database import bot_kv
    monkeypatch.setattr(messages, "techclassic_preview_enabled", lambda: True)
    monkeypatch.setattr(bot_kv, "get_json", lambda _key, _default=None: {})
    monkeypatch.setattr(fetcher, "get_klines",
                        lambda *_a, **_kw: pytest.fail("daily preview fetched a tape"))
    assert messages.send_technoclassic_preview({
        "symbol": "TESTUSDT", "pattern_tf": "1d", "pattern": "LEGACY_DAILY",
    }) is False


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
    daily = _candidate("daily", "QUALITY_HOLD", "PINVAL", "1d")
    private_tc = _candidate("private-tc", "QUALITY_HOLD", "TECHCLASSIC", "15m")
    from analysis.setup_timeframes import mark_techclassic_private_15m
    assert mark_techclassic_private_15m(private_tc) is True
    public = _candidate("public", "EDUCATIONAL", "PINVAL", "30m")
    persisted = []

    monkeypatch.setattr(main, "get_active_candidates",
                        lambda: [retired, legal, daily, private_tc, public])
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

    assert stats["disabled_tf_quality_hold"] == 2
    assert persisted == [
        ("retired", "EXPIRED", "QUALITY_HOLD_TRIGGER_TIMEFRAME_RETIRED"),
        ("daily", "EXPIRED", "QUALITY_HOLD_TRIGGER_TIMEFRAME_RETIRED"),
    ]
    assert legal.status == "QUALITY_HOLD"
    assert daily.status == "EXPIRED"  # daily is not a Setup trigger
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
