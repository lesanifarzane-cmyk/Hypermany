"""Phase 2 tests: Ourbit Spot client, crypto-only filter, Spot Hunter (Ourbit-only).

The Spot Hunter is Ourbit Spot-only (owner 2026-12-22): the deleted
Gate/Bitget/Binance stages, ``score_binance_candidate`` and the
``get_credible_spot_metadata`` merge are gone; venue parsing/scoring tests are
re-expressed against the Ourbit pipeline.
"""
from __future__ import annotations

import pytest

import smart_money.completed_volume as _cv
from smart_money.owner_laws import tehran_day_key as olaw_tehran_day_key


@pytest.fixture(autouse=True)
def _stub_completed_volume_gate(monkeypatch):
    """The 2026-12-24 confirmation law (5m/1m >= 1.5x baseline) is a real-data
    law — synthetic tapes in this file are not real candle data.  Inject a
    passing real-like ratio so the gate does not silently disable the whole
    spot lane in CI; the real gate logic is covered by the dedicated tests in
    tests/test_completed_volume_gate.py."""
    monkeypatch.setattr(_cv, "completed_volume_ratios",
                        lambda *a, **k: {"ratio_5m": 2.0, "ratio_1m": 1.8,
                                         "vol_base_5m": 1.0, "vol_base_1m": 1.0,
                                         "baseline_5m": 0.5, "baseline_1m": 0.5})


