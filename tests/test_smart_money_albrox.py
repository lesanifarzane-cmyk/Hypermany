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
    assert selected.candidate.entry_zone_top == 101.0
    assert selected.candidate.metadata["aggregate_entry_low"] == 100.0
    assert selected.candidate.metadata["aggregate_entry_high"] == 102.0
    assert selected.candidate.metadata["aggregate_entry_1"] == 101.0
    assert selected.candidate.metadata["aggregate_entry_2"] == 100.0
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
    from smart_money.albrox import SM_BE_BUFFER_PCT, adapt_candidate

    cohort = _cohort()
    cand = _candidate("4h", 9)
    # V3 enables trailing stops by default: TP1 -> entry + 0.20%, TP2 -> TP1.
    adapted = adapt_candidate(cand, cohort)
    assert adapted is not None
    assert adapted.ladder["schema"] == "SM_SD_LADDER_V3"
    assert adapted.ladder["weights"] == [50.0, 25.0, 25.0]
    assert adapted.ladder["current_sl"] == adapted.stop_price
    assert abs(adapted.ladder["trail_stops"][0] - adapted.candidate.planned_entry * (1.0 + SM_BE_BUFFER_PCT)) < 1e-6
    assert abs(adapted.ladder["trail_stops"][1] - adapted.targets[0]) < 1e-6
    assert adapted.candidate.market.get("venue") == "OURBIT"
    assert 1 <= int(adapted.candidate.score) <= 10
    # Explicit trailing_stop_enabled=False still freezes all stops at initial SL.
    frozen = adapt_candidate(cand, cohort, trailing_stop_enabled=False)
    assert frozen is not None
    assert all(s == frozen.stop_price for s in frozen.ladder["trail_stops"])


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
    assert selected.ladder["schema"] == "SM_SD_LADDER_V3"
    assert selected.ladder["weights"] == [50.0, 25.0, 25.0]
    assert selected.ladder["trail_stops"][0] > float(selected.candidate.planned_entry)
    assert selected.candidate.market["venue"] == "OURBIT"
    assert 1 <= int(selected.candidate.score) <= 10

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
    import numpy as np
    stamps = pd.date_range("2026-11-20", periods=n, freq="h", tz="UTC")
    # True single multi-touch descending resistance trendline in log space
    # (peaks at 30, 82, 134, 186 sit cleanly on 48000 * 10**(-0.00055*(i-30)))
    # while troughs drop to irregular non-collinear depths (so no channel,
    # wedge, triangle, or broadening pair exists — only 1 major TRENDLINE).
    def _cap(i):
        return 48000.0 * (10.0 ** (-0.00055 * (i - 30)))
    knots = [
        (0, _cap(30) * 0.96),
        (30, _cap(30)),
        (56, _cap(56) * 0.92),
        (82, _cap(82)),
        (108, _cap(108) * 0.84),
        (134, _cap(134)),
        (160, _cap(160) * 0.945),
        (186, _cap(186)),
        (n - 1, _cap(n - 1) * 0.988),
    ]
    xs = [k[0] for k in knots]
    ys = [k[1] for k in knots]
    log_c = np.interp(np.arange(n), xs, np.log10(ys))
    closes = 10.0 ** log_c
    rows = []
    for i in range(n):
        c = float(closes[i])
        prev = float(closes[i - 1]) if i > 0 else c
        o = prev
        hi = max(o, c) * 1.0018
        lo = min(o, c) * 0.9982
        rows.append((stamps[i], o, hi, lo, c, 100.0))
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


def _swing_frame(entry: float, *, swing_prices: list[tuple[int, float]],
                 direction: str = "LONG", tf: str = "1h", n: int = 120,
                 bar_range_pct: float = 0.008):
    stamps = pd.date_range("2026-12-01", periods=n,
                           freq={"1h": "h", "4h": "4h", "1d": "D"}[tf], tz="UTC")
    half = entry * bar_range_pct * 0.5
    rows = []
    for i in range(n):
        mid = entry * (0.999 if i < n - 1 else 1.0)
        rows.append([stamps[i], mid - half * 0.3, mid + half, mid - half, mid, 100.0])
    for idx, px in swing_prices:
        if 0 <= idx < n:
            if direction == "LONG":
                rows[idx][3] = px
                rows[idx][4] = min(rows[idx][4], px + half * 0.4)
                rows[idx][1] = rows[idx][4]
            else:
                rows[idx][2] = px
                rows[idx][4] = max(rows[idx][4], px - half * 0.4)
                rows[idx][1] = rows[idx][4]
    return pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])


