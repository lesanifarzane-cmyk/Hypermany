from __future__ import annotations

from decimal import Decimal

import pandas as pd

from analysis.models import SignalCandidate
from data.fetcher import MarketBundle
from smart_money.aggregate import open_cohorts
from smart_money.albrox import (
    build_best_candidate, fetch_hyperliquid_bundle, fetch_ourbit_bundle,
    fetch_smart_money_bundle, render_viva_chart,
)
from smart_money.models import PositionState


def _frame(tf, *, bars=80):
    freq = {"1h": "h", "4h": "4h", "1d": "D"}[tf]
    stamps = pd.date_range("2026-01-01", periods=bars, freq=freq)
    return pd.DataFrame({
        "timestamp": stamps, "open": [100.0] * bars,
        "high": [102.0] * bars, "low": [98.0] * bars,
        "close": [101.0] * bars, "volume": [1.0] * bars,
    })


def _cohort():
    positions = [
        PositionState(wallet=f"0x{i}", asset="BTC", market="PERP",
                      signed_size=Decimal("1"),
                      entry_price=Decimal(value),
                      opened_at_ms=1_700_000_000_000 + i * 86_400_000,
                      position_id=f"p{i}")
        for i, value in enumerate(("100", "101", "102"), 1)
    ]
    return open_cohorts(positions)[0]


def _candidate(tf, score):
    return SignalCandidate(
        signal_id=f"sig-{tf}", symbol="BTCUSDT", style="SWING",
        setup_code="ALBROX", setup_name="ALBROX", strategy_fa="ALBROX",
        direction="LONG", score=score, status="EDUCATIONAL",
        entry_zone_bottom=100.0, entry_zone_top=102.0, planned_entry=101.0,
        sl=99.0, tp1=103.0, tp2=106.0, rr_tp1=1.0, rr_tp2=2.5,
        bias="BULLISH", trigger_timeframe=tf,
        mandatory_gates={"structure": True, "rr": True},
        market={}, metadata={"pattern_type": f"PATTERN_{tf.upper()}"})


def test_daily_albrox_trigger_is_task_local_and_scanner_contract_is_unchanged():
    from analysis.setup_timeframes import (
        setup_trigger_tfs, smart_money_albrox_analysis_context,
        smart_money_albrox_analysis_enabled,
    )

    assert "1d" not in setup_trigger_tfs("ALBROX")
    assert not smart_money_albrox_analysis_enabled()
    with smart_money_albrox_analysis_context():
        assert "1d" in setup_trigger_tfs("ALBROX")
        assert smart_money_albrox_analysis_enabled()
        assert "1d" not in setup_trigger_tfs("GRAND")
    assert "1d" not in setup_trigger_tfs("ALBROX")
    assert not smart_money_albrox_analysis_enabled()


def test_direct_ourbit_bundle_does_not_fallback_to_other_venue():
    calls = []
    def candles(symbol, timeframe, **kwargs):
        calls.append((symbol, timeframe, kwargs))
        return _frame(timeframe)

    bundle = fetch_ourbit_bundle(
        "BTC", catalogue={"BTC_USDT": {"state": 0}},
        candle_fetcher=candles)
    assert bundle.symbol == "BTCUSDT"
    assert set(bundle.frames) == {"1h", "4h", "1d"}
    assert len(calls) == 3
    assert all(item[0] == "BTCUSDT" for item in calls)
    assert bundle.ticker["source"] == "OURBIT"

    calls.clear()
    assert fetch_ourbit_bundle(
        "NOTLISTED", catalogue={}, candle_fetcher=candles) is None
    assert calls == []
    short = fetch_ourbit_bundle(
        "BTC", catalogue={"BTC_USDT": {"state": 0}},
        candle_fetcher=lambda _symbol, timeframe, **_kwargs:
            _frame(timeframe, bars=59))
    assert short is None