from data.ourbit_spot import (
    aggregate_bars_to_2h,
    clear_spot_cache,
    get_ourbit_spot_credibility,
    is_credible_spot_asset,
    is_pure_crypto_spot_asset,
    normalize_ourbit_symbol_row,
)
from smart_money.spot_hunter import (
    DEFAULT_WATCHLIST_BASES,
    SpotHunterConfig,
    SpotHunterWorker,
    evaluate_ourbit_wash_trade,
    format_spot_hunter_card_fa,
    normalize_watchlist,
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


# ── Ourbit scoring fixtures ────────────────────────────────────────────────


def _bars(*, base_px=0.05, surge_vol=1_200_000.0, surge_close=0.054,
          surge_high=0.0545, prior_vol=150_000.0, n=30,
          start_ms=1_797_200_000_000):
    """2h-spaced bars: n-1 quiet bars + one surging (closed) bar."""
    bars = []
    for i in range(n - 1):
        t = start_ms + i * 7_200_000
        bars.append({
            "open_time_ms": t, "close_time_ms": t + 7_200_000 - 1,
            "open": base_px, "high": base_px * 1.02, "low": base_px * 0.98,
            "close": base_px * 1.002, "volume_quote": prior_vol,
        })
    t_last = start_ms + (n - 1) * 7_200_000
    bars.append({
        "open_time_ms": t_last, "close_time_ms": t_last + 7_200_000 - 1,
        "open": base_px, "high": surge_high, "low": base_px * 0.995,
        "close": surge_close, "volume_quote": surge_vol,
    })
    return bars, t_last + 7_200_000 + 1000


def _good_deals(n=24, *, buy_share=None):
    """n synthetic deals with quote-weighted buy share ≈ target (0.75 default).

    Deals are varied-qty; buys are allocated to the largest quotes so the
    effective share tracks ``buy_share`` (the wash guard reads vol-weighted
    share, not the deal-count share).
    """
    target = float(buy_share) if buy_share is not None else 0.75
    deals = []
    for i in range(n):
        qty = 1000 + i * 137
        deals.append({
            "price": 0.05 + i * 0.00001,
            "qty": qty,
            "quote_usd": 0.05 * qty,
            "is_buy": False,
        })
    total_q = sum(d["quote_usd"] for d in deals)
    target_q = total_q * target
    acc = 0.0
    for d in sorted(deals, key=lambda d: -d["quote_usd"]):
        if acc >= target_q:
            break
        d["is_buy"] = True
        acc += d["quote_usd"]
    return deals


def _depth():
    """Plausible orderbook: ~$7K bids inside 2%, ~0.4% spread."""
    return {
        "bids": [(0.0499, 60_000), (0.0495, 80_000)],
        "asks": [(0.0501, 60_000), (0.0505, 80_000)],
    }


def _score(base, bars, *, now_ms=None, buy_share=None, **kw):
    return score_ourbit_candidate(
        base, bars,
        deals_loader=lambda _p: _good_deals(buy_share=buy_share),
        depth_loader=lambda _p: _depth(),
        cfg=kw.pop("cfg", None) or SpotHunterConfig(),
        now_ms=now_ms,
        **kw,
    )


def test_ourbit_scoring_accepts_clean_surge_and_rejects_sell_or_wick():
    bars, now_ms = _bars()
    sig = _score("AKE", bars, now_ms=now_ms, also_on_ourbit=True)
    assert sig is not None
    assert sig.grade in {"A+", "A", "B"}
    assert sig.vol_ratio == pytest.approx(8.0, rel=0.05)
    assert sig.primary_venue == "OURBIT"
    assert sig.is_watchlist is False

    # Owner 2026-12-25: wash guard + score gate REMOVED -- sell-dominated
    # flow no longer rejects; it shadow-counts and emits (the remaining
    # laws -- completed volume, structure, lane requirements -- decide).
    rj_sell: dict[str, int] = {}
    bars_sell, now_ms = _bars()
    sig_sell = _score("AKE", bars_sell, now_ms=now_ms, buy_share=0.45,
                      rejects=rj_sell)
    assert rj_sell.get("shadow_wash_weak_buy_share", 0) >= 1
    assert sig_sell is not None and sig_sell.accum_mode == "SURGE"

    # Huge upper wick rejection -> rejected.
    bars_wick, now_ms = _bars(surge_close=0.0505, surge_high=0.065)
    assert _score("AKE", bars_wick, now_ms=now_ms) is None

    # Owner rule 2026-12-19: a parabolic +45% bar with strong buy flow is now a
    # hunted EXPLOSIVE signal (was rejected by the old anti-chase band).
    bars_chase, now_ms = _bars(surge_close=0.073, surge_high=0.074)
    sig_chase = _score("AKE", bars_chase, now_ms=now_ms, rate_24h=0.6)
    assert sig_chase is not None and sig_chase.accum_mode == "EXPLOSIVE"
    # ...but a pumped bar without real buy support is still rejected.
    bars_chase_sell, now_ms = _bars(surge_close=0.073, surge_high=0.074)
    assert _score("AKE", bars_chase_sell, now_ms=now_ms, rate_24h=0.6, buy_share=0.45) is None

    # Owner 2026-12-25 (silence audit): NO hard price cap any more -- the
    # old $15 ceiling excluded every mid-cap above $15 (an extra gate
    # beyond the >= $500k selection law).  A clean $25 surge now scores.
    bars_hi, now_ms = _bars(base_px=25.0, surge_close=26.5, surge_high=26.8)
    sig_hi = _score("HIGH", bars_hi, now_ms=now_ms)
    assert sig_hi is not None and sig_hi.price > 15.0

    # Stale candle (>6h old) -> rejected.
    bars_old, now_ms = _bars()
    assert _score("ARB", bars_old, now_ms=now_ms + 8 * 3_600_000) is None

    # Below the Ourbit 2h current-bar volume floor -> rejected.
    bars_thin, now_ms = _bars(surge_vol=50_000.0, surge_close=0.054, surge_high=0.0545)
    assert _score("ARB", bars_thin, now_ms=now_ms) is None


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
    bars, now_ms = _bars()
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
            "ARB": {"rank": 74, "market_cap": 724_000_000.0, "name": "Arbitrum",
                    "tags": ["layer1_layer2"], "trading_status": "TRADING", "source": "mock"},
        },
        ourbit_symbols_fn=lambda: [
            {"base": "ARB", "symbol": "ARB_USDT", "status": 1, "price": 0.103,
             "volume_quote": 5_000_000, "rate_24h": 0.06},
            {"base": "HMSTR", "symbol": "HMSTR_USDT", "status": 1, "price": 0.000098,
             "volume_quote": 8_000_000, "rate_24h": 0.18},
            {"base": "DOGS", "symbol": "DOGS_USDT", "status": 1, "price": 0.000021,
             "volume_quote": 8_000_000, "rate_24h": 0.15},
            {"base": "USDT", "symbol": "USDT_USDT", "status": 1, "price": 1.0,
             "volume_quote": 9_000_000, "rate_24h": 0.0},
        ],
        ourbit_klines_fn=lambda _p, **_k: state_now["bars"],
        ourbit_deals_fn=lambda _p: _good_deals(),
        ourbit_depth_fn=lambda _p: _depth(),
    )
    assert worker.step(now_ms=now_ms) == 1
    assert len(sent) == 1
    assert "VIVA-HYMY-S0000001" in sent[0]
    assert "ARBUSDT" in sent[0]
    assert "#74" in sent[0] and "$724.00M" in sent[0]
    # Owner 2026-12-25: VSMS mirror format -- direction rides the symbol
    # line (لانگ), venue lives in the market-quality section.
    assert "VSMS · جریان سفارشات اسپات" in sent[0]
    assert "لانگ" in sent[0]
    assert "Ourbit Spot" in sent[0]
    assert worker.last_diag["cred_source"] == "mock"
    # Verify KV prefix is sm_spot_hunter:, NEVER spot_!
    # (Owner 2026-12-29: the cross-lane ``sm_dayopen:`` marker is the
    # only other namespace the hunter writes.)
    assert all(k.startswith(("sm_spot_hunter:", "sm_dayopen:")) for k in kv)
    assert not any(k.startswith("spot_") for k in kv)

    # Immediate re-scan respects 8h cooldown.
    assert worker.step(now_ms=now_ms + 60_000) == 0

    # Owner 2026-12-29 one-OPEN-position law: even after the 8h
    # cooldown expires, while the previous spot position is still
    # OPEN (no TP3/SL close yet) NO new standalone may publish --
    # severe moves ride domino updates under the original code.
    shift = 9 * 3_600_000
    state_now["t"] = now_ms + shift
    state_now["bars"] = [
        {**b, "open_time_ms": b["open_time_ms"] + shift,
         "close_time_ms": b["close_time_ms"] + shift}
        for b in bars
    ]
    assert worker.step(now_ms=now_ms + shift) == 0
    assert len(sent) == 1
    # Once the position CLOSES, the next signal is a FRESH standalone
    # card with a NEW unique code.  Owner 2026-12-29: the daily law
    # still bars a same-day re-open (06:00 Tehran window), so the
    # fresh signal must land in the NEXT trading day.
    worker._state["cooldowns"]["ARB"]["status"] = "CLOSED"
    worker._save_state()
    _day_shift = 21 * 3_600_000
    assert olaw_tehran_day_key(now_ms) != olaw_tehran_day_key(
        now_ms + shift + _day_shift + 60_000)
    state_now["t"] = now_ms + shift + _day_shift
    state_now["bars"] = [
        {**b, "open_time_ms": b["open_time_ms"] + _day_shift,
         "close_time_ms": b["close_time_ms"] + _day_shift}
        for b in state_now["bars"]
    ]
    assert worker.step(now_ms=now_ms + shift + _day_shift + 60_000) == 1
    assert "VIVA-HYMY-S0000002" in sent[1]
    assert "UPDATE" not in sent[1]


