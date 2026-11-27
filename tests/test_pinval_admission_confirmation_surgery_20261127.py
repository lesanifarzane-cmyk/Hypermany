"""PINVAL admission/confirmation ownership surgery — 2026-11-27."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd


def _candidate():
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        signal_id="pinval-surgery-1",
        symbol="SOLUSDT",
        setup_code="PINVAL",
        direction="LONG",
        trigger_timeframe="1h",
        score=9,
        status="APPROACHING",
        planned_entry=100.0,
        sl=98.0,
        tp1=104.0,
        metadata={"atr": 1.0},
        created_at=(now - timedelta(hours=1)).isoformat(timespec="seconds"),
        confirmed_at="",
    )


def test_pinval_admission_blocks_only_the_two_replayed_polarity_cohorts(monkeypatch):
    from analysis.pinval import pinval_admission_decision

    monkeypatch.delenv("PINVAL_POLARITY_ADMISSION_GUARD", raising=False)
    blocked = {
        ("15m", "LONG", "SUPPLY_FLIP"):
            "PINVAL_ADMISSION_15M_LONG_SUPPLY_FLIP",
        ("4h", "SHORT", "AT_SUPPLY"):
            "PINVAL_ADMISSION_4H_SHORT_AT_SUPPLY",
    }
    for key, code in blocked.items():
        verdict = pinval_admission_decision(*key)
        assert verdict["allowed"] is False
        assert verdict["code"] == code
        assert verdict["policy"] == "PINVAL_POLARITY_ADMISSION_V1"

    # Every nearest neighbour remains admitted: no blanket direction, TF, flip
    # or supply ban is smuggled into the setup.
    for key in (
        ("15m", "SHORT", "SUPPLY_FLIP"),
        ("1h", "LONG", "SUPPLY_FLIP"),
        ("15m", "LONG", "AT_DEMAND"),
        ("4h", "LONG", "AT_SUPPLY"),
        ("1h", "SHORT", "AT_SUPPLY"),
        ("4h", "SHORT", "DEMAND_FLIP"),
    ):
        assert pinval_admission_decision(*key)["allowed"] is True, key


def test_pinval_admission_has_a_surgical_kill_switch(monkeypatch):
    from analysis.pinval import pinval_admission_decision

    monkeypatch.setenv("PINVAL_POLARITY_ADMISSION_GUARD", "0")
    verdict = pinval_admission_decision("15m", "LONG", "SUPPLY_FLIP")
    assert verdict["allowed"] is True
    assert verdict["enabled"] is False
    assert verdict["code"] == ""


def test_detector_applies_admission_before_candidate_identity_construction():
    import inspect
    from analysis.setups_experimental import detect_pinbar_zone

    source = inspect.getsource(detect_pinbar_zone)
    policy = source.index("pinval_admission_decision")
    identity = source.index("candidate = SignalCandidate")
    assert policy < identity
    assert "PINVAL_ADMISSION_REJECTS" in source[policy:identity]
    assert "continue" in source[policy:identity]
    assert '"pin_admission_policy"' in source[identity:]
    assert '"pin_admission_key"' in source[identity:]


def test_pinval_admission_diagnostic_is_drainable():
    import analysis.setups_experimental as experimental

    experimental.PINVAL_ADMISSION_REJECTS.clear()
    experimental.PINVAL_ADMISSION_REJECTS["PINVAL_ADMISSION_TEST"] = 2
    assert experimental.drain_pinval_admission_rejects() == {
        "PINVAL_ADMISSION_TEST": 2}
    assert experimental.drain_pinval_admission_rejects() == {}


def test_pinval_tohom_home_uses_only_closed_bars_strictly_after_birth():
    from analysis.pinval import pinval_tohom_confirmation

    t0 = pd.Timestamp("2026-11-27 00:00:00")
    candidate = _candidate()
    candidate.created_at = (t0 + pd.Timedelta(minutes=2)).isoformat()
    candidate.score = 8  # normal lane: three eligible closed sub-candles
    candidate.metadata = {"pin_high": 100.0, "atr": 1.0}

    rows = []
    for stamp in pd.date_range(t0 - pd.Timedelta(minutes=125),
                               periods=25, freq="5min"):
        rows.append({"timestamp": stamp, "open": 99.0, "high": 99.2,
                     "low": 98.8, "close": 99.0, "volume": 100.0})
    # This strong candle was already open when the candidate was born. It must
    # not become evidence even though it closes later.
    rows.append({"timestamp": t0, "open": 99.0, "high": 101.2,
                 "low": 98.9, "close": 101.0, "volume": 100.0})
    rows.extend([
        {"timestamp": t0 + pd.Timedelta(minutes=5), "open": 100.2,
         "high": 100.9, "low": 99.8, "close": 100.5, "volume": 120.0},
        {"timestamp": t0 + pd.Timedelta(minutes=10), "open": 100.55,
         "high": 101.3, "low": 100.1, "close": 100.9, "volume": 150.0},
    ])
    first = pd.DataFrame(rows)
    ok, _, _ = pinval_tohom_confirmation(
        candidate, first, now=t0 + pd.Timedelta(minutes=15), sub_tf="5m")
    assert ok is False
    assert candidate.metadata["last_reject_code"] == "TOHOM_WAIT"

    # The third post-birth candle is supplied only after it has closed. It owns
    # the verdict and therefore owns both confirm_bar and confirm_close.
    second = pd.concat([first, pd.DataFrame([{
        "timestamp": t0 + pd.Timedelta(minutes=15), "open": 100.9,
        "high": 101.75, "low": 100.85, "close": 101.7, "volume": 220.0,
    }])], ignore_index=True)
    ok, got, reason = pinval_tohom_confirmation(
        candidate, second, now=t0 + pd.Timedelta(minutes=20), sub_tf="5m")
    assert ok is True, reason
    assert got.metadata["tohom_confirm_bar"] == "2026-11-27 00:15:00"
    assert got.metadata["tohom_confirm_close"] == 101.7
    assert got.metadata["tohom_owner"] == "PINVAL"


def test_pinval_tohom_home_preserves_generic_verdict_and_stamps_owner(monkeypatch):
    import analysis.tohom as tohom
    from analysis.pinval import pinval_tohom_confirmation

    candidate = _candidate()
    calls = []

    def proven_edge_verdict(cand, frame, **kwargs):
        calls.append((cand.signal_id, frame, kwargs))
        cand.metadata["tohom"] = 1
        return True, cand, "pin edge confirmed"

    monkeypatch.setattr(tohom, "evaluate_tohom_confirmation", proven_edge_verdict)
    frame = pd.DataFrame({"timestamp": [pd.Timestamp("2026-11-27 00:00:00")]})
    ok, got, reason = pinval_tohom_confirmation(
        candidate, frame, sub_tf="5m")

    assert ok is True and got is candidate and reason == "pin edge confirmed"
    assert calls and calls[0][2]["sub_tf"] == "5m"
    assert candidate.metadata["tohom_owner"] == "PINVAL"
    assert candidate.metadata["tohom_policy"] == "PINVAL_PIN_EDGE_V1"
    assert candidate.metadata["tohom_foreign_fallback"] is False


def test_live_tohom_listener_routes_pinval_through_its_home(monkeypatch):
    import analysis.pinval as pinval
    import analysis.tohom as tohom
    import main

    candidate = _candidate()
    start = pd.Timestamp("2026-11-27 00:00:00")
    live = pd.DataFrame({
        "timestamp": pd.date_range(start, periods=30, freq="1min"),
        "open": [100.0] * 30,
        "high": [101.0] * 30,
        "low": [99.0] * 30,
        "close": [100.5] * 30,
        "volume": [10.0] * 30,
    })
    routed = []

    monkeypatch.setattr(main, "get_klines", lambda *_a, **_k: live)
    monkeypatch.setattr(tohom, "tohom_frame_tf", lambda _candidate: "1d")

    def generic_must_not_run(*_args, **_kwargs):
        raise AssertionError("PINVAL bypassed its confirmation home")

    def owned(cand, closed, **kwargs):
        routed.append((cand.signal_id, len(closed), kwargs.get("sub_tf"),
                       pd.Timestamp(closed.timestamp.iloc[-1])))
        cand.metadata["tohom_confirm_close"] = 100.5
        cand.metadata["tohom_confirm_bar"] = str(closed.timestamp.iloc[-1])
        return True, cand, "owned confirmation"

    monkeypatch.setattr(tohom, "evaluate_tohom_confirmation", generic_must_not_run)
    monkeypatch.setattr(pinval, "pinval_tohom_confirmation", owned)
    main._TOHOM_FETCH_BARS.clear()
    main._TOHOM_CLOSED_BARS.clear()

    stats = {}
    ok, got, reason = main._r62_tohom_attempt(candidate, 0.0, stats)
    assert ok is True and got is candidate and reason == "owned confirmation"
    assert routed == [(candidate.signal_id, 29, "1d",
                       pd.Timestamp("2026-11-27 00:28:00"))]
    # 00:29 is the forming candle and never reached the PINVAL judge.
    assert routed[0][3] != pd.Timestamp(live.timestamp.iloc[-1])
    assert stats["tohom_confirms"] == 1