def test_find_structural_stop_respects_2_to_3_pct_band_and_ignores_micro_and_broken():
    from smart_money.albrox import find_structural_stop

    # 1H band: core 3.0–4.5%, hard 2.5–5.0%. Micro low (0.8%) ignored; intact swing at 59.80 (-3.55%) chosen.
    df_long = _swing_frame(62.0, swing_prices=[(60, 57.50), (95, 59.80), (110, 61.50)], direction="LONG")
    stop, meta = find_structural_stop(df_long, 62.0, "LONG", timeframe="1h")
    assert meta["source"] == "STRUCTURAL_SWING_CORE"
    assert stop < 59.80
    assert 0.030 <= (62.0 - stop) / 62.0 <= 0.045

    # SHORT behind intact swing high at 67.30 (+3.54% above 65.0) on 1H.
    df_short = _swing_frame(65.0, swing_prices=[(92, 67.30)], direction="SHORT")
    stop_s, meta_s = find_structural_stop(df_short, 65.0, "SHORT", timeframe="1h")
    assert meta_s["source"] in {"STRUCTURAL_SWING_CORE", "STRUCTURAL_SWING_TOL"}
    assert stop_s > 67.30
    assert 0.030 <= (stop_s - 65.0) / 65.0 <= 0.050

    # 4H band: core 4.5–6.5%, hard 4.0–7.5% — swing at 94.6 (-5.4% from 100) lands cleanly in core.
    df_4h = _swing_frame(100.0, swing_prices=[(90, 94.60)], direction="LONG", tf="4h")
    stop_4h, meta_4h = find_structural_stop(df_4h, 100.0, "LONG", timeframe="4h")
    assert meta_4h["source"] == "STRUCTURAL_SWING_CORE"
    assert 0.045 <= (100.0 - stop_4h) / 100.0 <= 0.065

    # 1D band: core 7.0–9.5%, hard 6.5–10.0% — swing at 92.2 (-7.8% from 100) lands cleanly in core.
    df_1d = _swing_frame(100.0, swing_prices=[(90, 92.20)], direction="LONG", tf="1d")
    stop_1d, meta_1d = find_structural_stop(df_1d, 100.0, "LONG", timeframe="1d")
    assert meta_1d["source"] == "STRUCTURAL_SWING_CORE"
    assert 0.070 <= (100.0 - stop_1d) / 100.0 <= 0.095

    # Broken pivot ignored (later close plunges below it).
    df_broken = _swing_frame(62.0, swing_prices=[(80, 59.80)], direction="LONG")
    df_broken.loc[85, "close"] = 58.90
    stop_b, meta_b = find_structural_stop(df_broken, 62.0, "LONG", timeframe="1h")
    assert meta_b["source"] != "STRUCTURAL_SWING_CORE"
    assert 0.025 - 1e-9 <= (62.0 - stop_b) / 62.0 <= 0.050 + 1e-9

    # Wide swing (8%) clamps to 5.0% 1H ceiling and records nearest_swing_price.
    df_wide = _swing_frame(62.0, swing_prices=[(90, 57.0)], direction="LONG")
    stop_w, meta_w = find_structural_stop(df_wide, 62.0, "LONG", timeframe="1h")
    assert meta_w["source"] == "STRUCTURAL_BAND_CLAMPED"
    assert abs((62.0 - stop_w) / 62.0 - 0.050) < 1e-4
    assert abs(meta_w["nearest_swing_price"] - 57.0) < 0.01


