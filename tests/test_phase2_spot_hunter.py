"""Phase 2 tests: Ourbit/Binance Spot client, crypto-only filter, Spot Hunter."""
from __future__ import annotations

import pytest

from data.ourbit_spot import (
    aggregate_bars_to_2h,
    clear_spot_cache,
    get_binance_spot_24h_tickers,
    get_credible_spot_metadata,
    is_credible_spot_asset,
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

    # Owner rule 2026-12-19: a parabolic +45% bar with strong buy flow is now a
    # hunted EXPLOSIVE signal (was rejected by the old anti-chase band).
    bars_chase, now_ms = _binance_bars(surge_close=0.073, surge_high=0.074)
    sig_chase = score_binance_candidate("AKE", bars_chase, cfg=cfg, now_ms=now_ms, rate_24h=0.6)
    assert sig_chase is not None and sig_chase.accum_mode == "EXPLOSIVE"
    # ...but a pumped bar without real buy support is still rejected.
    bars_chase_sell, now_ms = _binance_bars(surge_close=0.073, surge_high=0.074, surge_tb=500_000.0)
    assert score_binance_candidate("AKE", bars_chase_sell, cfg=cfg, now_ms=now_ms, rate_24h=0.6) is None

    # Above max price ($15) -> rejected.
    bars_hi, now_ms = _binance_bars(base_px=25.0, surge_close=26.5, surge_high=26.8)
    assert score_binance_candidate("HIGH", bars_hi, cfg=cfg, now_ms=now_ms) is None

    # Stale candle (>6h old) -> rejected.
    bars_old, now_ms = _binance_bars()
    assert score_binance_candidate("ARB", bars_old, cfg=cfg, now_ms=now_ms + 8 * 3_600_000) is None

    # Zombie coin with tiny median 2h volume ($10K < $40K) -> rejected.
    bars_thin, now_ms = _binance_bars(prior_vol=10_000.0, surge_vol=300_000.0, surge_tb=220_000.0)
    assert score_binance_candidate("ARB", bars_thin, cfg=cfg, now_ms=now_ms) is None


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

    state_now = {"t": now_ms, "bars": bars}
    worker = SpotHunterWorker(
        cfg=SpotHunterConfig(min_score=65),
        publisher=_Pub(),
        next_code_fn=lambda: next(codes),
        kv_get=lambda k, d=None: kv.get(k, d),
        kv_set=lambda k, v: kv.__setitem__(k, v),
        credibility_fn=lambda **_k: {
            "ARB": {"rank": 74, "market_cap": 724_000_000.0, "name": "Arbitrum", "tags": ["layer1_layer2"], "source": "mock"},
        },
        binance_tickers_fn=lambda: [
            {"symbol": "ARBUSDT", "base": "ARB", "price": 0.103, "volume_quote": 5_000_000, "rate_24h": 0.06, "close_time_ms": state_now["t"] - 1000, "trade_count": 40_000},
            {"symbol": "HMSTRUSDT", "base": "HMSTR", "price": 0.000098, "volume_quote": 8_000_000, "rate_24h": 0.18, "close_time_ms": state_now["t"] - 1000, "trade_count": 50_000},
            {"symbol": "DOGSUSDT", "base": "DOGS", "price": 0.000021, "volume_quote": 8_000_000, "rate_24h": 0.15, "close_time_ms": state_now["t"] - 1000, "trade_count": 50_000},
            {"symbol": "USDTUSDT", "base": "USDT", "price": 1.0, "volume_quote": 9_000_000, "rate_24h": 0.0},
        ],
        binance_rolling_2h_fn=lambda syms, **_k: {
            "ARB": {"symbol": "ARBUSDT", "price": 0.103, "volume_quote": 1_200_000.0, "rate": 0.04},
        },
        binance_klines_fn=lambda _s, **_k: state_now["bars"],
        ourbit_symbols_fn=lambda: [{"base": "ARB", "symbol": "ARB_USDT", "status": 1, "price": 0.103, "volume_quote": 300_000, "rate_24h": 0.06}],
        ourbit_klines_fn=lambda *_a, **_k: [],
    )
    assert worker.step(now_ms=now_ms) == 1
    assert len(sent) == 1
    assert "VIVA-HYMY-S0000001" in sent[0]
    assert "ARBUSDT" in sent[0]
    assert "#74" in sent[0] and "$724.00M" in sent[0]
    assert "DIRECTION: BUY (SPOT)" in sent[0]
    assert "Binance + Ourbit" in sent[0]
    assert worker.last_diag["cred_source"] == "mock"
    assert worker.last_diag["bn_eligible"] == 1
    # Verify KV prefix is sm_spot_hunter:, NEVER spot_!
    assert all(k.startswith("sm_spot_hunter:") for k in kv)
    assert not any(k.startswith("spot_") for k in kv)

    # Immediate re-scan respects 8h cooldown.
    assert worker.step(now_ms=now_ms + 60_000) == 0

    # After 9h cooldown expires (with fresh candles), can publish again.
    shift = 9 * 3_600_000
    state_now["t"] = now_ms + shift
    state_now["bars"] = [
        {**b, "open_time_ms": b["open_time_ms"] + shift, "close_time_ms": b["close_time_ms"] + shift}
        for b in bars
    ]
    assert worker.step(now_ms=now_ms + shift) == 1
    # Owner 2026-12-21 domino law: a repeat of the same symbol keeps the
    # FIRST unique code and becomes an UPDATE reply — never a new card with
    # a fresh code.
    assert "VIVA-HYMY-S0000001" in sent[1]
    assert "UPDATE #2" in sent[1]


def test_binance_stale_delisted_filter_and_ourbit_iso_timestamp():
    clear_spot_cache()
    now_ms = 1_797_511_338_000
    old_ms = now_ms - 28 * 86_400_000

    class _Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self):
            return [
                {"symbol": "ARBUSDT", "openPrice": "0.10", "lastPrice": "0.105", "quoteVolume": "5000000", "count": 40000, "openTime": now_ms - 86_400_000, "closeTime": now_ms},
                {"symbol": "EOSUSDT", "openPrice": "0.78", "lastPrice": "0.79", "quoteVolume": "924391", "count": 4001, "openTime": old_ms - 86_400_000, "closeTime": old_ms},
                {"symbol": "LINAUSDT", "openPrice": "0.0003", "lastPrice": "0.00033", "quoteVolume": "176157", "count": 4001, "openTime": old_ms - 86_400_000, "closeTime": old_ms},
                {"symbol": "ZEROUSDT", "openPrice": "1.0", "lastPrice": "1.0", "quoteVolume": "0", "count": 0, "openTime": now_ms - 86_400_000, "closeTime": now_ms},
            ]

    rows = get_binance_spot_24h_tickers(ttl_seconds=0, getter=lambda *_a, **_k: _Resp())
    assert [r["base"] for r in rows] == ["ARB"]
    assert rows[0]["close_time_ms"] == now_ms

    # ISO-8601 openTime, ratio-to-pct percentChangeVolume24h, and ST flag.
    ob = normalize_ourbit_symbol_row({
        "currency": "USUAL",
        "fullName": "USUAL",
        "status": 1,
        "openTime": "2026-12-07T08:00:00.000+00:00",
        "firstOpenTime": "2026-12-07T08:00:00.000+00:00",
        "percentChangeVolume24h": 0.0635,
        "stLabelSwitch": 1,
        "c": "0.01037",
        "a": "31445",
    })
    assert ob["open_time_ms"] > 1_790_000_000_000
    assert ob["vol_change_24h_pct"] == pytest.approx(6.35)
    assert ob["st_label"] is True