def test_ourbit_iso_timestamp_normalization():
    # Ourbit ISO-8601 openTime + ratio-to-pct percentChangeVolume24h + ST flag.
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


def test_persistent_stealth_accumulation_and_ourbit_stage_order():
    cfg = SpotHunterConfig()
    start_ms = 1_797_200_000_000
    bars = []
    for i in range(28):
        t = start_ms + i * 7_200_000
        bars.append({
            "open_time_ms": t, "close_time_ms": t + 7_200_000 - 1,
            "open": 0.50, "high": 0.51, "low": 0.49, "close": 0.50,
            "volume_quote": 500_000.0,
        })
    # Two consecutive steady green buying bars (1.8x vol, 55%+ buy share)
    for offset, (o, c, v) in enumerate([
        (0.50, 0.512, 1_400_000.0),
        (0.512, 0.526, 1_500_000.0),
    ]):
        t = start_ms + (28 + offset) * 7_200_000
        bars.append({
            "open_time_ms": t, "close_time_ms": t + 7_200_000 - 1,
            "open": o, "high": c * 1.003, "low": o * 0.997, "close": c,
            "volume_quote": v,
        })
    now_ms = start_ms + 30 * 7_200_000 + 1000
    sig = _score("SUI", bars, now_ms=now_ms, mcap_rank=35, market_cap_usd=2_340_000_000.0)
    assert sig is not None
    assert sig.persistent_bars >= 2
    assert sig.score >= 65

    # Watchlist item keeps the stage alive even outside the cred_map; the
    # chosen pair must be the Ourbit pair (suite used to scan several venues).
    checked = []
    worker = SpotHunterWorker(
        cfg=SpotHunterConfig(ourbit_top_k=1),
        publisher=None,
        next_code_fn=lambda: "VIVA-HYMY-S0000001",
        credibility_fn=lambda **_k: {
            "PUMPED": {"rank": 80, "market_cap": 500_000_000.0, "source": "mock"},
            "FRESH": {"rank": 80, "market_cap": 500_000_000.0, "source": "mock"},
        },
        ourbit_symbols_fn=lambda: [
            {"base": "PUMPED", "symbol": "PUMPED_USDT", "status": 1, "price": 0.005,
             "volume_quote": 6_000_000, "rate_24h": 0.25},
            {"base": "FRESH", "symbol": "FRESH_USDT", "status": 1, "price": 0.52,
             "volume_quote": 6_000_000, "rate_24h": 0.02},
        ],
        ourbit_klines_fn=lambda p, **_k: (checked.append(p), [])[1],
        ourbit_deals_fn=lambda _p: _good_deals(),
        ourbit_depth_fn=lambda _p: _depth(),
    )
    worker.scan_once(now_ms=now_ms)
    # Only the top-ranked Ourbit row is checked (top_k=1); the watchlist /
    # overflow row is dropped entirely.
    assert checked == ["PUMPED_USDT"]


