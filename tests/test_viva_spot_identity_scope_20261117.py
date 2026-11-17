"""Spot pattern identity is scoped and legacy retirement remains compatible."""
from analysis.spot_engine import spot_pattern_fingerprint


def test_spot_fingerprint_scopes_same_geometry_by_symbol_and_timeframe():
    pattern = {
        "type": "CHANNEL_ASCENDING", "shape": "parallel",
        "lines": [
            {"side": "HIGH", "points": [
                {"ts": "2026-01-01T00:00:00Z", "price": 110},
                {"ts": "2026-01-02T00:00:00Z", "price": 112},
            ]},
            {"side": "LOW", "points": [
                {"ts": "2026-01-01T04:00:00Z", "price": 90},
                {"ts": "2026-01-02T04:00:00Z", "price": 92},
            ]},
        ],
    }
    legacy = spot_pattern_fingerprint(pattern)
    btc = spot_pattern_fingerprint(pattern, symbol="BTCUSDT", pattern_tf="4h")
    eth = spot_pattern_fingerprint(pattern, symbol="ETHUSDT", pattern_tf="4h")
    btc_1d = spot_pattern_fingerprint(pattern, symbol="BTCUSDT", pattern_tf="1d")
    assert btc.endswith("-" + legacy)
    assert btc != eth
    assert btc != btc_1d
    assert btc == spot_pattern_fingerprint(pattern, symbol="BTCUSDT", pattern_tf="4h")