def test_compute_entry_plan_two_tranche_and_chase_guard():
    from smart_money.albrox import compute_entry_plan

    def _mk(entries, direction="LONG"):
        side = Decimal("1") if direction == "LONG" else Decimal("-1")
        pos = [
            PositionState(wallet=f"0xw{i}", asset="HYPE", market="PERP",
                          signed_size=side, entry_price=Decimal(str(v)),
                          opened_at_ms=1_700_000_000_000 + i * 60_000,
                          position_id=f"p{i}")
            for i, v in enumerate(entries, 1)
        ]
        return open_cohorts(pos)[0]

    # HYPE LONG: wallet lowest 60.60 sits inside [SL=60.0 + 0.22*2, 62.0 - 0.15*2].
    p_long = compute_entry_plan(_mk([60.6, 61.2, 61.8]), "LONG", stop=60.0, live_price=62.0)
    assert p_long is not None
    assert p_long["entry_1"] == 62.0
    assert p_long["entry_2"] == 60.6
    assert p_long["entry_2_source"] == "WALLET_EXTREME"
    assert p_long["status"] == "SPLIT_ENTRY"
    assert p_long["weights"] == [50, 50]

    # HYPE LONG with outlier lowest wallet (58.51) below SL (60.0), mid/avg inside band -> WALLET_IN_BAND.
    p_mid = compute_entry_plan(_mk([58.51, 59.0, 63.47]), "LONG", stop=60.0, live_price=62.0)
    assert p_mid is not None
    assert 60.0 < p_mid["entry_2"] < 62.0
    assert p_mid["entry_2_source"] == "WALLET_IN_BAND"

    # When ALL wallets and avg/mid lie below SL (within 6% drift) -> STOP_SAFE_PULLBACK.
    p_safe = compute_entry_plan(_mk([58.51, 59.0, 59.4]), "LONG", stop=60.0, live_price=62.0)
    assert p_safe is not None
    assert 60.0 < p_safe["entry_2"] < 62.0
    assert p_safe["entry_2_source"] == "STOP_SAFE_PULLBACK"

    # SHORT picks highest wallet entry as Entry 2.
    p_short = compute_entry_plan(_mk([64.2, 65.0, 66.2], "SHORT"), "SHORT", stop=67.0, live_price=64.8)
    assert p_short is not None
    assert p_short["entry_2"] == 66.2
    assert p_short["entry_2_source"] == "WALLET_EXTREME"

    # Live price BETTER than wallet avg on LONG.
    p_disc = compute_entry_plan(_mk([63.0, 63.5, 64.0]), "LONG", stop=60.0, live_price=62.0)
    assert p_disc is not None and p_disc["status"] == "BETTER_THAN_WALLETS"

    # Extended +3.5% → 30/70 split.
    p_ext = compute_entry_plan(_mk([59.5, 60.0, 60.5]), "LONG", stop=60.0, live_price=62.1)
    assert p_ext is not None and p_ext["status"] == "EXTENDED_PULLBACK"
    assert p_ext["weights"] == [30, 70]

    # Chased >6% → rejected (None).
    assert compute_entry_plan(_mk([55.0, 56.0, 57.0]), "LONG", stop=60.0, live_price=62.0) is None


