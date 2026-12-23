from __future__ import annotations

import pandas as pd


def test_spot_bundle_rejects_retired_8h_12h_before_fetch(monkeypatch):
    from data import fetcher

    calls = []

    def forbidden_fetch(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("retired Spot timeframe reached the fetcher")

    monkeypatch.setattr(fetcher, "get_klines", forbidden_fetch)
    bundle = fetcher.get_market_bundle(
        "TESTUSDT", ("8h", "12h"),
        limits={"8h": 200, "12h": 200}, category="spot")

    assert bundle.frames == {}
    assert calls == []


def test_spot_mixed_request_fetches_only_the_legal_frame(monkeypatch):
    from data import fetcher

    calls = []

    def fake_get_klines(symbol, interval, limit, *, closed_only=True, category="linear"):
        calls.append((interval, int(limit), category))
        return pd.DataFrame({
            "timestamp": [pd.Timestamp("2026-12-11")],
            "open": [100.0], "high": [101.0], "low": [99.0],
            "close": [100.5], "volume": [10.0],
        })

    monkeypatch.setattr(fetcher, "get_klines", fake_get_klines)
    bundle = fetcher.get_market_bundle(
        "TESTUSDT", ("8h", "12h", "1d"),
        limits={"8h": 170, "12h": 210, "1d": 300}, category="spot")

    assert calls == [("1d", 300, "spot")]
    assert bundle.get("1d") is not None
    assert bundle.get("8h") is None and bundle.get("12h") is None


def test_all_spot_fetch_boundaries_reject_8h_12h(monkeypatch):
    from data import fetcher

    def forbidden(*args, **kwargs):
        raise AssertionError("retired Spot timeframe attempted network/tape work")

    monkeypatch.setattr(fetcher, "_tape_serve", forbidden)
    monkeypatch.setattr(fetcher, "_request", forbidden)

    for tf in ("8h", "12h"):
        assert fetcher.get_klines("TESTUSDT", tf, category="spot") is None
        assert fetcher.get_klines_paginated(
            "TESTUSDT", tf, 500, category="spot") is None
        assert fetcher._venue_tail(
            "TESTUSDT", tf, 200, True, category="spot") is None
        assert fetcher._get_klines_bybit(
            "TESTUSDT", tf, 200, category="spot") is None


def test_spot_derivation_and_receipts_cannot_materialize_8h_12h(monkeypatch):
    from analysis import tiered_scan as tier
    from data import fetcher
    import main

    base = pd.DataFrame({
        "timestamp": pd.date_range("2026-12-01", periods=18, freq="4h"),
        "open": [100.0] * 18, "high": [101.0] * 18,
        "low": [99.0] * 18, "close": [100.0] * 18,
        "volume": [1.0] * 18,
    })
    derived = fetcher._derive_from_base(
        None, base, None, ("8h", "12h"), {}, category="spot")
    assert derived == {}

    class KV:
        reads = []
        writes = []

        @classmethod
        def get_json(cls, key, default=None):
            cls.reads.append(key)
            return default

        @classmethod
        def set_json(cls, key, value):
            cls.writes.append((key, value))
            return True

    class Bundle:
        def get(self, tf):
            return base if tf in {"8h", "12h"} else None

    monkeypatch.setattr(tier, "_kv", lambda: KV)
    assert tier.expected_closed_bar_stamp("8h") == ""
    assert tier.expected_closed_bar_stamp("12h") == ""
    assert tier.spot_due_tfs_preflight(
        "TESTUSDT", tfs=("8h", "12h"), force=True) == []
    assert tier.spot_fetch_tfs(("8h", "12h")) == ()
    assert tier.spot_due_tfs(
        "TESTUSDT", Bundle(), tfs=("8h", "12h"), force=True) == []
    tier.spot_tf_mark("TESTUSDT", Bundle(), ("8h", "12h"))
    assert KV.reads == []
    assert KV.writes == []

    assert main._tf_fetch_window("8h") is False
    assert main._tf_fetch_window("12h") is False
