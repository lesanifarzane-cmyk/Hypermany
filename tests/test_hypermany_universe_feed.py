from types import SimpleNamespace as NS

from smart_money.universe_feed import radar_symbols

RAW = ["BTC_USDT", "ETH_USDT", "HYPE_USDT", "1000PEPE_USDT", "NVDA_USDT",
       "XAU_USDT"]
DETAILS = {"BTCUSDT": {"symbol": "BTC_USDT"}}


def _p(asset, market="PERP"):
    return NS(asset=asset, market=market, signed_size=1)


def test_maps_perp_positions_and_dedupes():
    syms, met = radar_symbols([_p("BTC"), _p("BTC"), _p("ETH"), _p("kPEPE")],
                              RAW, DETAILS)
    assert syms == ["BTCUSDT", "ETHUSDT", "1000PEPEUSDT"]
    assert met["BTCUSDT"] == {"symbol": "BTC_USDT"}
    assert met["ETHUSDT"] == {}


def test_stocks_and_unlisted_names_are_excluded():
    syms, _ = radar_symbols([_p("xyz:NVDA"), _p("LICK"), _p("AERO")],
                            RAW, DETAILS)
    assert syms == []


def test_spot_rows_are_left_to_the_spot_lane():
    syms, _ = radar_symbols([_p("HYPE", market="SPOT")], RAW, DETAILS)
    assert syms == []


def test_gold_only_when_listed_on_ourbit():
    syms, _ = radar_symbols([_p("GOLD")], RAW, DETAILS)
    assert syms == ["XAUUSDT"]
    syms2, _ = radar_symbols([_p("GOLD")], ["BTC_USDT"], DETAILS)
    assert syms2 == []