def test_smart_money_sd_ladder_and_render_ladder_plan_isolation():
    from analysis.models import SignalCandidate
    from analysis.trade_management import advance_ladder
    from bot.messages_v7 import _final_stop_guard, _render_ladder_plan
    from smart_money.albrox import SM_BE_BUFFER_PCT, build_smart_money_ladder

    # Decoupled 1H % bands (2.0–2.5%, 3.5–4.5%, 5.5–7.0% from entry=100.0).
    cands = [
        {"price": 102.3, "kind": "OB", "timeframe": "1H", "is_htf": False, "label": "OB 1H", "quality": 5, "zone": [102.4, 102.8]},
        {"price": 104.2, "kind": "SUPPLY", "timeframe": "4H", "is_htf": True, "label": "SUPPLY 4H", "quality": 7, "zone": [104.3, 104.9]},
        {"price": 106.4, "kind": "OB", "timeframe": "4H", "is_htf": True, "label": "OB 4H", "quality": 8, "zone": [106.5, 107.1]},
    ]
    ladder_1h, src_1h, _ = build_smart_money_ladder(100.0, 96.0, "LONG", "1h", target_candidates=cands, atr=0.6)
    ladder_4h, _, _ = build_smart_money_ladder(100.0, 94.0, "LONG", "4h", target_candidates=[], atr=0.9)
    ladder_1d, _, _ = build_smart_money_ladder(100.0, 92.0, "LONG", "1d", target_candidates=[], atr=2.0)
    t1, t2, t3 = ladder_1h["targets"]
    assert 100.0 < t1 < t2 < t3
    assert ladder_1h["schema"] == "SM_SD_LADDER_V3"
    assert ladder_1h["weights"] == [50.0, 25.0, 25.0]
    # S/D targets snapped cleanly inside decoupled % bands (NOT pushed by SL distance).
    assert t1 == 102.3 and t2 == 104.2 and t3 == 106.4 and src_1h[0]["is_zone"] is True
    # 1d > 4h > 1h horizon ordering.
    assert ladder_1d["targets"][2] > ladder_4h["targets"][2] > ladder_1h["targets"][2]
    # advance_ladder steps cleanly through TP1 (50%) and advances SL to entry + 0.20%.
    res = advance_ladder(ladder_1h, high=102.5, low=100.5)
    assert [ev["event"] for ev in res["events"]] == ["TP1"]
    assert abs(res["events"][0]["new_sl"] - 100.0 * (1.0 + SM_BE_BUFFER_PCT)) < 1e-6

    # _render_ladder_plan accepts 50/25/25 & non-equal-third ONLY for smart_money_aggregate.
    sm_cand = SignalCandidate(
        signal_id="sm-1", symbol="HYPEUSDT", style="SCALP",
        setup_code="ALBROX", setup_name="SM", strategy_fa="", direction="LONG",
        score=8, status="CONFIRMED", entry_zone_bottom=98.5, entry_zone_top=100.0,
        planned_entry=100.0, sl=96.0, tp1=t1, tp2=t3, rr_tp1=0.58, rr_tp2=1.6,
        bias="BULLISH", trigger_timeframe="1h", market={"venue": "OURBIT", "asset_class": "CRYPTO"},
        metadata={"smart_money_aggregate": True, "target_ladder": ladder_1h})
    drawn_t, drawn_w = _render_ladder_plan(sm_cand)
    assert drawn_t == [t1, t2, t3] and drawn_w == [50.0, 25.0, 25.0]
    # _final_stop_guard must not clamp a Smart Money 6.5% anti-hunt stop.
    sm_wide = SignalCandidate(
        signal_id="sm-w", symbol="HYPEUSDT", style="SWING",
        setup_code="ALBROX", setup_name="SM", strategy_fa="", direction="LONG",
        score=8, status="CONFIRMED", entry_zone_bottom=98.0, entry_zone_top=100.0,
        planned_entry=100.0, sl=93.5, tp1=t1, tp2=t3, rr_tp1=0.5, rr_tp2=1.4,
        bias="BULLISH", trigger_timeframe="4h", market={"venue": "OURBIT", "asset_class": "CRYPTO"},
        metadata={"smart_money_aggregate": True, "original_sl": 93.5})
    assert _final_stop_guard(sm_wide).sl == 93.5

    legacy_cand = SignalCandidate(
        signal_id="leg-1", symbol="HYPEUSDT", style="SWING",
        setup_code="ALBROX", setup_name="VIVA", strategy_fa="", direction="LONG",
        score=8, status="CONFIRMED", entry_zone_bottom=98.5, entry_zone_top=100.0,
        planned_entry=100.0, sl=96.0, tp1=t1, tp2=t3, rr_tp1=0.58, rr_tp2=1.6,
        bias="BULLISH", trigger_timeframe="1h", market={},
        metadata={"target_ladder": ladder_1h})
    assert _render_ladder_plan(legacy_cand) == ([], [])


