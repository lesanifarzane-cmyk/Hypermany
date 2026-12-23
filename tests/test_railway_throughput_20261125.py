from __future__ import annotations

import time

import pandas as pd


def _bars(n: int, freq: str = "5min") -> pd.DataFrame:
    return pd.DataFrame({
        "timestamp": pd.date_range("2024-01-01", periods=n, freq=freq),
        "open": 1.0,
        "high": 1.1,
        "low": 0.9,
        "close": 1.0,
        "volume": 10.0,
    })


def test_futures_daily_bundle_does_not_load_weekly_deep_history(monkeypatch):
    """A requested 1d frame is 340 rows, not an implicit ~2,000-row 1w store."""
    from data import fetcher

    calls = []

    def fake_klines(symbol, interval, limit, closed_only=True, **kwargs):
        calls.append((interval, int(limit)))
        return _bars(int(limit), "1D")

    monkeypatch.setattr(fetcher, "get_klines", fake_klines)
    monkeypatch.setattr(
        "data.history_store.get_deep_daily",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("1d-only futures bundle entered deep history")),
    )

    bundle = fetcher.get_market_bundle(
        "BTCUSDT", ("1d",), limits={"1d": 340})

    assert len(bundle.get("1d")) == 340
    assert calls == [("1d", 340)]


def test_weekly_spot_bundle_still_uses_full_daily_history(monkeypatch):
    """The throughput fix must not shorten Spot's 1w detector history."""
    from data import fetcher

    asks = []
    daily = _bars(2200, "1D")

    def fake_deep(symbol, need):
        asks.append(int(need))
        return daily.tail(int(need)).reset_index(drop=True)

    monkeypatch.setattr("data.history_store.get_deep_daily", fake_deep)
    monkeypatch.setattr(
        fetcher, "get_klines",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("deep Spot daily history fell back to a short tape")),
    )

    bundle = fetcher.get_market_bundle(
        "BTCUSDT", ("1w",), limits={"1w": 290})

    assert asks == [290 * 7 + 7]
    assert bundle.get("1w") is not None
    assert len(bundle.get("1w")) >= 280


def test_production_100x5_working_set_survives_the_next_pass(monkeypatch):
    """Regression for the 384-entry cyclic-LRU failure.

    The old 100-symbol × five-base pass made 500 cold calls on pass one and
    another 500 cold calls/228,200 bars on pass two. The canonical working set
    now fits without duplicate route DataFrames.
    """
    from data import fetcher

    fetcher.clear_market_cache()
    monkeypatch.setattr(fetcher, "_TAPE_MAX_TAPES", 640)
    monkeypatch.setattr(fetcher, "_ROUTE_FRAME_CACHE_ENABLED", False)
    monkeypatch.setattr(fetcher, "_tape_route", lambda _symbol: "bybit")
    base = _bars(1000)
    venue_calls = []

    def fake_venue(symbol, interval, limit, closed_only, use_cache, end_ms):
        venue_calls.append((symbol, interval, int(limit)))
        return base.tail(int(limit)).reset_index(drop=True).copy()

    monkeypatch.setattr(fetcher, "_get_klines_bybit", fake_venue)
    limits = {"5m": 340, "15m": 680, "1h": 582, "4h": 340, "1d": 340}

    try:
        for index in range(100):
            symbol = f"S{index:03d}USDT"
            for tf, limit in limits.items():
                fetcher.get_klines(symbol, tf, limit, closed_only=True)
        assert len(venue_calls) == 500
        assert len(fetcher._TAPE) == 500
        assert not [key for key in fetcher._CACHE if key[0] == "route"]

        before = len(venue_calls)
        counters_before = fetcher.cost_counters()
        for index in range(100):
            symbol = f"S{index:03d}USDT"
            for tf, limit in limits.items():
                fetcher.get_klines(symbol, tf, limit, closed_only=True)
        delta = fetcher.cost_delta(counters_before)

        assert len(venue_calls) == before
        assert delta["kline_cache_hits"] == 500
        assert delta["tape_cold_fetches"] == 0
        assert delta["tape_evictions"] == 0
    finally:
        fetcher.clear_market_cache()


def test_closed_tape_refreshes_at_its_boundary_with_only_three_rows(monkeypatch):
    from data import fetcher

    fetcher.clear_market_cache()
    monkeypatch.setattr(fetcher, "_tape_route", lambda _symbol: "bybit")
    base = _bars(500, "1h")
    calls = []

    def fake_venue(symbol, interval, limit, closed_only, use_cache, end_ms):
        calls.append(int(limit))
        return base.tail(int(limit)).reset_index(drop=True).copy()

    monkeypatch.setattr(fetcher, "_get_klines_bybit", fake_venue)
    try:
        fetcher.get_klines("BOUNDUSDT", "1h", 340)
        key = ("bybit", "BOUNDUSDT", "1h")
        assert calls == [340]
        with fetcher._TAPE_LOCK:
            fetcher._TAPE_CLOSED_REFRESH_AT[key] = time.monotonic() - 1
        fetcher.get_klines("BOUNDUSDT", "1h", 340)
        assert calls == [340, 3]
    finally:
        fetcher.clear_market_cache()