def test_credibility_and_symbol_classification_regressions():
    # Legit tokens that previously hit false positives
    assert is_pure_crypto_spot_asset("SYRUP", full_name="Maple Finance", exclude_megacaps=True) is True
    assert is_pure_crypto_spot_asset("ONDO", full_name="Ondo", concept_plate=["ob_trade_zone_rwa"], exclude_megacaps=True) is True
    assert is_pure_crypto_spot_asset("SUI", exclude_megacaps=True) is True
    assert is_pure_crypto_spot_asset("LINK", exclude_megacaps=True) is True
    assert is_pure_crypto_spot_asset("BTC", exclude_megacaps=True) is False
    assert is_pure_crypto_spot_asset("ETHUP", exclude_megacaps=True) is False
    # Tokenized Ondo stock still rejected
    assert is_pure_crypto_spot_asset("MCDON", full_name="McDonald's (Ondo Tokenized)", concept_plate=["ob_trade_zone_ondo"]) is False

    # Credibility gate rejects tap-to-earn, memes, fan tokens, ST, monitoring, low-rank seed
    for bad in ("HMSTR", "DOGS", "NOT", "CATI", "PEPE", "DOGE", "LUNC", "ACM", "1000SATS"):
        assert is_credible_spot_asset(bad, mcap_rank=50) is False
    assert is_credible_spot_asset("ARB", tags=["monitoring"], mcap_rank=74) is False
    assert is_credible_spot_asset("ARB", tags=["meme"], mcap_rank=74) is False
    assert is_credible_spot_asset("ARB", st_label=True, mcap_rank=74) is False
    assert is_credible_spot_asset("NEWX", tags=["seed"], mcap_rank=260) is False
    # Top-200 credible seed & standard projects accepted
    assert is_credible_spot_asset("ENA", tags=["seed", "defi"], mcap_rank=49) is True
    assert is_credible_spot_asset("ARB", tags=["layer1_layer2"], mcap_rank=74) is True
    assert is_credible_spot_asset("SUI", mcap_rank=35) is True