def test_ourbit_credibility_map_shape_and_fallback():
    clear_spot_cache()

    def _fail_get(*_a, **_k):
        raise RuntimeError("rate limited")

    fb = get_ourbit_spot_credibility(ttl_seconds=60, getter=_fail_get)
    # Network failure -> empty map (no external-venue fallback).
    assert fb == {}

    clear_spot_cache()

    class _R:
        def __init__(self, payload, status_code=200):
            self._p = payload
            self.status_code = status_code

        def raise_for_status(self): pass

        def json(self): return self._p

    def _ok_get(url, params=None, **_k):
        return _R({"data": {"USDT": [
            {"currency": "arb", "fullName": "Arbitrum", "status": 1, "c": "0.10", "a": "5000000"},
            {"currency": "ondo", "fullName": "Ondo", "status": 1, "c": "0.21", "a": "9000000"},
            {"currency": "avusd", "fullName": "Avant USD", "status": 1, "c": "1.00", "a": "8000000"},
            {"currency": "pepe", "fullName": "Pepe", "status": 1, "c": "0.00001", "a": "4000000"},
            {"currency": "btc", "fullName": "Bitcoin", "status": 1, "c": "45_700", "a": "90000000000"},
            {"currency": "old", "fullName": "Old", "status": 0, "c": "0.10", "a": "3000000"},
        ]}})

    merged = get_ourbit_spot_credibility(ttl_seconds=60, getter=_ok_get)
    # Pure-crypto gate only (the hunter applies the credible/meme gate per row):
    # stables (AVUSD), BTC (megacap) and pending-status rows are dropped.
    assert set(merged.keys()) == {"ARB", "ONDO", "PEPE"}
    assert merged["ARB"]["source"] == "ourbit"
    assert merged["ARB"]["volume_24h"] == pytest.approx(5_000_000.0)
    assert merged["ARB"]["trading_status"] == "TRADING"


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
    from smart_money.spot_hunter import normalize_watchlist

    # 2026-12-24: the 40-token exclusives list is EMPTY for now — the owner
    # will supply it later; the historical sample bases are gone.
    assert len(DEFAULT_WATCHLIST_BASES) == 0
    assert "IRYS" not in DEFAULT_WATCHLIST_BASES and "JCT" not in DEFAULT_WATCHLIST_BASES
    assert normalize_watchlist("jct/usdt، EVAA_USDT, evaa, BTC, USDT, irys") == ["JCT", "EVAA", "IRYS"]

    clear_spot_cache()
    now_ms = 1_797_520_000_000

    def _mk_hourly(px=0.50, base_v=20_000.0, spike_v=140_000.0):
        t_base = ((now_ms // 7_200_000) - 24) * 7_200_000
        out = []
        for i in range(48):
            t = t_base + i * 3_600_000
            if i >= 46:
                out.append({"open_time_ms": t, "close_time_ms": t + 3_599_999, "open": px, "high": px * 1.07,
                            "low": px * 0.99, "close": px * 1.06, "volume_quote": spike_v / 2})
            else:
                out.append({"open_time_ms": t, "close_time_ms": t + 3_599_999, "open": px, "high": px * 1.01,
                            "low": px * 0.99, "close": px, "volume_quote": base_v / 2})
        return out

    calls = []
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
        cfg=SpotHunterConfig(),
        publisher=_Pub(),
        next_code_fn=_next_code,
        kv_get=lambda k, d=None: kv.get(k, d),
        kv_set=lambda k, v: kv.__setitem__(k, v),
        credibility_fn=lambda **_k: {
            "EVAA": {"rank": 1088, "market_cap": 9_290_000.0, "source": "mock"},
        },
        ourbit_symbols_fn=lambda: [
            {"base": "EVAA", "symbol": "EVAA_USDT", "status": 1, "price": 0.52,
             "volume_quote": 1_200_000, "rate_24h": 0.05},
            {"base": "JCT", "symbol": "JCT_USDT", "status": 1, "price": 0.52,
             "volume_quote": 60_000, "rate_24h": 0.05},
        ],
        ourbit_klines_fn=lambda p, **_k: (calls.append(p), _mk_hourly(0.50))[1],
        ourbit_deals_fn=lambda _p: good_deals,
        ourbit_depth_fn=lambda _p: good_depth,
    )
    assert w.step(now_ms=now_ms) == 2
    # Both rows go through the single Ourbit stage (no other venue).
    # Owner 2026-12-29: publish-time ALBROX plan fetches also call the
    # klines fn (futures-style pair shape) -- every call must still be
    # one of the two pool symbols, and both pool scans must happen.
    assert {"EVAA_USDT", "JCT_USDT"} <= set(calls)
    assert set(calls) <= {"EVAA_USDT", "JCT_USDT", "EVAAUSDT", "JCTUSDT"}
    # Watchlist leads the card order; the non-watchlist high-growth row follows.
    assert "WATCHLIST" in sent[0] and "JCTUSDT" in sent[0]
    assert "HIGH-GROWTH" in sent[1] and "EVAAUSDT" in sent[1]


def test_explosive_run_lane_hunts_parabolic_moves():
    """Owner rule 2026-12-19: explosive runs must be hunted, not filtered out."""
    cfg = SpotHunterConfig()

    # A PMM-like run: price above the old $15 cap but inside the explosive
    # ceiling ($60), 24h rate +150%, strong buy flow -> EXPLOSIVE signal.
    bars_run, now_ms = _bars(
        base_px=25.0, surge_close=26.5, surge_high=26.8, prior_vol=150_000.0)
    sig = _score("PMMX", bars_run, now_ms=now_ms, rate_24h=1.5)
    assert sig is not None and sig.accum_mode == "EXPLOSIVE"
    assert sig.price == pytest.approx(26.5)
    assert any("انفجاری" in r for r in sig.reasons)

    # Owner 2026-12-25 (silence audit): the old $60 explosive ceiling is
    # retired with the $15 cap -- selection is volume-law based, so a
    # $65 explosive run with real buy flow is hunted too.
    bars_hot, now_ms = _bars(
        base_px=65.0, surge_close=68.0, surge_high=69.0, prior_vol=150_000.0)
    sig_hot = _score("HOTX", bars_hot, now_ms=now_ms, rate_24h=1.5)
    assert sig_hot is not None and sig_hot.accum_mode == "EXPLOSIVE"
    assert sig_hot.price == pytest.approx(68.0)

    # An explosive-looking bar on sell-dominated flow -> rejected.
    bars_dump, now_ms = _bars(
        surge_close=0.073, surge_high=0.074)
    assert _score("DUMX", bars_dump, now_ms=now_ms, rate_24h=0.9,
                  buy_share=0.45) is None


def test_bottom_accumulation_lane_tracks_real_accum_at_lows():
    """Owner rule 2026-12-19: quiet accumulation at the bottom zone is tracked."""
    cfg = SpotHunterConfig()
    # Quiet green candle near the 24h low: vol ~2.7x median, buy share 75%,
    # comfortably below the EXPLOSIVE lane -> BOTTOM_ACCUM lane.
    bars, now_ms = _bars(
        surge_vol=400_000.0, surge_close=0.0515, surge_high=0.0518,
        prior_vol=150_000.0)
    sig = _score(
        "ACCU", bars, now_ms=now_ms,
        mcap_rank=35, market_cap_usd=250_000_000.0, rate_24h=0.05)
    assert sig is not None and sig.accum_mode == "BOTTOM_ACCUM"
    assert sig.dist_from_low_pct <= 20.0
    assert any("کف" in r for r in sig.reasons)


def test_global_funnel_gates_mcap_8m_and_volume_500k():
    """Owner laws: 24h volume >= $500k (no cap); mcap $8M = tiering only
    since the 2026-12-25 silence audit (credibility no longer intersects)."""
    cfg = SpotHunterConfig()
    assert cfg.core_min_mcap_usd == 8_000_000.0
    assert cfg.min_mcap_usd == 8_000_000.0
    assert cfg.min_global_vol_usd == 500_000.0

    bars, now_ms = _bars()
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
                "base": base, "symbol": f"{base}_USDT", "status": 1, "price": 0.103,
                "volume_quote": 5_000_000, "rate_24h": 0.06,
            })
        return out

    worker = SpotHunterWorker(
        cfg=SpotHunterConfig(min_score=65),
        publisher=_Pub(),
        next_code_fn=lambda: "VIVA-HYMY-S0000009",
        kv_get=lambda k, d=None: kv.get(k, d),
        kv_set=lambda k, v: kv.__setitem__(k, v),
        credibility_fn=lambda **_k: {
            "GOOD": {"rank": 100, "market_cap": 9_000_000.0, "volume_24h": 3_000_000.0,
                     "name": "Good Coin", "tags": [], "trading_status": "TRADING", "source": "mock"},
            "LOWVOL": {"rank": 100, "market_cap": 9_000_000.0, "volume_24h": 400_000.0,
                       "name": "Low Vol", "tags": [], "trading_status": "TRADING", "source": "mock"},
            "LOWCAP": {"rank": 100, "market_cap": 6_000_000.0, "volume_24h": 5_000_000.0,
                       "name": "Low Cap", "tags": [], "trading_status": "TRADING", "source": "mock"},
        },
        ourbit_symbols_fn=_tickers,
        ourbit_klines_fn=lambda p, **_k: (kline_calls.append(p), bars)[1],
        ourbit_deals_fn=lambda _p: _good_deals(),
        ourbit_depth_fn=lambda _p: _depth(),
    )
    worker.step(now_ms=now_ms)
    # Owner 2026-12-25 (silence audit): the funnel law is Ourbit-side
    # >= $500k 24h volume (all three rows carry $5M here) -- credibility
    # mcap/volume metadata is informational (tiering/display) and no
    # longer intersects the universe.  The $500k floor itself is
    # asserted below via min_global_vol_usd and the DDD-style sub-floor
    # exclusion covered in test_silence_audit_20261225.
    assert worker.last_diag["ob_eligible"] == 3
    # Owner 2026-12-29: publish-time ALBROX fetches append further
    # calls for the published symbol(s) after the scan calls.
    assert kline_calls[:3] == ["GOOD_USDT", "LOWVOL_USDT", "LOWCAP_USDT"]
    assert set(kline_calls) <= {"GOOD_USDT", "LOWVOL_USDT", "LOWCAP_USDT",
                                "GOODUSDT", "LOWVOLUSDT", "LOWCAPUSDT"}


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
            "volume_quote": 150_000.0,
        })
    # 2 prior + current = progressive 3-bar accumulation at 1.6x volume,
    # 56% buy share, small green bars inside a tight range.
    for i in range(n - 3, n):
        t = t0 + i * 7_200_000
        bars.append({
            "open_time_ms": t, "close_time_ms": t + 7_200_000 - 1,
            "open": 0.05, "high": 0.0512, "low": 0.0498, "close": 0.0511,
            "volume_quote": 240_000.0,
        })
    now_ms = t0 + (n - 1) * 7_200_000 + 7_200_000 + 1000
    sig = _score(
        "ACCU2", bars, now_ms=now_ms,
        mcap_rank=10, market_cap_usd=250_000_000.0, rate_24h=0.05)
    assert sig is not None and sig.accum_mode == "BOTTOM_ACCUM"
    assert any("تدریجی" in r for r in sig.reasons)