def test_hyperliquid_candle_adapter_drops_forming_bars_and_caches_closed_data():
    from smart_money.albrox import _HL_CANDLE_CACHE, _HL_CANDLE_LOCK

    now_ms = (2_000_000_000_000 // 86_400_000) * 86_400_000
    durations = {"1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
    calls = []

    class FakeClient:
        def info(self, payload, *, weight=20):
            request = payload["req"]
            calls.append((request, weight))
            timeframe = request["interval"]
            duration = durations[timeframe]
            current_open = now_ms // duration * duration
            first_open = current_open - 65 * duration
            rows = [{
                "t": first_open + index * duration,
                "T": first_open + (index + 1) * duration - 1,
                "o": str(100 + index), "h": str(102 + index),
                "l": str(99 + index), "c": str(101 + index),
                "v": "4", "n": 1,
            } for index in range(65)]
            # The current, still-forming candle must never reach the detector.
            rows.append({
                "t": current_open, "T": current_open + duration - 1,
                "o": "999", "h": "1000", "l": "998", "c": "999",
                "v": "9", "n": 1,
            })
            return rows

    with _HL_CANDLE_LOCK:
        _HL_CANDLE_CACHE.pop(("HLFAKE", "1h"), None)
        _HL_CANDLE_CACHE.pop(("HLFAKE", "4h"), None)
        _HL_CANDLE_CACHE.pop(("HLFAKE", "1d"), None)

    bundle = fetch_hyperliquid_bundle(
        "HLFAKE", client=FakeClient(), now_ms=now_ms)
    assert bundle is not None
    assert bundle.symbol == "HLFAKEUSDT"
    assert bundle.ticker["source"] == "HYPERLIQUID"
    assert set(bundle.frames) == {"1h", "4h", "1d"}
    assert all(len(bundle.get(tf)) == 65 for tf in durations)
    assert all(bundle.get(tf)["close"].iloc[-1] == 165 for tf in durations)
    assert len(calls) == 3
    assert [weight for _, weight in calls] == [26, 26, 27]
    assert all(request["coin"] == "HLFAKE" for request, _ in calls)

    # Cached tapes are detached copies and do not trigger a second API request.
    bundle.get("1h").loc[64, "close"] = -1
    second = fetch_hyperliquid_bundle(
        "HLFAKE", client=object(), now_ms=now_ms)
    assert len(calls) == 3
    assert second.get("1h")["close"].iloc[-1] == 165


def test_smart_money_bundle_prefers_ourbit_then_uses_hyperliquid_fallback():
    ourbit_bundle = object()
    hyperliquid_bundle = object()
    calls = []

    selected = fetch_smart_money_bundle(
        "BTC", ourbit_loader=lambda asset: (calls.append(("ourbit", asset))
                                            or ourbit_bundle),
        hyperliquid_loader=lambda asset: (calls.append(("hyperliquid", asset))
                                          or hyperliquid_bundle))
    assert selected is ourbit_bundle
    assert calls == [("ourbit", "BTC")]

    calls.clear()
    selected = fetch_smart_money_bundle(
        "UNLISTED", ourbit_loader=lambda asset: None,
        hyperliquid_loader=lambda asset: (calls.append(("hyperliquid", asset))
                                          or hyperliquid_bundle))
    assert selected is hyperliquid_bundle
    assert calls == [("hyperliquid", "UNLISTED")]


def test_only_albrox_detector_runs_and_midpoint_owns_the_selected_plan():
    from analysis.setup_timeframes import smart_money_albrox_analysis_enabled
    from analysis.setups_v7 import PROFILE_OVERRIDE, timeframe_profile

    bundle = MarketBundle(
        symbol="BTCUSDT",
        frames={tf: _frame(tf) for tf in ("1h", "4h", "1d")}, ticker={})
    originals = []
    seen = []

    def detector(actual_bundle, style):
        assert actual_bundle is bundle
        assert style == "SWING"
        assert smart_money_albrox_analysis_enabled()
        tf = timeframe_profile(style)[2]
        seen.append(tf)
        original = _candidate(tf, {"1h": 7, "4h": 8, "1d": 10}[tf])
        originals.append(original)
        return original

    selected = build_best_candidate(_cohort(), bundle=bundle, detector=detector)
    assert set(seen) == {"1h", "4h", "1d"}
    assert selected is not None
    assert selected.trigger_timeframe == "1d"
    assert selected.candidate.planned_entry == 101.0
    assert selected.candidate.entry_zone_bottom == 100.0
    assert selected.candidate.entry_zone_top == 102.0
    assert selected.candidate.metadata["aggregate_planned_entry"] == 101.0
    assert selected.candidate.metadata["smart_money_ohlcv_source"] == "OURBIT"
    assert len(selected.targets) == 3
    assert list(selected.ladder["targets"]) == list(selected.targets)
    # The source candidate and thread-local VIVA discovery profile were untouched.
    assert all(item.planned_entry == 101.0 for item in originals)
    assert "SWING" not in PROFILE_OVERRIDE
    assert not smart_money_albrox_analysis_enabled()


def test_viva_renderer_is_used_with_chosen_timeframe(monkeypatch):
    import bot.messages_v7 as messages
    cohort = _cohort()
    bundle = MarketBundle(
        symbol="BTCUSDT", frames={tf: _frame(tf) for tf in ("1h", "4h", "1d")},
        ticker={})
    selected = build_best_candidate(
        cohort, bundle=bundle,
        detector=lambda b, style: _candidate(
            __import__("analysis.setups_v7", fromlist=["timeframe_profile"])
            .timeframe_profile(style)[2], 10))
    seen = {}
    def renderer(frame, candidate, **kwargs):
        seen.update({"frame_len": len(frame), "tf": candidate.trigger_timeframe,
                     "entry": candidate.planned_entry, "kwargs": kwargs})
        return b"viva-png"
    monkeypatch.setattr(messages, "generate_chart", renderer)
    assert render_viva_chart(selected) == b"viva-png"
    assert seen["tf"] == selected.trigger_timeframe
    assert seen["entry"] == float(cohort.planned_entry)
    assert seen["kwargs"]["confirmed"] is True


def test_ourbit_symbol_uses_get_contract_symbols_raw_format(monkeypatch):
    import data.ourbit as ourbit_mod
    from smart_money.albrox import _ourbit_symbol

    monkeypatch.setattr(ourbit_mod, "get_contract_symbols",
                        lambda: {"BTC_USDT", "ETH_USDT", "1000PEPE_USDT"})
    monkeypatch.setattr(ourbit_mod, "get_contract_details",
                        lambda: (_ for _ in ()).throw(AssertionError("must not call get_contract_details")))
    assert _ourbit_symbol("BTC") == "BTCUSDT"
    assert _ourbit_symbol("kPEPE") == "1000PEPEUSDT"
    assert _ourbit_symbol("NONEXISTENT") is None


def test_ourbit_bundle_tolerates_short_daily_history(monkeypatch):
    from smart_money.albrox import fetch_ourbit_bundle

    def fake_klines(symbol, interval, limit=260, **kwargs):
        return _frame("1d").iloc[:15].copy() if interval == "1d" else _frame(interval)

    bundle = fetch_ourbit_bundle(
        "BTC", catalogue={"BTC_USDT"}, candle_fetcher=fake_klines)
    assert bundle is not None
    assert bundle.get("1h") is not None
    assert bundle.get("4h") is not None
    assert bundle.get("1d") is None
    assert bundle.ticker["source"] == "OURBIT"


def test_adapt_candidate_freezes_trail_stops_by_default():
    from smart_money.albrox import adapt_candidate

    cohort = _cohort()
    cand = _candidate("4h", 9)
    adapted = adapt_candidate(cand, cohort)
    assert adapted is not None
    assert adapted.ladder["current_sl"] == adapted.stop_price
    assert all(s == adapted.stop_price for s in adapted.ladder["trail_stops"])


def test_build_best_candidate_does_not_veto_when_albrox_has_no_pattern():
    bundle = MarketBundle(
        symbol="BTCUSDT",
        frames={tf: _frame(tf) for tf in ("1h", "4h", "1d")},
        ticker={"source": "OURBIT"})
    selected = build_best_candidate(
        _cohort(), bundle=bundle, detector=lambda _b, _s: None)
    assert selected is not None
    assert selected.trigger_timeframe in {"1h", "4h", "1d"}
    assert len(selected.targets) == 3
    assert selected.stop_price < float(_cohort().planned_entry)
    assert selected.targets[0] > float(_cohort().planned_entry)
    assert selected.candidate.metadata["albrox_pattern_detected"] is False
    assert all(s == selected.stop_price for s in selected.ladder["trail_stops"])

    # Opt-in strict mode still returns None when no ALBROX pattern is detected.
    assert build_best_candidate(
        _cohort(), bundle=bundle, detector=lambda _b, _s: None,
        require_albrox_pattern=True) is None

    # SHORT cohort fallback puts stop above entry and targets below entry.
    short_positions = [
        PositionState(wallet=f"0xs{i}", asset="BTC", market="PERP",
                      signed_size=Decimal("-1"), entry_price=Decimal(v),
                      opened_at_ms=1_700_000_000_000 + i * 60_000,
                      position_id=f"ps{i}")
        for i, v in enumerate(("44300", "44500", "44700"), 1)
    ]
    short_bundle = MarketBundle(
        symbol="BTCUSDT",
        frames={
            tf: pd.DataFrame({
                "timestamp": pd.date_range("2026-12-01", periods=80,
                                           freq={"1h": "h", "4h": "4h", "1d": "D"}[tf]),
                "open": [44500.0] * 80, "high": [45100.0] * 80,
                "low": [44000.0] * 80, "close": [44550.0] * 80,
                "volume": [10.0] * 80,
            }) for tf in ("1h", "4h", "1d")
        }, ticker={"source": "OURBIT"})
    short_cohort = open_cohorts(short_positions)[0]
    short_sel = build_best_candidate(
        short_cohort, bundle=short_bundle, detector=lambda _b, _s: None)
    assert short_sel is not None
    assert short_sel.stop_price > float(short_cohort.planned_entry)
    assert all(t < float(short_cohort.planned_entry) for t in short_sel.targets)
    assert short_sel.targets[0] > short_sel.targets[1] > short_sel.targets[2]


def _channel_frame(n=200):
    import math
    stamps = pd.date_range("2026-11-20", periods=n, freq="h", tz="UTC")
    rows = []
    for i in range(n):
        # Log-parallel descending channel matching VIVA's log-axis crypto chart.
        mid = 48000.0 * math.exp(-0.0003 * i + 0.009 * math.sin(2 * math.pi * i / 26))
        o = mid * 0.9992
        c = mid * (1.0008 if math.cos(2 * math.pi * i / 26) > 0 else 0.9985)
        rows.append((stamps[i], o, max(o, c) * 1.0018, min(o, c) * 0.9982, c, 100.0))
    return pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])


