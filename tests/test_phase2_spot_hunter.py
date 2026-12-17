"""Phase 2 tests: Ourbit/Binance Spot client, crypto-only filter, Spot Hunter."""
from __future__ import annotations

import pytest

from data.ourbit_spot import (
    aggregate_bars_to_2h,
    is_pure_crypto_spot_asset,
    normalize_ourbit_symbol_row,
)
from smart_money.spot_hunter import (
    SpotHunterConfig,
    SpotHunterWorker,
    evaluate_ourbit_wash_trade,
    format_spot_hunter_card_fa,
    score_binance_candidate,
    score_ourbit_candidate,
)


@pytest.mark.parametrize(
    "base,kw,expected",
    [
        ("JCT", {"full_name": "JCT Token", "concept_plate": ["ob_trade_zone_ai"]}, True),
        ("BTW", {"concept_plate": ["ob_trade_zone_meme"]}, True),
        ("AKE", {}, True),
        ("ZAMA", {"full_name": "Zama Protocol"}, True),
        # Stablecoins & fiat
        ("USDT", {}, False),
        ("USDC", {}, False),
        ("USDE", {}, False),
        ("FDUSD", {}, False),
        ("EURC", {}, False),
        ("USD1", {}, False),
        # Tokenized stocks / Ondo / RWA / metals / oil
        ("MCDON", {"full_name": "McDonald's (Ondo Tokenized)", "concept_plate": ["ob_trade_zone_stock", "ob_trade_zone_ondo"]}, False),
        ("NVDAX", {"full_name": "NVIDIA xStock"}, False),
        ("AAPL", {}, False),
        ("TSLA", {}, False),
        ("PAXG", {"full_name": "PAX Gold"}, False),
        ("XAUT", {"full_name": "Tether Gold"}, False),
        ("XAU", {}, False),
        ("XAG", {}, False),
        ("WTI", {}, False),
        ("FOO", {"concept_plate": ["ob_trade_zone_rwa"]}, False),
        ("BAR", {"full_name": "Acme Corp Equity Token"}, False),
        # Prediction markets & ETFs & leveraged tokens
        ("~~ELECTION", {"buy_fee_rate": 0.01}, False),
        ("PRED", {"buy_fee_rate": 0.01}, False),
        ("BTC3L", {}, False),
        ("ETHUP", {}, False),
        ("XYZ", {"etf": True}, False),
        # Megacaps excluded only when exclude_megacaps=True
        ("BTC", {"exclude_megacaps": True}, False),
        ("BTC", {"exclude_megacaps": False}, True),
    ],
)
def test_is_pure_crypto_spot_asset(base, kw, expected):
    assert is_pure_crypto_spot_asset(base, **kw) is expected