def test_timeframe_selector_picks_tf_matching_structural_stop():
    from smart_money.albrox import build_best_candidate

    pos = [
        PositionState(wallet=f"0xt{i}", asset="HYPE", market="PERP",
                      signed_size=Decimal("10"), entry_price=Decimal(str(v)),
                      opened_at_ms=1_700_000_000_000 + i * 60_000, position_id=f"pt{i}")
        for i, v in enumerate((60.8, 61.3, 61.9), 1)
    ]
    cohort = open_cohorts(pos)[0]
    # 1h has a clean 3.55% swing pivot (inside 3.0–4.5% core) with ~1.4% ATR (stop/ATR ≈ 2.6);
    # 4h has only an 11% swing pivot and huge 6% bars (clamped).
    f1h = _swing_frame(62.0, swing_prices=[(95, 59.80)], direction="LONG", tf="1h", bar_range_pct=0.014)
    f4h = _swing_frame(62.0, swing_prices=[(90, 55.00)], direction="LONG", tf="4h", bar_range_pct=0.060)
    bundle = MarketBundle(symbol="HYPEUSDT", frames={"1h": f1h, "4h": f4h}, ticker={"source": "OURBIT"})
    sel = build_best_candidate(cohort, bundle=bundle, detector=lambda _b, _s: None, live_price=62.0)
    assert sel is not None
    assert sel.trigger_timeframe == "1h"
    assert sel.candidate.style == "SCALP"
    assert sel.candidate.metadata["aggregate_stop_meta"]["source"] == "STRUCTURAL_SWING_CORE"
    assert sel.candidate.metadata["tool_width_bars"] == 14.0

    # Auto-promotion: even with SCALP wallets, when 1h nearest swing is >5% (clamped)
    # and 4h has a clean 5.4% swing pivot, 4h wins and style promotes to SWING!
    scalp_profiles = {f"0xt{i}": {"average_trade_duration_hours": 6.0, "average_leverage": 12.0} for i in (1, 2, 3)}
    f1h_wide = _swing_frame(100.0, swing_prices=[(90, 93.0)], direction="LONG", tf="1h", bar_range_pct=0.014)
    f4h_clean = _swing_frame(100.0, swing_prices=[(90, 94.6)], direction="LONG", tf="4h", bar_range_pct=0.020)
    pos_p = [
        PositionState(wallet=f"0xt{i}", asset="HYPE", market="PERP",
                      signed_size=Decimal("10"), entry_price=Decimal(str(v)),
                      opened_at_ms=1_700_000_000_000 + i * 60_000, position_id=f"pp{i}")
        for i, v in enumerate((98.5, 99.2, 99.8), 1)
    ]
    cohort_p = open_cohorts(pos_p)[0]
    b_promo = MarketBundle(symbol="HYPEUSDT", frames={"1h": f1h_wide, "4h": f4h_clean}, ticker={"source": "HYPERLIQUID"})
    sel_p = build_best_candidate(cohort_p, bundle=b_promo, detector=lambda _b, _s: None,
                                 live_price=100.0, wallet_profiles=scalp_profiles)
    assert sel_p is not None
    assert sel_p.trigger_timeframe == "4h"
    assert sel_p.candidate.style == "SWING"
    assert sel_p.candidate.market["venue"] == "HYPERLIQUID"