def test_persistent_stealth_accumulation_and_rolling_2h_priority():
    cfg = SpotHunterConfig()
    start_ms = 1_797_200_000_000
    bars = []
    for i in range(28):
        t = start_ms + i * 7_200_000
        bars.append({
            "open_time_ms": t, "close_time_ms": t + 7_200_000 - 1,
            "open": 0.50, "high": 0.51, "low": 0.49, "close": 0.50,
            "volume_quote": 500_000.0, "taker_buy_quote": 245_000.0,
        })
    # Two consecutive steady green buying bars (1.8x vol, 55% buy share)
    for offset, (o, c, v, tb) in enumerate([
        (0.50, 0.512, 800_000.0, 440_000.0),
        (0.512, 0.526, 950_000.0, 525_000.0),
    ]):
        t = start_ms + (28 + offset) * 7_200_000
        bars.append({
            "open_time_ms": t, "close_time_ms": t + 7_200_000 - 1,
            "open": o, "high": c * 1.003, "low": o * 0.997, "close": c,
            "volume_quote": v, "taker_buy_quote": tb,
        })
    now_ms = start_ms + 30 * 7_200_000 + 1000
    sig = score_binance_candidate("SUI", bars, cfg=cfg, now_ms=now_ms, also_on_ourbit=True, mcap_rank=35, market_cap_usd=2_340_000_000.0)
    assert sig is not None
    assert sig.accum_mode == "PERSISTENT"
    assert sig.persistent_bars >= 2
    assert sig.score >= 65

    # Rolling 2h acceleration beats an exhausted +20% 24h gainer when binance_top_k=1.
    checked = []
    worker = SpotHunterWorker(
        cfg=SpotHunterConfig(binance_top_k=1),
        publisher=None,
        next_code_fn=lambda: "VIVA-HYMY-S0000001",
        credibility_fn=lambda **_k: {
            "PUMPED": {"rank": 80, "market_cap": 500_000_000.0, "source": "mock"},
            "FRESH": {"rank": 80, "market_cap": 500_000_000.0, "source": "mock"},
        },
        binance_tickers_fn=lambda: [
            {"symbol": "PUMPEDUSDT", "base": "PUMPED", "price": 0.005, "volume_quote": 6_000_000, "rate_24h": 0.25, "close_time_ms": now_ms - 1000, "trade_count": 20_000},
            {"symbol": "FRESHUSDT", "base": "FRESH", "price": 0.52, "volume_quote": 6_000_000, "rate_24h": 0.02, "close_time_ms": now_ms - 1000, "trade_count": 20_000},
        ],
        binance_rolling_2h_fn=lambda *_a, **_k: {
            "PUMPED": {"volume_quote": 200_000.0, "rate": -0.01},
            "FRESH": {"volume_quote": 2_500_000.0, "rate": 0.04},
        },
        binance_klines_fn=lambda sym, **_k: (checked.append(sym), [])[1],
        ourbit_symbols_fn=lambda: [],
    )
    worker.scan_once(now_ms=now_ms)
    assert checked == ["FRESHUSDT"]


