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

    # Micro low at 61.50 (0.8%) ignored; intact swing at 60.45 (2.5%) chosen over older 58.90 (5%).
    df_long = _swing_frame(62.0, swing_prices=[(60, 58.90), (95, 60.45), (110, 61.50)], direction="LONG")
    stop, meta = find_structural_stop(df_long, 62.0, "LONG")
    assert meta["source"] == "STRUCTURAL_SWING_CORE"
    assert 60.15 < stop < 60.45
    assert 0.020 <= (62.0 - stop) / 62.0 <= 0.030

    # SHORT behind intact swing high at 66.65 (+2.54% above 65.0).
    df_short = _swing_frame(65.0, swing_prices=[(92, 66.65)], direction="SHORT")
    stop_s, meta_s = find_structural_stop(df_short, 65.0, "SHORT")
    assert meta_s["source"] in {"STRUCTURAL_SWING_CORE", "STRUCTURAL_SWING_TOL"}
    assert stop_s > 66.65
    assert 0.020 <= (stop_s - 65.0) / 65.0 <= 0.035

    # Broken pivot ignored (later close plunges below it).
    df_broken = _swing_frame(62.0, swing_prices=[(80, 60.50)], direction="LONG")
    df_broken.loc[85, "close"] = 59.80
    stop_b, meta_b = find_structural_stop(df_broken, 62.0, "LONG")
    assert meta_b["source"] != "STRUCTURAL_SWING_CORE"
    assert 0.015 - 1e-9 <= (62.0 - stop_b) / 62.0 <= 0.035 + 1e-9

    # Wide swing (8%) clamps to 3.5% ceiling and records nearest_swing_price.
    df_wide = _swing_frame(62.0, swing_prices=[(90, 57.0)], direction="LONG")
    stop_w, meta_w = find_structural_stop(df_wide, 62.0, "LONG")
    assert meta_w["source"] == "STRUCTURAL_BAND_CLAMPED"
    assert abs((62.0 - stop_w) / 62.0 - 0.035) < 1e-6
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
    from smart_money.albrox import build_smart_money_ladder

    cands = [
        {"price": 65.2, "kind": "OB", "timeframe": "1H", "is_htf": False, "label": "OB 1H", "quality": 5, "zone": [65.3, 65.8]},
        {"price": 68.4, "kind": "SUPPLY", "timeframe": "4H", "is_htf": True, "label": "SUPPLY 4H", "quality": 7, "zone": [68.5, 69.2]},
        {"price": 71.1, "kind": "OB", "timeframe": "4H", "is_htf": True, "label": "OB 4H", "quality": 8, "zone": [71.2, 72.0]},
    ]
    ladder_1h, src_1h, _ = build_smart_money_ladder(62.0, 60.2, "LONG", "1h", target_candidates=cands, atr=0.6)
    ladder_4h, _, _ = build_smart_money_ladder(62.0, 60.2, "LONG", "4h", target_candidates=[], atr=0.9)
    t1, t2, t3 = ladder_1h["targets"]
    assert 62.0 < t1 < t2 < t3
    # Non-equal-third S/D targets anchored cleanly.
    assert t1 == 65.2 and t2 == 68.4 and src_1h[0]["is_zone"] is True
    # 4h fallback targets are genuinely wider than 1h.
    assert ladder_4h["targets"][2] > ladder_1h["targets"][2]
    # advance_ladder steps cleanly through TP1 while keeping initial SL frozen.
    res = advance_ladder(ladder_1h, high=65.5, low=62.5)
    assert [ev["event"] for ev in res["events"]] == ["TP1"]
    assert res["events"][0]["new_sl"] == 60.2

    # _render_ladder_plan accepts non-equal-third ladder ONLY for smart_money_aggregate.
    sm_cand = SignalCandidate(
        signal_id="sm-1", symbol="HYPEUSDT", style="SWING",
        setup_code="ALBROX", setup_name="SM", strategy_fa="", direction="LONG",
        score=70, status="CONFIRMED", entry_zone_bottom=60.8, entry_zone_top=62.0,
        planned_entry=62.0, sl=60.2, tp1=t1, tp2=t3, rr_tp1=1.8, rr_tp2=5.0,
        bias="BULLISH", trigger_timeframe="1h", market={},
        metadata={"smart_money_aggregate": True, "target_ladder": ladder_1h})
    drawn_t, drawn_w = _render_ladder_plan(sm_cand)
    assert drawn_t == [t1, t2, t3] and drawn_w == [60.0, 20.0, 20.0]
    # _final_stop_guard must not clamp a Smart Money 3.5% stop down to 2.745%.
    sm_wide = SignalCandidate(
        signal_id="sm-w", symbol="HYPEUSDT", style="SWING",
        setup_code="ALBROX", setup_name="SM", strategy_fa="", direction="LONG",
        score=70, status="CONFIRMED", entry_zone_bottom=60.8, entry_zone_top=62.0,
        planned_entry=62.0, sl=59.83, tp1=t1, tp2=t3, rr_tp1=1.8, rr_tp2=5.0,
        bias="BULLISH", trigger_timeframe="1h", market={},
        metadata={"smart_money_aggregate": True, "original_sl": 59.83})
    assert _final_stop_guard(sm_wide).sl == 59.83

    legacy_cand = SignalCandidate(
        signal_id="leg-1", symbol="HYPEUSDT", style="SWING",
        setup_code="ALBROX", setup_name="VIVA", strategy_fa="", direction="LONG",
        score=70, status="CONFIRMED", entry_zone_bottom=60.8, entry_zone_top=62.0,
        planned_entry=62.0, sl=60.2, tp1=t1, tp2=t3, rr_tp1=1.8, rr_tp2=5.0,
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
    # 1h has a clean 2.4% swing pivot with realistic ~1.1% bar ATR (stop/ATR ≈ 2.2);
    # 4h has only an 8% swing pivot and huge 5% bars (stop/ATR < 0.85, clamped).
    f1h = _swing_frame(62.0, swing_prices=[(95, 60.50)], direction="LONG", tf="1h", bar_range_pct=0.011)
    f4h = _swing_frame(62.0, swing_prices=[(90, 57.00)], direction="LONG", tf="4h", bar_range_pct=0.050)
    bundle = MarketBundle(symbol="HYPEUSDT", frames={"1h": f1h, "4h": f4h}, ticker={"source": "OURBIT"})
    sel = build_best_candidate(cohort, bundle=bundle, detector=lambda _b, _s: None, live_price=62.0)
    assert sel is not None
    assert sel.trigger_timeframe == "1h"
    assert sel.candidate.metadata["aggregate_stop_meta"]["source"] == "STRUCTURAL_SWING_CORE"
    assert sel.candidate.metadata["tool_width_bars"] == 14.0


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