def test_young_tape_short_history_is_not_full_fetched_every_pass(monkeypatch):
    from data import fetcher

    fetcher.clear_market_cache()
    monkeypatch.setattr(fetcher, "_tape_route", lambda _symbol: "bybit")
    young = _bars(90)
    calls = []

    def fake_venue(symbol, interval, limit, closed_only, use_cache, end_ms):
        calls.append(int(limit))
        return young.copy()

    monkeypatch.setattr(fetcher, "_get_klines_bybit", fake_venue)
    try:
        first = fetcher.get_klines("NEWUSDT", "15m", 300)
        second = fetcher.get_klines("NEWUSDT", "15m", 300)
        assert len(first) == len(second) == 90
        assert calls == [300]
        key = ("bybit", "NEWUSDT", "15m")
        assert key in fetcher._TAPE_HISTORY_COMPLETE
        # A partial venue response is re-probed later; it is not trusted for
        # the lifetime of the worker.
        with fetcher._TAPE_LOCK:
            fetcher._TAPE_HISTORY_COMPLETE[key] = time.monotonic() - 1
        fetcher.get_klines("NEWUSDT", "15m", 300)
        assert calls == [300, 300]
    finally:
        fetcher.clear_market_cache()


def test_ourbit_membership_uses_cached_set_without_catalogue_copy(monkeypatch):
    from data import ourbit

    monkeypatch.setattr(ourbit, "_CONTRACT_SYMBOLS", {"BTC_USDT", "ETH_USDT"})
    monkeypatch.setattr(ourbit, "_CONTRACT_FETCHED_AT", time.monotonic())
    monkeypatch.setattr(
        ourbit, "get_contract_details",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("fresh membership rebuilt the contract catalogue")),
    )

    for _ in range(500):
        assert ourbit.ourbit_listed("BTCUSDT") is True
        assert ourbit.ourbit_listed("NOPEUSDT") is False


def test_deep_history_cache_holds_top_200_without_lru_thrash(monkeypatch):
    from data import history_store

    history_store._MEMORY.clear()
    history_store._COMPLETE.clear()
    monkeypatch.setattr(history_store, "_MEMORY_MAX_SYMBOLS", 256)
    latest = pd.Timestamp.utcnow().tz_localize(None).floor("D") - pd.Timedelta(days=1)
    frame = _bars(220, "1D")
    frame["timestamp"] = pd.date_range(end=latest, periods=len(frame), freq="1D")
    loads = {"n": 0}

    def fake_load(_symbol):
        loads["n"] += 1
        return frame.copy()

    monkeypatch.setattr(history_store, "_load", fake_load)
    monkeypatch.setattr(history_store, "_save", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("data.fetcher.get_klines", lambda *_a, **_k: frame.tail(3))

    try:
        for index in range(200):
            assert len(history_store.get_deep_daily(f"H{index:03d}USDT", 200)) == 200
        first_loads = loads["n"]
        assert first_loads == 200 and len(history_store._MEMORY) == 200
        for index in range(200):
            assert len(history_store.get_deep_daily(f"H{index:03d}USDT", 200)) == 200
        assert loads["n"] == first_loads
    finally:
        history_store._MEMORY.clear()
        history_store._COMPLETE.clear()


def test_spot_receipt_snapshot_retains_timestamps_not_full_frames():
    import main
    from data.fetcher import MarketBundle

    full = _bars(500, "4h")
    bundle = MarketBundle(
        symbol="BTCUSDT",
        frames={tf: full.copy() for tf in ("4h", "8h", "12h", "1d", "3d", "1w")},
    )
    receipt = main._spot_receipt_snapshot(bundle)

    assert receipt.symbol == "BTCUSDT"
    for tf in ("4h", "1d", "3d", "1w"):
        assert list(receipt.get(tf).columns) == ["timestamp"]
        assert len(receipt.get(tf)) == 1
        assert receipt.get(tf)["timestamp"].iloc[-1] == full["timestamp"].iloc[-1]
    assert receipt.get("8h") is None and receipt.get("12h") is None


def test_ram_guard_collects_before_eviction(monkeypatch):
    import main
    from data import fetcher, history_store

    readings = iter((900.0, 700.0, 700.0, 700.0))
    monkeypatch.setattr(main, "_resident_memory_mb", lambda: next(readings))
    monkeypatch.setattr(
        fetcher, "trim_market_cache",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("settled RSS below soft limit must preserve tapes")),
    )
    monkeypatch.setattr(
        history_store, "trim_history_memory",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("settled RSS below soft limit must preserve history")),
    )

    result = main._release_transient_memory("test")
    assert result["before_mb"] == 900.0
    assert result["settled_mb"] == 700.0
    assert result["tape_removed"] == 0
    assert result["history_removed"] == 0