def test_credible_spot_metadata_merge_and_fallback():
    clear_spot_cache()

    def _fail_get(*_a, **_k):
        raise RuntimeError("rate limited")

    fb = get_credible_spot_metadata(max_rank=300, min_mcap_usd=50_000_000, ttl_seconds=60, getter=_fail_get)
    assert "ARB" in fb and "SUI" in fb
    assert "HMSTR" not in fb and "DOGS" not in fb and "BTC" not in fb and "DOGE" not in fb
    assert fb["ARB"]["source"] == "static_fallback"

    # CoinGecko + Binance product tags merge: drops synthetic USD stable, monitoring, memes, and rank > 300.
    clear_spot_cache()

    class _R:
        def __init__(self, payload, status_code=200):
            self._p = payload
            self.status_code = status_code
        def json(self):
            return self._p

    def _ok_get(url, params=None, **_k):
        if "get-products" in url:
            return _R({"data": [
                {"b": "ARB", "q": "USDT", "st": "TRADING", "c": "0.10", "cs": 7_000_000_000, "tags": ["layer1_layer2"]},
                {"b": "MON", "q": "USDT", "st": "TRADING", "c": "0.50", "cs": 500_000_000, "tags": ["monitoring"]},
            ]})
        if (params or {}).get("page", 1) == 1:
            return _R([
                {"symbol": "arb", "name": "Arbitrum", "market_cap_rank": 74, "market_cap": 724_000_000, "current_price": 0.10},
                {"symbol": "ondo", "name": "Ondo", "market_cap_rank": 62, "market_cap": 1_020_000_000, "current_price": 0.21},
                {"symbol": "avusd", "name": "Avant USD", "market_cap_rank": 190, "market_cap": 120_000_000, "current_price": 1.00},
                {"symbol": "mon", "name": "MonCoin", "market_cap_rank": 120, "market_cap": 250_000_000, "current_price": 0.50},
                {"symbol": "pepe", "name": "Pepe", "market_cap_rank": 40, "market_cap": 1_500_000_000, "current_price": 0.00001},
                {"symbol": "hmstr", "name": "Hamster Kombat", "market_cap_rank": 1309, "market_cap": 6_200_000, "current_price": 0.000098},
                {"symbol": "btc", "name": "Bitcoin", "market_cap_rank": 1, "market_cap": 920_000_000_000, "current_price": 45_700},
            ])
        return _R([])

    merged = get_credible_spot_metadata(max_rank=300, min_mcap_usd=50_000_000, ttl_seconds=60, getter=_ok_get)
    assert set(merged.keys()) == {"ARB", "ONDO"}
    assert merged["ARB"]["source"] == "coingecko+binance"


def test_spot_hunter_and_activity_reports_default_channels(monkeypatch):
    from smart_money.config import SmartMoneyConfig

    monkeypatch.delenv("SPOT_HUNTER_CHAT_ID", raising=False)
    monkeypatch.delenv("ACTIVITY_REPORTS_CHAT_ID", raising=False)
    monkeypatch.delenv("CHAT_ID_SWING_MID", raising=False)
    monkeypatch.setenv("CHAT_ID_SPOT", "-100111")
    monkeypatch.setenv("CHAT_ID_TF_2H_4H", "-100222")
    monkeypatch.setenv("CHAT_ID_TF_15M_1H", "-100333")
    cfg = SmartMoneyConfig.from_env()
    assert cfg.spot_hunter_chat_id == "-100111"
    assert cfg.activity_reports_chat_id == "-100222"
    assert cfg.ourbit_innovation_chat_id == "-100333"

    monkeypatch.setenv("SPOT_HUNTER_CHAT_ID", "-100999")
    monkeypatch.setenv("ACTIVITY_REPORTS_CHAT_ID", "-100888")
    cfg2 = SmartMoneyConfig.from_env()
    assert cfg2.spot_hunter_chat_id == "-100999"
    assert cfg2.activity_reports_chat_id == "-100888"


def test_albrox_mid_tf_suppressed_only_when_sm_enabled_on_mid_tf(monkeypatch):
    from analysis.models import SignalCandidate
    import bot.messages_v7 as mv7

    monkeypatch.setattr(mv7, "CHAT_ID_SWING_MID", "-100222")
    monkeypatch.delenv("ACTIVITY_REPORTS_CHAT_ID", raising=False)
    monkeypatch.setenv("SMART_MONEY_ENABLED", "1")
    cand = SignalCandidate(
        signal_id="a-test", symbol="BTCUSDT", style="SWING",
        setup_code="ALBROX", setup_name="ALBROX", strategy_fa="ALBROX",
        direction="LONG", score=95, status="CONFIRMED",
        entry_zone_bottom=99.0, entry_zone_top=100.0, planned_entry=100.0,
        sl=97.0, tp1=103.0, tp2=106.0, rr_tp1=1.0, rr_tp2=2.0,
        bias="BULLISH", trigger_timeframe="2h",
        metadata={"public_code": "VIVA-9998"},
    )
    assert mv7.tf_channel_publish_confirmed(cand) == 0