def test_detect_reversal_candle_all_four_patterns_and_volume_filter():
    from smart_money.albrox import _dodge_round_number, classify_cohort_style, detect_reversal_candle

    # Round-number dodge pushes a LONG stop sitting right on 40000 just below it.
    nudged, dodged = _dodge_round_number(40000.0, 41500.0, "LONG", max_dist_pct=0.05)
    assert dodged is True and nudged < 40000.0

    # Style classifier: short hold / high lev -> SCALP; long hold -> SWING.
    c = _cohort()
    w0, w1, w2 = c.wallets[:3]
    st_s, meta_s = classify_cohort_style(c, {w0: {"average_trade_duration_hours": 5.0, "average_leverage": 15.0}})
    assert st_s == "SCALP" and meta_s["sample_wallets"] == 1
    st_w, meta_w = classify_cohort_style(c, {w0: {"average_trade_duration_hours": 96.0, "average_leverage": 4.0}})
    assert st_w == "SWING" and meta_w["is_long_swing"] is True

    def _base_df(n=25, price=103.0):
        ts = pd.date_range("2026-12-10 00:00:00", periods=n, freq="15min", tz="UTC")
        rows = [(ts[i], price, price + 0.35, price - 0.35, price + 0.1, 100.0) for i in range(n)]
        return pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])

    # 1. Bearish Engulfing (LONG exit)
    df_be = _base_df()
    df_be.loc[23, ["open", "high", "low", "close", "volume"]] = [103.0, 103.6, 102.95, 103.5, 110.0]
    df_be.loc[24, ["open", "high", "low", "close", "volume"]] = [103.52, 103.6, 102.7, 102.8, 180.0]
    hit = detect_reversal_candle(df_be, "LONG", tp1=102.5, current_sl=100.2, timeframe="15m")
    assert hit is not None and hit["pattern"] == "BEARISH_ENGULFING"

    # Low volume must be rejected.
    df_be_lowv = df_be.copy()
    df_be_lowv.loc[24, "volume"] = 80.0
    assert detect_reversal_candle(df_be_lowv, "LONG", tp1=102.5, current_sl=100.2, timeframe="15m") is None

    # 2. Shooting Star at local high (LONG exit)
    df_ss = _base_df()
    df_ss.loc[24, ["open", "high", "low", "close", "volume"]] = [103.30, 104.50, 103.05, 103.10, 190.0]
    hit_ss = detect_reversal_candle(df_ss, "LONG", tp1=102.5, current_sl=100.2, timeframe="15m")
    assert hit_ss is not None and hit_ss["pattern"] == "SHOOTING_STAR"

    # 3. Evening Star (LONG exit)
    df_es = _base_df()
    df_es.loc[22, ["open", "high", "low", "close", "volume"]] = [102.5, 103.6, 102.45, 103.5, 120.0]
    df_es.loc[23, ["open", "high", "low", "close", "volume"]] = [103.48, 103.65, 103.35, 103.50, 95.0]
    df_es.loc[24, ["open", "high", "low", "close", "volume"]] = [103.45, 103.5, 102.7, 102.8, 160.0]
    hit_es = detect_reversal_candle(df_es, "LONG", tp1=102.5, current_sl=100.2, timeframe="15m")
    assert hit_es is not None and hit_es["pattern"] == "EVENING_STAR"

    # 4. Dark Cloud Cover (LONG exit)
    df_dc = _base_df()
    df_dc.loc[23, ["open", "high", "low", "close", "volume"]] = [102.5, 103.7, 102.45, 103.6, 120.0]
    df_dc.loc[24, ["open", "high", "low", "close", "volume"]] = [103.62, 103.7, 102.85, 102.9, 175.0]
    hit_dc = detect_reversal_candle(df_dc, "LONG", tp1=102.5, current_sl=100.2, timeframe="15m")
    assert hit_dc is not None and hit_dc["pattern"] == "DARK_CLOUD_COVER"

    # 5. Bullish Engulfing (SHORT mirror)
    df_bu = _base_df(price=97.0)
    df_bu.loc[23, ["open", "high", "low", "close", "volume"]] = [97.0, 97.05, 96.4, 96.5, 110.0]
    df_bu.loc[24, ["open", "high", "low", "close", "volume"]] = [96.48, 97.3, 96.4, 97.2, 180.0]
    hit_bu = detect_reversal_candle(df_bu, "SHORT", tp1=97.5, current_sl=99.8, timeframe="15m")
    assert hit_bu is not None and hit_bu["pattern"] == "BULLISH_ENGULFING"


def test_pattern_picker_ignores_none_slug_and_opposite_bias_flag():
    from analysis.models import SignalCandidate
    from smart_money.albrox import _candidate_pattern, _clean_pattern_slug, _pick_pattern_from_list

    assert _clean_pattern_slug("NONE", "TRENDLINE") == "TRENDLINE"
    assert _clean_pattern_slug("NONE", "", None) == ""

    pats = [
        {"type": "FLAG_BEAR", "law_slug": "TRIANGLE", "quality": 95,
         "lines": [{"x0": 10, "x1": 40, "y0": 60, "y1": 62}]},
        {"type": "TRENDLINE", "law_slug": "NONE", "quality": 60,
         "lines": [{"x0": 5, "x1": 50, "y0": 59, "y1": 61}]},
    ]
    chosen = _pick_pattern_from_list(pats, direction="LONG", min_span=8.0)
    assert chosen is not None and chosen["type"] == "TRENDLINE"

    c = SignalCandidate(
        signal_id="kpepe", symbol="KPEPEUSDT", style="SWING",
        setup_code="ALBROX", setup_name="ALBROX", strategy_fa="", direction="SHORT",
        score=70, status="CONFIRMED", entry_zone_bottom=0.0035, entry_zone_top=0.0036,
        planned_entry=0.0036, sl=0.0037, tp1=0.0034, tp2=0.0032, rr_tp1=2.0, rr_tp2=4.0,
        bias="BEARISH", trigger_timeframe="1h", market={},
        metadata={"pattern_type": "NONE", "owned_pattern": {"law_slug": "NONE", "type": "TRENDLINE"}})
    assert _candidate_pattern(c) == "TRENDLINE"
