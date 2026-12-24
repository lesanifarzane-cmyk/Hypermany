"""Exact-100 Spot universe and venue ownership acceptance proofs."""
from __future__ import annotations

import importlib

import pytest


def _instrument(i: int) -> dict:
    return {
        "symbol": f"COIN{i:03d}USDT", "baseCoin": f"COIN{i:03d}",
        "quoteCoin": "USDT", "status": "Trading",
    }


def _ticker(i: int) -> dict:
    return {
        "symbol": f"COIN{i:03d}USDT", "lastPrice": str(i + 1),
        "turnover24h": str(1_000_000 - i), "volume24h": str(100_000 - i),
        "bid1Price": str(i + 0.9), "ask1Price": str(i + 1.1),
    }


def test_exact_100_uses_ourbit_only_for_priority_and_bybit_for_all_facts(monkeypatch):
    import data.ourbit as ourbit
    import data.universe as universe

    hot = [
        {"symbol": "COIN050_USDT", "turnover24h": "999999999"},
        {"symbol": "COIN001_USDT", "turnover24h": "1"},
        # High-ranked but not a Bybit Spot instrument: it must not get a seat.
        {"symbol": "FAKE_USDT", "turnover24h": "999999999999"},
    ]
    monkeypatch.setattr(ourbit, "get_ourbit_hot_contracts",
                        lambda limit=100, use_cache=True: hot)
    monkeypatch.setattr(universe, "get_instruments",
                        lambda category="linear": [_instrument(i) for i in range(105)])
    monkeypatch.setattr(universe, "get_tickers",
                        lambda category="linear": [_ticker(i) for i in range(105)])

    symbols, metrics = universe.current_spot_composition(100)
    assert len(symbols) == len(set(symbols)) == 100
    assert symbols[:2] == ["COIN050USDT", "COIN001USDT"]
    assert "FAKEUSDT" not in symbols
    for symbol in symbols:
        facts = metrics[symbol]
        assert facts["venue"] == "BYBIT_SPOT"
        assert facts["market_category"] == "spot"
        assert facts["spot_candle_source"] == "BYBIT_SPOT"
        assert facts["eligibility_proof"] == "BYBIT_SPOT_MARKET"
        assert facts["last_price"] > 0 and facts["turnover24h"] > 0


def test_short_bybit_spot_catalogue_fails_closed_instead_of_using_futures(monkeypatch):
    import data.ourbit as ourbit
    import data.universe as universe

    monkeypatch.setattr(ourbit, "get_ourbit_hot_contracts",
                        lambda limit=100, use_cache=True: [])
    monkeypatch.setattr(universe, "get_instruments",
                        lambda category="linear": [_instrument(i) for i in range(99)])
    monkeypatch.setattr(universe, "get_tickers",
                        lambda category="linear": [_ticker(i) for i in range(99)])
    with pytest.raises(RuntimeError, match="exactly 100"):
        universe.current_spot_composition(100)


def test_legacy_spot_symbol_limit_is_safely_clamped_to_exact_100(monkeypatch):
    monkeypatch.setenv("SPOT_SYMBOL_LIMIT", "200")
    import main
    main = importlib.reload(main)
    assert main.SPOT_SYMBOL_LIMIT == 100


def test_spot_history_and_bundle_calls_are_category_owned():
    from data import fetcher
    from data.history_store import _history_identity, _history_kv_key

    assert _history_identity("BTCUSDT", "spot") == "spot|BTCUSDT"
    assert _history_identity("BTCUSDT", "linear") == "BTCUSDT"
    assert _history_kv_key("BTCUSDT", "spot") != _history_kv_key(
        "BTCUSDT", "linear")
    source = open(fetcher.__file__, encoding="utf-8").read()
    assert 'category: str = "linear"' in source
    assert 'get_deep_daily,\n                    symbol, daily_need, category=category' in source
    assert source.count("category=category") >= 10