def test_two_tier_high_growth_watchlist_and_single_best_alt_venue():
    from data.ourbit_spot import (
        get_bitget_spot_deals,
        get_bitget_spot_depth,
        get_bitget_spot_klines,
        get_bitget_spot_tickers,
        get_gate_spot_deals,
        get_gate_spot_depth,
        get_gate_spot_klines,
        get_gate_spot_tickers,
    )
    from smart_money.spot_hunter import DEFAULT_WATCHLIST_BASES, normalize_watchlist

    assert len(DEFAULT_WATCHLIST_BASES) == 13
    assert "IRYS" in DEFAULT_WATCHLIST_BASES and "JCT" in DEFAULT_WATCHLIST_BASES
    assert normalize_watchlist("jct/usdt، EVAA_USDT, evaa, BTC, USDT, irys") == ["JCT", "EVAA", "IRYS"]

    clear_spot_cache()
    now_ms = 1_797_520_000_000

    class _Resp:
        def __init__(self, payload):
            self.status_code = 200
            self._p = payload
        def raise_for_status(self): pass
        def json(self): return self._p

    # High-growth tier (rank <= 1200, mcap >= $5M) allows seed-tagged INIT (#366),
    # while still blocking monitoring and meme projects.
    def _cg_get(url, params=None, **_k):
        if "coingecko" in url and (params or {}).get("page", 1) == 1:
            return _Resp([
                {"symbol": "init", "name": "Initia", "market_cap_rank": 366, "market_cap": 51_400_000, "current_price": 0.23},
                {"symbol": "evaa", "name": "EVAA Protocol", "market_cap_rank": 1088, "market_cap": 9_290_000, "current_price": 0.52},
                {"symbol": "badm", "name": "BadMon", "market_cap_rank": 120, "market_cap": 200_000_000, "current_price": 0.4},
                {"symbol": "pepe", "name": "Pepe", "market_cap_rank": 40, "market_cap": 4_000_000_000, "current_price": 0.00001},
            ])
        if "binance.com/bapi" in url:
            return _Resp({"data": [
                {"b": "INIT", "q": "USDT", "an": "Initia", "st": "TRADING", "c": "0.23", "cs": "220000000", "tags": ["seed"]},
                {"b": "BADM", "q": "USDT", "an": "BadMon", "st": "TRADING", "c": "0.4", "cs": "500000000", "tags": ["monitoring"]},
            ]})
        return _Resp([])

    meta = get_credible_spot_metadata(max_rank=1200, min_mcap_usd=5_000_000, ttl_seconds=60, getter=_cg_get)
    assert "INIT" in meta and "EVAA" in meta
    assert "BADM" not in meta and "PEPE" not in meta

    # Verify Gate & Bitget parsers normalize payloads identically.
    g_t = get_gate_spot_tickers(ttl_seconds=0, getter=lambda *_a, **_k: _Resp([
        {"currency_pair": "EVAA_USDT", "last": "0.52", "quote_volume": "4580000", "change_percentage": "12.5", "high_24h": "0.55", "low_24h": "0.46"},
    ]))
    assert g_t[0]["base"] == "EVAA" and g_t[0]["rate_24h"] == pytest.approx(0.125)
    g_k = get_gate_spot_klines("EVAA_USDT", ttl_seconds=0, getter=lambda *_a, **_k: _Resp([
        [str(now_ms // 1000 - 3600), "100000", "0.52", "0.53", "0.50", "0.51", "192307", "true"],
    ]))
    assert g_k[0]["open"] == pytest.approx(0.51) and g_k[0]["volume_quote"] == pytest.approx(100_000.0)
    assert get_gate_spot_deals("EVAA_USDT", getter=lambda *_a, **_k: _Resp([
        {"price": "0.52", "amount": "100", "side": "buy", "create_time_ms": str(now_ms)},
    ]))[0]["is_buy"] is True
    assert get_gate_spot_depth("EVAA_USDT", getter=lambda *_a, **_k: _Resp(
        {"bids": [["0.519", "1000"]], "asks": [["0.521", "1000"]]},
    ))["bids"][0][0] == pytest.approx(0.519)

    b_t = get_bitget_spot_tickers(ttl_seconds=0, getter=lambda *_a, **_k: _Resp({"code": "00000", "data": [
        {"symbol": "JCTUSDT", "lastPr": "0.0008", "usdtVolume": "266000", "change24h": "0.08", "high24h": "0.0009", "low24h": "0.0007"},
    ]}))
    assert b_t[0]["base"] == "JCT" and b_t[0]["volume_quote"] == pytest.approx(266_000.0)
    b_k = get_bitget_spot_klines("JCTUSDT", ttl_seconds=0, getter=lambda *_a, **_k: _Resp({"code": "00000", "data": [
        [str(now_ms - 3_600_000), "0.00075", "0.00082", "0.00074", "0.0008", "10000000", "8000", "8000"],
    ]}))
    assert b_k[0]["close"] == pytest.approx(0.0008) and b_k[0]["volume_quote"] == pytest.approx(8000.0)
    assert get_bitget_spot_deals("JCTUSDT", getter=lambda *_a, **_k: _Resp({"code": "00000", "data": [
        {"price": "0.0008", "size": "5000", "side": "sell", "ts": str(now_ms)},
    ]}))[0]["is_buy"] is False
    assert get_bitget_spot_depth("JCTUSDT", getter=lambda *_a, **_k: _Resp({"code": "00000", "data":
        {"bids": [["0.00079", "500000"]], "asks": [["0.00081", "500000"]]},
    }))["asks"][0][0] == pytest.approx(0.00081)

    # Worker picks Gate for EVAA ($4.58M > Bitget $900K > Ourbit $96K) so klines are fetched ONCE,
    # and watchlist JCT (outside cred_map & ourbit_top_k=1) is still scanned on Bitget.
    def _mk_hourly(px=0.50, base_v=20_000.0, spike_v=140_000.0):
        t_base = ((now_ms // 7_200_000) - 24) * 7_200_000
        out = []
        for i in range(48):
            t = t_base + i * 3_600_000
            if i >= 46:
                out.append({"open_time_ms": t, "close_time_ms": t + 3_599_999, "open": px, "high": px * 1.07, "low": px * 0.99, "close": px * 1.06, "volume_quote": spike_v / 2})
            else:
                out.append({"open_time_ms": t, "close_time_ms": t + 3_599_999, "open": px, "high": px * 1.01, "low": px * 0.99, "close": px, "volume_quote": base_v / 2})
        return out

    calls = {"gate": [], "bitget": [], "ourbit": []}
    good_deals = [
        {"price": 0.53 + (i % 4) * 0.0005, "qty": 500 + i * 73, "quote_usd": (500 + i * 73) * 0.53,
         "is_buy": (i % 5 != 0), "ts_ms": now_ms - i * 1000}
        for i in range(30)
    ]
    good_depth = {"bids": [(0.529, 10_000), (0.525, 10_000)], "asks": [(0.531, 10_000)]}
    kv = {"sm_spot_hunter:watchlist_v1": {"symbols": ["JCT"]}}
    sent = []

    class _Pub:
        def send(self, txt, **_kw): sent.append(txt)

    seq = {"n": 0}
    def _next_code():
        seq["n"] += 1
        return f"VIVA-HYMY-S{seq['n']:07d}"

    w = SpotHunterWorker(
        cfg=SpotHunterConfig(ourbit_top_k=1),
        publisher=_Pub(),
        next_code_fn=_next_code,
        kv_get=lambda k, d=None: kv.get(k, d),
        kv_set=lambda k, v: kv.__setitem__(k, v),
        credibility_fn=lambda **_k: {
            "EVAA": {"rank": 1088, "market_cap": 9_290_000.0, "source": "mock"},
        },
        binance_tickers_fn=lambda: [],
        ourbit_symbols_fn=lambda: [
            {"base": "EVAA", "symbol": "EVAA_USDT", "status": 1, "price": 0.52, "volume_quote": 96_000, "rate_24h": 0.05},
            {"base": "JCT", "symbol": "JCT_USDT", "status": 1, "price": 0.52, "volume_quote": 38_000, "rate_24h": 0.05},
        ],
        ourbit_klines_fn=lambda p, **_k: calls["ourbit"].append(p) or [],
        gate_tickers_fn=lambda: [
            {"base": "EVAA", "symbol": "EVAA_USDT", "price": 0.52, "volume_quote": 4_580_000, "rate_24h": 0.05},
        ],
        gate_klines_fn=lambda p, **_k: calls["gate"].append(p) or _mk_hourly(0.50),
        gate_deals_fn=lambda _p: good_deals,
        gate_depth_fn=lambda _p: good_depth,
        bitget_tickers_fn=lambda: [
            {"base": "EVAA", "symbol": "EVAAUSDT", "price": 0.52, "volume_quote": 900_000, "rate_24h": 0.05},
            {"base": "JCT", "symbol": "JCTUSDT", "price": 0.52, "volume_quote": 266_000, "rate_24h": 0.05},
        ],
        bitget_klines_fn=lambda p, **_k: calls["bitget"].append(p) or _mk_hourly(0.50),
        bitget_deals_fn=lambda _p: good_deals,
        bitget_depth_fn=lambda _p: good_depth,
    )
    assert w.step(now_ms=now_ms) == 2
    assert calls["gate"] == ["EVAA_USDT"]
    assert calls["bitget"] == ["JCTUSDT"]
    assert calls["ourbit"] == []
    assert "WATCHLIST" in sent[0] and "Bitget Spot (موجود در اوربیت)" in sent[0]
    assert "HIGH-GROWTH" in sent[1] and "Gate.io Spot (موجود در اوربیت)" in sent[1]


def test_explosive_run_lane_hunts_parabolic_moves():
    """Owner rule 2026-12-19: explosive runs must be hunted, not filtered out."""
    cfg = SpotHunterConfig()

    # A PMM-like run: price above the old $15 cap but inside the explosive
    # ceiling ($60), 24h rate +150%, strong buy flow -> EXPLOSIVE signal.
    bars_run, now_ms = _binance_bars(
        base_px=25.0, surge_close=26.5, surge_high=26.8, prior_vol=150_000.0)
    sig = score_binance_candidate("PMMX", bars_run, cfg=cfg, now_ms=now_ms, rate_24h=1.5)
    assert sig is not None and sig.accum_mode == "EXPLOSIVE"
    assert sig.price == pytest.approx(26.5)
    assert any("انفجاری" in r for r in sig.reasons)

    # Above the explosive ceiling ($60) -> still rejected.
    bars_hot, now_ms = _binance_bars(
        base_px=65.0, surge_close=68.0, surge_high=69.0, prior_vol=150_000.0)
    assert score_binance_candidate("HOTX", bars_hot, cfg=cfg, now_ms=now_ms, rate_24h=1.5) is None

    # An explosive-looking bar on sell-dominated flow -> rejected.
    bars_dump, now_ms = _binance_bars(
        surge_close=0.073, surge_high=0.074, surge_tb=400_000.0)
    assert score_binance_candidate("DUMX", bars_dump, cfg=cfg, now_ms=now_ms, rate_24h=0.9) is None


def test_bottom_accumulation_lane_tracks_real_accum_at_lows():
    """Owner rule 2026-12-19: quiet accumulation at the bottom zone is tracked."""
    cfg = SpotHunterConfig()
    # Quiet green candle near the 24h low: vol 2.0x median, buy share 56.7%,
    # tb ratio 2.27 (below the SURGE 2.3 gate) -> BOTTOM_ACCUM lane.
    bars, now_ms = _binance_bars(
        surge_vol=300_000.0, surge_tb=170_000.0,
        surge_close=0.0515, surge_high=0.0518, prior_vol=150_000.0)
    sig = score_binance_candidate(
        "ACCU", bars, cfg=cfg, now_ms=now_ms,
        mcap_rank=35, market_cap_usd=250_000_000.0, rate_24h=0.05)
    assert sig is not None and sig.accum_mode == "BOTTOM_ACCUM"
    assert sig.dist_from_low_pct <= 20.0
    assert any("کف" in r for r in sig.reasons)


def test_global_funnel_gates_mcap_8m_and_volume_2m_strict():
    """Owner rule 2026-12-19: mcap floor $8M and 24h volume strictly > $2M."""
    cfg = SpotHunterConfig()
    assert cfg.core_min_mcap_usd == 8_000_000.0
    assert cfg.min_mcap_usd == 8_000_000.0
    assert cfg.min_global_vol_usd == 2_000_000.0

    bars, now_ms = _binance_bars()
    kv = {}
    sent = []
    kline_calls = []

    class _Pub:
        chat_id = "-100999"
        def send(self, text, **_kw):
            sent.append(text)
            return len(sent)

    def _tickers():
        out = []
        for base in ("GOOD", "LOWVOL", "LOWCAP"):
            out.append({
                "symbol": f"{base}USDT", "base": base, "price": 0.103,
                "volume_quote": 5_000_000, "rate_24h": 0.06,
                "close_time_ms": now_ms - 1000, "trade_count": 40_000,
            })
        return out

    worker = SpotHunterWorker(
        cfg=SpotHunterConfig(min_score=65),
        publisher=_Pub(),
        next_code_fn=lambda: "VIVA-HYMY-S0000009",
        kv_get=lambda k, d=None: kv.get(k, d),
        kv_set=lambda k, v: kv.__setitem__(k, v),
        credibility_fn=lambda **_k: {
            "GOOD": {"rank": 100, "market_cap": 9_000_000.0, "volume_24h": 3_000_000.0, "name": "Good Coin", "tags": [], "source": "mock"},
            "LOWVOL": {"rank": 100, "market_cap": 9_000_000.0, "volume_24h": 1_500_000.0, "name": "Low Vol", "tags": [], "source": "mock"},
            "LOWCAP": {"rank": 100, "market_cap": 6_000_000.0, "volume_24h": 5_000_000.0, "name": "Low Cap", "tags": [], "source": "mock"},
        },
        binance_tickers_fn=_tickers,
        binance_rolling_2h_fn=lambda syms, **_k: {},
        binance_klines_fn=lambda _s, **_k: (kline_calls.append(_s), bars)[1],
        ourbit_symbols_fn=lambda: [],
        ourbit_klines_fn=lambda *_a, **_k: [],
    )
    worker.step(now_ms=now_ms)
    # Only GOOD clears both funnel gates; LOWVOL fails the strict $2M volume
    # gate and LOWCAP fails the $8M market-cap floor.
    assert worker.last_diag["bn_eligible"] == 1
    assert kline_calls == ["GOODUSDT"]
def test_bottom_accum_v2_progressive_compression_squeeze():
    """v2 (owner 2026-12-19): sustained multi-bar buying near a compressed
    bottom is tracked BEFORE the explosion, not only single-bar spikes."""
    cfg = SpotHunterConfig()
    t0 = (1_797_200_000_000 // 7_200_000) * 7_200_000
    n = 30
    bars = []
    for i in range(n - 3):
        t = t0 + i * 7_200_000
        bars.append({
            "open_time_ms": t, "close_time_ms": t + 7_200_000 - 1,
            "open": 0.05, "high": 0.0505, "low": 0.0495, "close": 0.05,
            "volume_quote": 150_000.0, "taker_buy_quote": 75_000.0,
        })
    # 2 prior + current = progressive 3-bar accumulation at 1.6x volume,
    # 56% buy share, small green bars inside a tight range.
    for i in range(n - 3, n):
        t = t0 + i * 7_200_000
        bars.append({
            "open_time_ms": t, "close_time_ms": t + 7_200_000 - 1,
            "open": 0.05, "high": 0.0512, "low": 0.0498, "close": 0.0511,
            "volume_quote": 240_000.0, "taker_buy_quote": 134_400.0,
        })
    now_ms = t0 + (n - 1) * 7_200_000 + 7_200_000 + 1000
    sig = score_binance_candidate(
        "ACCU2", bars, cfg=cfg, now_ms=now_ms,
        mcap_rank=10, market_cap_usd=250_000_000.0, rate_24h=0.05)
    assert sig is not None and sig.accum_mode == "BOTTOM_ACCUM"
    assert any("تدریجی" in r for r in sig.reasons)


def test_explosive_forming_fast_path_alerts_on_live_bar():
    """v2: an anomalous move on the FORMING 2h bar alerts immediately."""
    cfg = SpotHunterConfig()
    bars, _closed_now = _binance_bars(
        surge_vol=400_000.0, surge_tb=232_000.0,
        surge_close=0.055, surge_high=0.0558, prior_vol=150_000.0)
    # 45+ minutes into the still-open last bar (is_live=True).
    t_last = bars[-1]["open_time_ms"]
    now_ms = t_last + 50 * 60_000
    sig = score_binance_candidate(
        "FORMX", bars, cfg=cfg, now_ms=now_ms, rate_24h=0.10)
    assert sig is not None and sig.accum_mode == "EXPLOSIVE"
    assert sig.is_live_bar is True
    assert any("شکل‌گیری" in r for r in sig.reasons)

    # Same bar with weak buy share must NOT trip the fast path.
    bars_weak, _ = _binance_bars(
        surge_vol=400_000.0, surge_tb=180_000.0,
        surge_close=0.055, surge_high=0.0558, prior_vol=150_000.0)
    assert score_binance_candidate(
        "FORMW", bars_weak, cfg=cfg, now_ms=now_ms, rate_24h=0.10) is None


def test_pair_alert_budget_caps_escalation_escape_at_4_per_8h():
    # Owner rule 2026-12-19: 8h cooldown OR max 4 alerts per pair per window —
    # even the score-escalation escape can never flood one pair.
    from smart_money.spot_hunter import SpotHunterConfig, SpotHunterWorker

    w = SpotHunterWorker.__new__(SpotHunterWorker)
    w.cfg = SpotHunterConfig()
    w._state = {"recent_ms": [], "cooldowns": {}, "pair_ms": {}}
    t0 = 1_700_000_000_000
    # 4 alerts already logged for ABC inside the 8h window:
    w._state["pair_ms"]["ABC"] = [t0 - 3_600_000, t0 - 2 * 3_600_000,
                                  t0 - 3 * 3_600_000, t0 - 4 * 3_600_000]
    assert not w._can_emit("ABC", 90, t0)          # 5th blocked
    assert w._can_emit("XYZ", 90, t0)              # other pair unaffected
    # After the window slides past the oldest hits, emission resumes.
    w._state["cooldowns"]["ABC"] = {"ts": t0 - 5 * 3_600_000, "score": 70}
    assert w._can_emit("ABC", 90, t0 + 5 * 3_600_000 + 1)