def _single_trendline_frame(n=200):
    import math
    stamps = pd.date_range("2026-11-20", periods=n, freq="h", tz="UTC")
    rows = []
    for i in range(n):
        # Single clean linear descending envelope on a log axis (yields 1 TRENDLINE).
        mid = 48000.0 - 12.0 * i + 400.0 * math.sin(2 * math.pi * i / 26)
        o = mid - 40.0
        c = mid + (40.0 if math.cos(2 * math.pi * i / 26) > 0 else -40.0)
        rows.append((stamps[i], o, max(o, c) + 90.0, min(o, c) - 90.0, c, 100.0))
    return pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])


def test_attach_chart_geometry_locks_channel_and_single_trendline_json_safe():
    import json
    from analysis.models import SignalCandidate
    from smart_money.albrox import attach_chart_geometry

    for frame, expected in ((_channel_frame(), "CHANNEL_DESCENDING"),
                            (_single_trendline_frame(), "TRENDLINE")):
        last = float(frame["close"].iloc[-1])
        cand = SignalCandidate(
            signal_id="sm-geo", symbol="BTCUSDT", style="SWING",
            setup_code="ALBROX", setup_name="Smart Money Cohort",
            strategy_fa="test", direction="SHORT", score=70, status="CONFIRMED",
            entry_zone_bottom=last * 0.996, entry_zone_top=last * 1.004,
            planned_entry=last, sl=last * 1.015, tp1=last * 0.985, tp2=last * 0.955,
            rr_tp1=1.0, rr_tp2=3.0, bias="BEARISH", trigger_timeframe="1h",
            market={}, metadata={"pattern_type": "SMART_MONEY_STRUCTURAL"})
        slug = attach_chart_geometry(
            cand, frame, timeframe="1h", replace_structural_label=True)
        assert slug == expected
        assert cand.metadata["principal_geometry_locked"] is True
        assert cand.metadata["owned_pattern"]["lines"]
        assert cand.metadata["pattern_type"] == expected
        # Must survive JSON persistence in smart_money_aggregate_trades.candidate_json.
        dumped = json.dumps(cand.metadata)
        assert json.loads(dumped)["owned_pattern"]["lines"]


