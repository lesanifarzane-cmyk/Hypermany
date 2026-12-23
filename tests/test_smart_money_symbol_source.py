import pandas as pd

from smart_money import symbol_source as ss

OURBIT = ["BTC_USDT", "ETH_USDT", "HYPE_USDT", "BERA_USDT", "UP_USDT",
          "XAUT_USDT", "1000PEPE_USDT", "XAU_USDT", "NVDA_USDT", "SHIB_USDT"]


def test_spot_listed_on_ourbit_uses_ourbit_market():
    m = ss.resolve_radar_market("HYPE", is_spot=True,
                                ourbit_raw_symbols=OURBIT)
    assert m == ss.RadarMarket("ourbit", "spot", "HYPE_USDT", "HYPE")


def test_spot_not_on_ourbit_uses_hyperliquid_spot_pair():
    m = ss.resolve_radar_market("LICK", is_spot=True,
                                ourbit_raw_symbols=OURBIT,
                                spot_pairs={"LICK": "@2"})
    assert m == ss.RadarMarket("hyperliquid_spot", "spot", "@2", "LICK")


def test_spot_without_pair_or_ourbit_listing_is_excluded():
    assert ss.resolve_radar_market("NOPE", is_spot=True,
                                   ourbit_raw_symbols=OURBIT,
                                   spot_pairs={}) is None


def test_perp_multiplier_and_stock_exclusion():
    pepe = ss.resolve_radar_market("kPEPE", is_spot=False,
                                   ourbit_raw_symbols=OURBIT)
    assert pepe.symbol == "1000PEPE_USDT" and pepe.venue == "ourbit"
    assert ss.resolve_radar_market("xyz:NVDA", is_spot=False,
                                   ourbit_raw_symbols=OURBIT) is None


def test_parse_drops_forming_bar_and_keeps_scanner_columns():
    now = 1_000_000 * 1000
    rows = [
        {"t": 0, "T": 3599999, "o": "1", "h": "2", "l": "0.5", "c": "1.5",
         "v": "10"},
        {"t": 3600000, "T": 7199999, "o": "1.5", "h": "2", "l": "1",
         "c": "1.8", "v": "4"},
    ]
    df = ss.parse_hl_candles(rows, now_ms=now)
    assert len(df) == 2
    assert list(df.columns) == ["timestamp", "open", "high", "low", "close",
                                "volume", "turnover"]
    # Forming bar: end time after now -> dropped.
    df2 = ss.parse_hl_candles(rows, now_ms=7_000_000)
    assert len(df2) == 1 and float(df2.iloc[0]["close"]) == 1.5


def test_fetch_uses_injected_transport_and_never_bybit():
    seen = {}

    def fake_post(body):
        seen.update(body)
        return [{"t": 0, "T": 86399999, "o": "1", "h": "1", "l": "1",
                 "c": "1", "v": "0"}]

    df = ss.fetch_hl_spot_candles("@2", "1d", 10, post=fake_post,
                                  now_ms=10**12)
    assert isinstance(df, pd.DataFrame) and len(df) == 1
    assert seen["type"] == "candleSnapshot"
    assert seen["req"]["coin"] == "@2"


def test_spot_pairs_by_base_maps_base_to_first_pair():
    meta = {
        "tokens": [{"index": 1, "name": "LICK"}, {"index": 0, "name": "USDC"}],
        "universe": [{"name": "@2", "tokens": [1, 0]}],
    }
    assert ss.spot_pairs_by_base(lambda _b: meta) == {"LICK": "@2"}