def test_normalize_ourbit_and_aggregate_2h():
    row = normalize_ourbit_symbol_row({
        "currency": "agenc",
        "fullName": "Agency",
        "status": 1,
        "type": "NEW",
        "openTime": 1_797_428_400,  # seconds -> ms
        "c": "0.004287",
        "a": "69123.93",
        "rate": "0.12",
        "conceptPlate": ["OB_TRADE_ZONE_MEME"],
    })
    assert row["symbol"] == "AGENC_USDT"
    assert row["open_time_ms"] == 1_797_428_400_000
    assert row["concept_plate"] == ["ob_trade_zone_meme"]

    t0 = 1_797_400_800_000  # divisible by 2h (7_200_000)
    t0 = (t0 // 7_200_000) * 7_200_000
    hourly = [
        {"open_time_ms": t0, "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "volume_base": 100, "volume_quote": 100},
        {"open_time_ms": t0 + 3_600_000, "open": 1.05, "high": 1.2, "low": 1.0, "close": 1.15, "volume_base": 200, "volume_quote": 230},
    ]
    agg = aggregate_bars_to_2h(hourly)
    assert len(agg) == 1
    assert agg[0]["open"] == 1.0 and agg[0]["high"] == 1.2 and agg[0]["low"] == 0.9
    assert agg[0]["close"] == 1.15 and agg[0]["volume_quote"] == 330


def _binance_bars(*, base_px=0.05, surge_vol=1_200_000.0, surge_tb=840_000.0,
                  surge_close=0.054, surge_high=0.0545, prior_vol=150_000.0,
                  n=30, start_ms=1_797_200_000_000):
    bars = []
    for i in range(n - 1):
        t = start_ms + i * 7_200_000
        bars.append({
            "open_time_ms": t, "close_time_ms": t + 7_200_000 - 1,
            "open": base_px, "high": base_px * 1.02, "low": base_px * 0.98,
            "close": base_px * 1.002, "volume_quote": prior_vol,
            "taker_buy_quote": prior_vol * 0.50,
        })
    t_last = start_ms + (n - 1) * 7_200_000
    bars.append({
        "open_time_ms": t_last, "close_time_ms": t_last + 7_200_000 - 1,
        "open": base_px, "high": surge_high, "low": base_px * 0.995,
        "close": surge_close, "volume_quote": surge_vol,
        "taker_buy_quote": surge_tb,
    })
    return bars, t_last + 7_200_000 + 1000


def test_binance_scoring_accepts_clean_surge_and_rejects_sell_or_wick():
    cfg = SpotHunterConfig()
    bars, now_ms = _binance_bars()
    sig = score_binance_candidate("AKE", bars, cfg=cfg, now_ms=now_ms, also_on_ourbit=True)
    assert sig is not None
    assert sig.grade in {"A+", "A"} and sig.score >= 70
    assert sig.vol_ratio == pytest.approx(8.0)
    assert sig.taker_buy_ratio == pytest.approx(11.2)
    assert sig.also_on_ourbit is True

    # Sell-dominated / low taker-buy share -> rejected.
    bars_sell, now_ms = _binance_bars(surge_tb=500_000.0)
    assert score_binance_candidate("AKE", bars_sell, cfg=cfg, now_ms=now_ms) is None

    # Huge upper wick rejection -> rejected.
    bars_wick, now_ms = _binance_bars(surge_close=0.0505, surge_high=0.065)
    assert score_binance_candidate("AKE", bars_wick, cfg=cfg, now_ms=now_ms) is None

    # Already pumped +45% in one bar -> rejected.
    bars_chase, now_ms = _binance_bars(surge_close=0.073, surge_high=0.074)
    assert score_binance_candidate("AKE", bars_chase, cfg=cfg, now_ms=now_ms) is None

    # Above max price ($5) -> rejected.
    bars_hi, now_ms = _binance_bars(base_px=10.0, surge_close=10.8, surge_high=10.9)
    assert score_binance_candidate("HIGH", bars_hi, cfg=cfg, now_ms=now_ms) is None


def test_ourbit_wash_trade_guard_and_scoring():
    depth_ok = {
        "bids": [(0.0499, 60_000), (0.0495, 80_000)],   # ~$7K within 2%
        "asks": [(0.0501, 60_000), (0.0505, 80_000)],
    }
    deals_ok = [
        {"price": 0.0500 + i * 0.00001, "qty": 1000 + i * 137, "quote_usd": (0.05) * (1000 + i * 137), "is_buy": (i % 4 != 0)}
        for i in range(24)
    ]
    ok, info = evaluate_ourbit_wash_trade(
        deals_ok, depth_ok, vol_2h_usd=150_000.0, price=0.05, bar_return_pct=5.0,
    )
    assert ok is True and info["buy_share"] >= 0.65

    # Repetitive identical bot sizes -> rejected!
    deals_bot = [
        {"price": 0.05, "qty": 5000.0, "quote_usd": 250.0, "is_buy": True}
        for _ in range(25)
    ]
    ok_bot, info_bot = evaluate_ourbit_wash_trade(
        deals_bot, depth_ok, vol_2h_usd=150_000.0, price=0.05, bar_return_pct=5.0,
    )
    assert ok_bot is False and info_bot["reason"] == "repetitive_bot_size"

    # Zero price impact despite huge volume -> rejected!
    ok_flat, info_flat = evaluate_ourbit_wash_trade(
        deals_ok, depth_ok, vol_2h_usd=150_000.0, price=0.05, bar_return_pct=0.2,
    )
    assert ok_flat is False and info_flat["reason"] == "no_price_impact"

    # Shallow bids ($1K < $1.5K) -> rejected!
    depth_shallow = {"bids": [(0.0499, 20_000)], "asks": [(0.0501, 20_000)]}
    ok_sh, info_sh = evaluate_ourbit_wash_trade(
        deals_ok, depth_shallow, vol_2h_usd=100_000.0, price=0.05, bar_return_pct=4.0,
    )
    assert ok_sh is False and info_sh["reason"] == "shallow_bids"

    # Ghost orderbook ($1M volume on $4K book -> ratio 250 > 180) -> rejected!
    depth_thin = {"bids": [(0.0499, 40_000)], "asks": [(0.0501, 40_000)]}
    ok_ghost, info_ghost = evaluate_ourbit_wash_trade(
        deals_ok, depth_thin, vol_2h_usd=1_000_000.0, price=0.05, bar_return_pct=4.0,
    )
    assert ok_ghost is False and info_ghost["reason"] == "ghost_book_volume"

    # Full Ourbit candidate scoring.
    t0 = (1_797_200_000_000 // 7_200_000) * 7_200_000
    hourly = []
    for i in range(34):
        hourly.append({
            "open_time_ms": t0 + i * 3_600_000,
            "open": 0.05, "high": 0.051, "low": 0.049, "close": 0.05,
            "volume_base": 200_000, "volume_quote": 10_000,
        })
    hourly.append({
        "open_time_ms": t0 + 34 * 3_600_000,
        "open": 0.05, "high": 0.053, "low": 0.05, "close": 0.0525,
        "volume_base": 1_800_000, "volume_quote": 95_000,
    })
    hourly.append({
        "open_time_ms": t0 + 35 * 3_600_000,
        "open": 0.0525, "high": 0.0545, "low": 0.052, "close": 0.054,
        "volume_base": 1_500_000, "volume_quote": 80_000,
    })
    sig_ob = score_ourbit_candidate(
        "JCT", hourly,
        deals_loader=lambda _p: deals_ok,
        depth_loader=lambda _p: depth_ok,
        cfg=SpotHunterConfig(),
        now_ms=t0 + 36 * 3_600_000 + 5000,
    )
    assert sig_ob is not None and sig_ob.primary_venue == "OURBIT"
    assert sig_ob.vol_ratio > 8.0


def test_spot_hunter_worker_publishes_with_cooldown_kv_prefix_and_rtl_card():
    bars, now_ms = _binance_bars()
    kv = {}
    sent = []
    codes = iter(["VIVA-HYMY-S0000001", "VIVA-HYMY-S0000002"])

    class _Pub:
        chat_id = "-100999"
        def send(self, text, **_kw):
            sent.append(text)
            return len(sent)

    worker = SpotHunterWorker(
        cfg=SpotHunterConfig(min_score=65),
        publisher=_Pub(),
        next_code_fn=lambda: next(codes),
        kv_get=lambda k, d=None: kv.get(k, d),
        kv_set=lambda k, v: kv.__setitem__(k, v),
        binance_tickers_fn=lambda: [
            {"symbol": "AKEUSDT", "base": "AKE", "price": 0.054, "volume_quote": 3_000_000, "rate_24h": 0.08},
            {"symbol": "USDTUSDT", "base": "USDT", "price": 1.0, "volume_quote": 9_000_000, "rate_24h": 0.0},
        ],
        binance_klines_fn=lambda _s, **_k: bars,
        ourbit_symbols_fn=lambda: [{"base": "AKE", "symbol": "AKE_USDT", "status": 1, "price": 0.054, "volume_quote": 200_000, "rate_24h": 0.08}],
        ourbit_klines_fn=lambda *_a, **_k: [],
    )
    assert worker.step(now_ms=now_ms) == 1
    assert len(sent) == 1
    assert "VIVA-HYMY-S0000001" in sent[0]
    assert "DIRECTION: BUY (SPOT)" in sent[0]
    assert "Binance + Ourbit" in sent[0]
    # Verify KV prefix is sm_spot_hunter:, NEVER spot_!
    assert all(k.startswith("sm_spot_hunter:") for k in kv)
    assert not any(k.startswith("spot_") for k in kv)

    # Immediate re-scan respects 12h cooldown.
    assert worker.step(now_ms=now_ms + 60_000) == 0

    # After 13h cooldown expires, can publish again.
    assert worker.step(now_ms=now_ms + 13 * 3_600_000) == 1
    assert "VIVA-HYMY-S0000002" in sent[1]