def test_explosive_forming_fast_path_alerts_on_live_bar():
    """v2: an anomalous move on the FORMING 2h bar alerts immediately."""
    cfg = SpotHunterConfig()
    bars, _closed_now = _bars(
        surge_vol=400_000.0,
        surge_close=0.055, surge_high=0.0558, prior_vol=150_000.0)
    # 45+ minutes into the still-open last bar (is_live=True).
    t_last = bars[-1]["open_time_ms"]
    now_ms = t_last + 50 * 60_000
    sig = _score(
        "FORMX", bars, now_ms=now_ms, rate_24h=0.10,
        cfg=SpotHunterConfig(min_score=55))
    assert sig is not None and sig.accum_mode == "EXPLOSIVE"
    assert sig.is_live_bar is True
    assert any("شکل‌گیری" in r for r in sig.reasons)

    # Same bar with weak buy share must NOT trip the forming fast path
    # (the lane's own buy-share requirement stays), but the removed
    # wash/score gates no longer reject outright -- shadow-counted emit.
    bars_weak, _ = _bars(
        surge_vol=400_000.0, surge_close=0.055, surge_high=0.0558,
        prior_vol=150_000.0)
    rj_w: dict[str, int] = {}
    sig_w = _score(
        "FORMW", bars_weak, now_ms=now_ms, rate_24h=0.10,
        buy_share=0.45, cfg=SpotHunterConfig(min_score=55), rejects=rj_w)
    assert sig_w is None or "شکل‌گیری" not in " ".join(sig_w.reasons)
    assert rj_w.get("shadow_score_below_min", 0) >= 1