def test_render_viva_chart_attaches_legacy_geometry_and_retries_on_veto(monkeypatch):
    import bot.messages_v7 as m7
    from analysis.models import SignalCandidate
    from smart_money.albrox import AggregateCandidate, render_viva_chart

    frame = _single_trendline_frame()
    bundle = MarketBundle(symbol="BTCUSDT", frames={"1h": frame}, ticker={"source": "OURBIT"})
    last = float(frame["close"].iloc[-1])
    cand = SignalCandidate(
        signal_id="sm-legacy", symbol="BTCUSDT", style="SWING",
        setup_code="ALBROX", setup_name="Smart Money Cohort",
        strategy_fa="test", direction="SHORT", score=70, status="CONFIRMED",
        entry_zone_bottom=last * 0.996, entry_zone_top=last * 1.004,
        planned_entry=last, sl=last * 1.015, tp1=last * 0.985, tp2=last * 0.955,
        rr_tp1=1.0, rr_tp2=3.0, bias="BEARISH", trigger_timeframe="1h",
        market={}, metadata={"pattern_type": "SMART_MONEY_STRUCTURAL"})
    agg = AggregateCandidate(
        candidate=cand, bundle=bundle, trigger_timeframe="1h",
        pattern_name="SMART MONEY STRUCTURAL", stop_price=last * 1.015,
        targets=(last * 0.985, last * 0.97, last * 0.955), ladder={}, score_key=(1,))

    seen = []

    def _fake_generate(_df, c, **_kwargs):
        seen.append(bool(c.metadata.get("owned_pattern")))
        if len(seen) == 1:
            return None  # simulate VIVA-HONESTY-VETO
        return b"\x89PNGfallback"

    monkeypatch.setattr(m7, "generate_chart", _fake_generate)
    png = render_viva_chart(agg)
    assert png == b"\x89PNGfallback"
    assert seen == [True, False]
