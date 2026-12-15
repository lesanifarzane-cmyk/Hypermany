from smart_money.tiers import (
    DIAMOND, GOLD, SILVER, WalletPosition, gold_report_rows, format_gold_report_fa,
    is_exact_entry, same_direction_signals, spot_label, win_rate_tier,
)
from smart_money.config import SmartMoneyConfig


def test_tier_boundaries():
    assert win_rate_tier(0.80, exact_entry=True) == DIAMOND
    assert win_rate_tier(0.80, exact_entry=False) == GOLD  # diamond needs exact entry
    assert win_rate_tier(0.75) == GOLD
    assert win_rate_tier(0.7501, exact_entry=True) == DIAMOND
    assert win_rate_tier(0.65) == GOLD
    assert win_rate_tier(0.6499) == SILVER
    assert win_rate_tier(0.55) == SILVER
    assert win_rate_tier(0.5499) is None


def test_exact_entry_window_is_45_days_before_breakout():
    day = 86_400_000
    breakout = 100 * day
    assert is_exact_entry([breakout - 10 * day], breakout)
    assert not is_exact_entry([breakout - 46 * day], breakout)
    assert not is_exact_entry([breakout + day], breakout)


def test_same_direction_needs_three_distinct_wallets():
    pos = [WalletPosition(w, "BTC_USDT", "LONG", GOLD, 1.0, 0) for w in ("a", "b")]
    assert same_direction_signals(pos) == []
    pos.append(WalletPosition("c", "BTC_USDT", "LONG", GOLD, 1.0, 0))
    pos.append(WalletPosition("c", "BTC_USDT", "LONG", GOLD, 1.0, 0))  # duplicate wallet
    assert same_direction_signals(pos) == [
        {"symbol": "BTC_USDT", "direction": "LONG", "wallets": 3}]


def test_gold_report_counts_long_short_out_of_total_gold():
    tracked = {"a": GOLD, "b": DIAMOND, "c": SILVER, "d": GOLD}
    pos = [
        WalletPosition("a", "ETH_USDT", "LONG", GOLD, 1, 0),
        WalletPosition("b", "ETH_USDT", "SHORT", DIAMOND, 1, 0),
        WalletPosition("c", "ETH_USDT", "LONG", SILVER, 1, 0),  # silver not in gold report
    ]
    rows = gold_report_rows(pos, tracked)
    assert rows == [{"symbol": "ETH_USDT", "long": 1, "short": 1, "total_gold_wallets": 3}]
    text = format_gold_report_fa(rows, window_label="2h")
    assert "لانگ 1 از 3" in text and "شورت 1 از 3" in text


def test_spot_label():
    assert spot_label("PURR", is_spot=True) == "[SPOT] PURR"
    assert spot_label("BTC_USDT", is_spot=False) == "BTC_USDT"


def test_registry_default_is_100_and_poll_is_2_minutes():
    cfg = SmartMoneyConfig()
    assert cfg.registry_limit == 100
    assert cfg.rest_registry_poll_seconds == 120