def test_pair_alert_budget_caps_escalation_escape_at_4_per_8h():
    # Owner rule 2026-12-19: 8h cooldown OR max 4 alerts per pair per window —
    # even the score-escalation escape can never flood one pair.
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



def test_spot_card_is_text_only_no_chart():
    """Owner 2026-12-24: spot cards are text-only — no chart, no photo."""
    from smart_money.spot_hunter import SpotHunterWorker, SpotHunterConfig
    bars, now_ms = _bars()
    sent = []

    class _Pub:
        chat_id = "-1001"

        def send(self, text, **kw):
            sent.append((text, kw.get("reply_to_message_id", 0)))
            return 21

        def send_chart(self, png, caption, **kw):
            raise AssertionError("spot lane must never send a chart")

        def send_photo(self, png, caption, **kw):
            raise AssertionError("spot lane must never send a photo")

    worker = SpotHunterWorker(
        cfg=SpotHunterConfig(min_score=65),
        publisher=_Pub(),
        next_code_fn=lambda: "VIVA-HYMY-S0000002",
        kv_get=lambda k, d=None: None,
        kv_set=lambda k, v: None,
        credibility_fn=lambda **_k: {
            "AKE": {"rank": 10, "market_cap": 1_000_000_000.0,
                    "name": "Ake", "source": "mock"},
        },
        ourbit_symbols_fn=lambda: [
            {"base": "AKE", "symbol": "AKE_USDT", "status": 1, "price": 0.05,
             "volume_quote": 5_000_000, "rate_24h": 0.06},
        ],
        ourbit_klines_fn=lambda _p, **_k: bars,
        ourbit_deals_fn=lambda _p: _good_deals(),
        ourbit_depth_fn=lambda _p: _depth(),
    )
    worker.step(now_ms=now_ms)
    assert sent, "spot lane must publish a text card"
