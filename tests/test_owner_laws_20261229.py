"""Owner laws of 2026-12-29.

1. Selective restore of the 2026-12-26 (70%) vintage on the current
   engines: HTF targets back in the ladder, ">10% stop" TF rejection
   removed, RR-pass timeframe partition in plan selection (the payout
   gate still withholds when NO timeframe pays).
2. Fast-monitor hard-math exits: the pure profit-lock / protective
   floor hard-giveback paths now run on the 5s hard pass (no fetches),
   closing the ≤120s blind window that round-tripped peaked trades
   back to the initial stop.
3. One position per symbol per Tehran day (06:00 rollover), durable
   cross-lane bot_kv marker (smart_money.owner_laws).
4. VIP separation (owner 2026-12-29 evening, supersedes the nonce-90
   universe restriction): the owner's code list forms a separate
   routing lane -- VIP cards publish to dedicated VIP channels when
   configured (else the normal channels with the VIP header label),
   VIP spot symbols leave the regular spot list, and VIP positions
   carry a ``vip`` tag for separate app statistics.  Spot horizon:
   mid/long-term only (4h/1d/1w ALBROX picks, no short-term TFs).
5. Spot ALBROX plan: spot stop/targets/chart come from the ALBROX
   engines via an interval-mapping klines adapter; failures fall
   back to the legacy spot levels.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import smart_money.flow_engine as fe
from smart_money import owner_laws as ol

TEH = timezone(timedelta(hours=3, minutes=30))


def _ms(y, mo, d, h, mi=0):
    return int(datetime(y, mo, d, h, mi, tzinfo=TEH).timestamp() * 1000)


# ── Tehran day key + daily marker ────────────────────────────────────────

def test_tehran_day_key_rollover_0600():
    assert ol.tehran_day_key(_ms(2026, 12, 29, 5, 59)) == "2026-12-28"
    assert ol.tehran_day_key(_ms(2026, 12, 29, 6, 0)) == "2026-12-29"
    assert ol.tehran_day_key(_ms(2026, 12, 29, 23, 30)) == "2026-12-29"
    assert ol.tehran_day_key(_ms(2026, 12, 30, 0, 30)) == "2026-12-29"


def test_daily_marker_bounds_one_open_per_day():
    store: dict = {}
    kv_get = lambda k, d=None: store.get(k, d)  # noqa: E731
    kv_set = lambda k, v: store.__setitem__(k, v)  # noqa: E731
    t0 = _ms(2026, 12, 29, 10, 0)
    assert ol.symbol_opened_today("AAA", t0, kv_get=kv_get) is False
    ol.mark_symbol_opened("AAAUSDT", t0, kv_set=kv_set, code="X1")
    # same symbol, later the same trading day -> blocked (win or lose)
    assert ol.symbol_opened_today("AAA", _ms(2026, 12, 29, 23, 59),
                                  kv_get=kv_get) is True
    # 05:00 next calendar day is STILL the same trading window
    assert ol.symbol_opened_today("AAA", _ms(2026, 12, 30, 5, 0),
                                  kv_get=kv_get) is True
    # 06:00 next day -> fresh window, allowed again
    assert ol.symbol_opened_today("AAA", _ms(2026, 12, 30, 6, 1),
                                  kv_get=kv_get) is False
    # other symbols unaffected
    assert ol.symbol_opened_today("BBB", t0, kv_get=kv_get) is False


def test_daily_marker_fail_open_without_kv():
    assert ol.symbol_opened_today("AAA", _ms(2026, 12, 29, 10)) is False
    ol.mark_symbol_opened("AAA", _ms(2026, 12, 29, 10), kv_set=None)  # no raise


# ── VIP universe ─────────────────────────────────────────────────────────

def test_normalize_vip_symbols():
    assert ol.normalize_vip_symbols("btc, ETHUSDT, sol\nSOL") == ["BTC", "ETH", "SOL"]
    assert ol.normalize_vip_symbols({"symbols": ["AAA/USDT", "bbb"]}) == ["AAA", "BBB"]
    assert ol.normalize_vip_symbols(["", "USDT", "a b", "TOO-LONG-SYMBOL-NAME-X"]) == []
    assert ol.normalize_vip_symbols(None) == []


def test_load_vip_bases_empty_means_off():
    # Owner VIP law (2026-12-29 evening, supersedes nonce-90): the
    # owner's list lives in code (smart_money.vip_symbols); an empty
    # KV key falls back to it, a non-empty KV list overrides it.
    from smart_money.vip_symbols import vip_set
    assert ol.load_vip_bases(lambda k, d=None: d) == vip_set()
    assert ol.load_vip_bases(lambda k, d=None: ["BTC"]) == {"BTC"}
    assert ol.load_vip_bases(None) == vip_set()
    assert {"BTC", "SOL", "XRP", "ASTER", "ASTR", "RENDER", "RNDR"} <= vip_set()


def test_flow_eligible_universe_vip_restriction():
    # Owner VIP law (2026-12-29 evening, supersedes the nonce-90
    # universe restriction): VIP is a SEPARATE ROUTING lane, not a
    # universe restriction -- the full universe still scans.  VIP
    # bases bypass only the megacap exclude list and the price cap
    # (the owner's list includes BTC/ETH); all other gates apply.
    eng = fe.FlowEngineWorker.__new__(fe.FlowEngineWorker)
    eng.cfg = fe.FlowEngineConfig()
    eng.cfg.exclude_assets = {"AAA"}
    eng.cfg.max_price_usd = 0.5
    eng.kv_get = lambda k, d=None: ["AAA"] if k == ol.VIP_KV_KEY else d
    rows = [
        {"base": "AAA", "price": 1.0, "quote_volume": 5_000_000.0,
         "taker_buy_quote": 2_600_000.0, "rate_24h": 0.01},
        {"base": "ZZZZ", "price": 1.0, "quote_volume": 5_000_000.0,
         "taker_buy_quote": 2_600_000.0, "rate_24h": 0.01},
    ]
    meta = {"AAA": {"class": "CRYPTO", "rank": 100, "name": "AAA Token",
                    "tags": [], "section": "USDT-M"}}
    out, rejects = eng._eligible_universe(rows, meta, set())
    bases = [str(r.get("base")) for _s, r, _rk in out]
    assert "AAA" in bases        # VIP: exclude-list + price cap bypassed
    assert "ZZZZ" not in bases   # non-VIP: price cap still applies
    assert rejects.get("u_vip", 0) == 0
    assert rejects.get("u_price", 0) >= 1


# ── RR-pass timeframe partition ──────────────────────────────────────────

def _fake_eval(tf, score, targets, risk, rr_pass):
    return {
        "tf": tf, "frame": object(), "atr": 1.0, "stop": 100.0 - risk,
        "sl_info": {}, "ladder": {"targets": list(targets)},
        "tp_sources": [], "matched_rz": [], "all_trig_rz": [],
        "base_score": float(score), "e2": 100.0, "risk": float(risk),
        "veto": "", "legality": {"trend": {}, "candle": {}, "zone": {}},
        "rr_tp1": 0.0, "ev_r": 0.0, "rr_pass": bool(rr_pass),
    }


def test_rr_passing_tf_wins_over_higher_scored_failing_tf(monkeypatch):
    import smart_money.vsm_albrox as vx

    bundle = {"30m": object(), "1h": object(), "4h": object()}
    monkeypatch.setattr(vx, "load_albrox_frames",
                        lambda symbol, klines_loader=None: bundle)
    evals = {
        # higher structural score but payout cannot pay for the stop
        "1h": _fake_eval("1h", 99, [102.0, 104.0, 106.0], 4.0, False),
        # lower score, RR/EV passes -> must win the plan
        "4h": _fake_eval("4h", 50, [104.0, 108.0, 112.0], 4.0, True),
    }
    monkeypatch.setattr(vx, "_evaluate_tf",
                        lambda b, tf, frame, entry, direction: evals.get(tf))
    built = vx.build_albrox_plan(
        {"base": "AAA", "symbol": "AAAUSDT", "direction": "LONG",
         "price": 100.0},
        klines_loader=lambda *a, **k: [])
    assert built is not None
    plan, _bundle = built
    assert plan["tf"] == "4h"
    assert plan["quality_reject"] == ""


def test_no_rr_passing_tf_still_undamaged_withhold_shape(monkeypatch):
    import smart_money.vsm_albrox as vx

    bundle = {"30m": object(), "1h": object(), "4h": object()}
    monkeypatch.setattr(vx, "load_albrox_frames",
                        lambda symbol, klines_loader=None: bundle)
    evals = {"1h": _fake_eval("1h", 99, [101.0, 102.0, 103.0], 4.0, False)}
    monkeypatch.setattr(vx, "_evaluate_tf",
                        lambda b, tf, frame, entry, direction: evals.get(tf))
    built = vx.build_albrox_plan(
        {"base": "AAA", "symbol": "AAAUSDT", "direction": "LONG",
         "price": 100.0},
        klines_loader=lambda *a, **k: [])
    assert built is not None
    plan, _bundle = built
    # best RR-failing plan is kept but carries the payout rejection --
    # callers withhold it (unchanged protective behaviour).
    assert plan["quality_reject"] in {"RR_TP1_LOW", "EV_LOW"}


# ── fast-monitor hard-math profit lock ───────────────────────────────────

def _flow_worker():
    eng = fe.FlowEngineWorker.__new__(fe.FlowEngineWorker)
    eng._kv_store = {}
    _pfx = fe.FlowEngineWorker.KV_PREFIX

    def _get(k, d=None):
        return eng._kv_store.get(str(k).removeprefix(_pfx), d)

    def _set(k, v):
        eng._kv_store[str(k).removeprefix(_pfx)] = v

    eng.kv_get = _get
    eng.kv_set = _set
    eng.results_publisher = None
    eng.results_chat_id = ""
    eng.last_diag = {}
    eng.klines_fn = lambda *a, **k: []
    return eng


def _pl_state(**over):
    s = {"code": "C1", "base": "TEST", "symbol": "TESTUSDT",
         "direction": "LONG", "entry": 100.0, "sl": 96.0,
         "initial_sl": 96.0, "tp1": 110.0, "tp2": 120.0, "tp3": 130.0,
         "strat": "SCALP", "peak_px": 103.0, "hits": [],
         "opened_at_ms": 1_800_000_000_000, "status": "OPEN",
         "leverage": 12, "position_usd": 40.0, "lane": "scorer",
         "chat_id": "-1001", "text_msg_id": 5, "last_msg_id": 5,
         "confirm_text": ""}
    s.update(over)
    return s


def test_profit_lock_hard_math_only_skips_confirmation_fetch():
    eng = _flow_worker()

    def _boom(state, strong=False):
        raise AssertionError("confirmation fetch must not run on fast pass")

    eng._lock_confirmation = _boom
    st = _pl_state()
    # hard giveback (cur 0.15R of 0.75R peak) fires pure-math only
    d = eng._profit_lock_check(st, 100.6, hard_math_only=True)
    assert d is not None and d["reason_code"] == "CLOSED_PROFIT_LOCK"
    # soft-only giveback (confirmed path) must NOT fire on the fast pass
    st2 = _pl_state(strat="SWING")
    assert eng._profit_lock_check(st2, 101.2, hard_math_only=True) is None


def test_hard_only_pass_closes_profit_lock_without_scan(monkeypatch):
    import smart_money.outcome_log as ol2

    captured: dict = {}
    monkeypatch.setattr(ol2, "record_outcome",
                        lambda **kw: captured.update(kw))
    eng = _flow_worker()

    class Pub:
        chat_id = "-1001"

        def send(self, text, **kw):
            return 90

        def send_photo(self, *a, **k):
            return 500

    eng.publisher = Pub()
    eng.separator = None

    def _boom(state, strong=False):
        raise AssertionError("soft evidence fetch leaked into hard pass")

    eng._lock_confirmation = _boom
    eng._kv_store["pos_index"] = ["C1"]
    eng._kv_store["pos:C1"] = _pl_state()
    sent = eng._check_open_signals({"TEST": 100.6},
                                   1_800_000_000_000 + 3_600_000,
                                   hard_only=True)
    assert sent >= 1
    final = eng._kv_store["pos:C1"]
    assert final["status"] == "CLOSED_PROFIT_LOCK"
    assert captured.get("reason") == "CLOSED_PROFIT_LOCK"


# ── spot ALBROX adapter + plan ───────────────────────────────────────────

def _spot_worker(klines_fake):
    from smart_money.spot_hunter import SpotHunterWorker
    eng = object.__new__(SpotHunterWorker)
    eng._ourbit_klines = klines_fake
    return eng


def test_spot_albrox_loader_maps_intervals():
    calls: list = []

    def fake(symbol, interval="Min60", limit=50, **kw):
        calls.append((symbol, interval, limit))
        return [{"open_time_ms": 1, "open": 1.0, "high": 1.0,
                 "low": 1.0, "close": 1.0, "volume_quote": 10.0}]

    eng = _spot_worker(fake)
    out = eng._spot_albrox_loader("AAAUSDT", interval="1h", limit=120)
    assert out and calls[-1] == ("AAAUSDT", "Min60", 120)
    eng._spot_albrox_loader("AAAUSDT", interval="4h", limit=99)
    assert calls[-1] == ("AAAUSDT", "Hour4", 99)
    eng._spot_albrox_loader("AAA_USDT", interval="30m", limit=10)
    assert calls[-1][1] == "Min30"


def test_spot_albrox_plan_overrides_levels(monkeypatch):
    import smart_money.vsm_albrox as vx

    plan = {"base": "AAA", "symbol": "AAAUSDT", "direction": "LONG",
            "entry": 100.0, "e2": 100.0, "stop": 95.0, "sl_info": {},
            "ladder": {"targets": [105.0, 110.0, 115.0]},
            "tp_sources": [], "render_zones": [], "tf": "1h",
            "style": "SCALP", "risk": 5.0, "quality_reject": "", "veto": ""}
    monkeypatch.setattr(vx, "build_albrox_plan",
                        lambda sig, klines_loader=None, **_kw: (plan, {"1h": None}))
    eng = _spot_worker(lambda *a, **k: [])
    sig = SimpleNamespace(base="AAA", symbol="AAAUSDT", price=100.0,
                          invalidation=85.0, targets=(115.0, 135.0, 165.0))
    got_plan, _bundle = eng._try_spot_albrox_plan(sig)
    assert got_plan is plan
    snap = eng._apply_spot_albrox_plan(sig, plan)
    assert sig.invalidation == 95.0
    assert sig.targets == (105.0, 110.0, 115.0)
    assert snap["ladder"]["targets"] == [105.0, 110.0, 115.0]


def test_spot_albrox_plan_rejected_falls_back(monkeypatch):
    import smart_money.vsm_albrox as vx

    bad = {"stop": 95.0, "ladder": {"targets": [105.0, 110.0, 115.0]},
           "quality_reject": "EV_LOW", "veto": ""}
    monkeypatch.setattr(vx, "build_albrox_plan",
                        lambda sig, klines_loader=None, **_kw: (bad, {}))
    eng = _spot_worker(lambda *a, **k: [])
    sig = SimpleNamespace(base="AAA", symbol="AAAUSDT", price=100.0,
                          invalidation=85.0, targets=(115.0, 135.0, 165.0))
    got_plan, _b = eng._try_spot_albrox_plan(sig)
    assert got_plan is None
    assert sig.targets == (115.0, 135.0, 165.0)  # untouched legacy levels


# ── VIP separation package (owner 2026-12-29 evening) ────────────────────

def test_owner_vip_list_supplied_including_aliases():
    from smart_money.vip_symbols import VIP_SYMBOLS, is_vip, vip_set
    got = vip_set()
    for base in ("STRK", "BLESS", "BTC", "XRP", "SOL", "ENA", "DOGE",
                 "ETH", "ASTER", "ASTR", "FOLKS", "HOME", "IRYS", "MNT",
                 "NEAR", "ARB", "CHZ", "1INCH", "GRAM", "FIL", "ICP",
                 "HBAR", "RENDER", "RNDR", "ENS", "S", "ONDO", "LDO",
                 "ZK", "ZEN", "SUI", "MON", "PLUME", "PYTH", "LINK",
                 "SHIB", "PEPE", "WLD", "KITE", "TIA"):
        assert base in got, base
    assert is_vip("BTCUSDT") and is_vip("sui") and not is_vip("ZZZZUSDT")
    assert len(VIP_SYMBOLS) >= 38


class _StubPub:
    chat_id = "-1001"

    def __init__(self):
        self.sent: list = []

    def send(self, text, reply_to_message_id=0):
        self.sent.append(text)
        return len(self.sent)


def test_flow_pub_for_state_vip_routing():
    main, vip = _StubPub(), _StubPub()
    eng = fe.FlowEngineWorker.__new__(fe.FlowEngineWorker)
    eng.publisher = main
    eng.vip_publisher = vip
    assert eng._pub_for_state({"vip": True}) is vip
    assert eng._pub_for_state({"vip": False}) is main
    assert eng._pub_for_state({}) is main
    eng.vip_publisher = None
    # Transitional law: no VIP channel configured yet -> normal channel.
    assert eng._pub_for_state({"vip": True}) is main


def test_flow_setup_label_vip_suffix():
    eng = fe.FlowEngineWorker.__new__(fe.FlowEngineWorker)
    assert "پوزیشن VIP VSM" in eng._setup_label_fa(
        {"vip": True, "lane": "scorer"})
    assert "VIP" not in eng._setup_label_fa({"lane": "scorer"})


def _flow_card_sig(vip=False):
    mm = fe.compute_flow_mm(price=100.0, direction="LONG", low_10h=97.0,
                            high_10h=104.0, cfg=fe.FlowEngineConfig())
    return {
        "symbol": "BTCUSDT", "direction": "LONG", "lane": "ACCUM_FLOW",
        "price": 100.0, "mm": mm, "detected_at_ms": 1_797_200_000_000,
        "executed_buy_15m_usd": 3_000_000.0,
        "executed_sell_15m_usd": 1_800_000.0, "buy_share_15m": 0.625,
        "cvd_1h_usd": 1_200_000.0, "depth_ratio_5pct": 1.4,
        "depth_ratio_10pct": 1.2, "depth_ratio_20pct": 1.1,
        "bid_5pct_usd": 4_000_000.0, "ask_5pct_usd": 2_800_000.0,
        "vol_ratio": 3.2, "zone_top": 101.0, "zone_bottom": 97.5,
        "range_12_pct": 4.2, "low_10h": 97.0,
        "reasons": ["انباشت خریدهای اجرایی"], "vip": bool(vip),
    }


def test_flow_card_vip_header_label(monkeypatch):
    import smart_money.card_text as ct
    import smart_money.completed_volume as cv
    monkeypatch.setattr(ct, "fetch_live_price", lambda *a, **k: 100.0,
                        raising=False)
    monkeypatch.setattr(cv, "buy_sell_net", lambda *a, **k: None,
                        raising=False)
    vip_card = fe.format_flow_signal_card_fa(_flow_card_sig(vip=True),
                                             code="VIVA-VSM-F000001")
    assert "پوزیشن VIP VSM" in vip_card.splitlines()[0]
    plain = fe.format_flow_signal_card_fa(_flow_card_sig(vip=False),
                                          code="VIVA-VSM-F000002")
    assert "VIP" not in plain.splitlines()[0]


def test_spot_card_vip_header_and_horizon(monkeypatch):
    import smart_money.card_text as ct
    import smart_money.completed_volume as cv
    from smart_money.spot_hunter import (SpotHunterSignal,
                                          format_spot_hunter_card_fa)
    monkeypatch.setattr(cv, "completed_volume_section",
                        lambda *a, **k: "", raising=False)
    monkeypatch.setattr(cv, "executed_flow_summary",
                        lambda *a, **k: None, raising=False)
    monkeypatch.setattr(ct, "fetch_live_price", lambda *a, **k: 0.05,
                        raising=False)
    kw = dict(
        base="BTC", symbol="BTCUSDT", primary_venue="OURBIT",
        also_on_binance=True, also_on_ourbit=True,
        price=0.05, entry_low=0.048, entry_high=0.052,
        invalidation=0.044, targets=(0.0575, 0.0675, 0.0825),
        vol_2h_usd=2_000_000.0, base_vol_2h_usd=40_000_000.0, vol_ratio=2.4,
        taker_buy_2h_usd=1_400_000.0, base_taker_buy_2h_usd=28_000_000.0,
        taker_buy_ratio=2.1, buy_share=0.68, buy_share_lift=0.12,
        bar_return_pct=4.0, dist_from_low_pct=6.0, prior_range_pct=9.0,
        upper_wick_ratio=0.1, persistent_bars=3, score=82, grade="A+",
        bid_depth_2pct_usd=850_000.0, spread_pct=0.04,
        detected_at_ms=1_800_000_000_000, public_code="VIVA-VSMS-P000001",
        mcap_rank=120, market_cap_usd=900_000_000.0,
        accum_mode="PERSISTENT", market_tier="CORE",
        zone_kind="ACCUMULATION", zone_confidence=0.7,
        zone_support=0.046, zone_resistance=0.055,
        reasons=["انباشت تدریجی خریداران"],
    )
    vip_sig = SpotHunterSignal(**kw, vip=True, daily_vol_trend_pct=25.0)
    card = format_spot_hunter_card_fa(vip_sig)
    assert "پوزیشن VIP VSMS" in card.splitlines()[0]
    # Owner spot horizon law: mid/long-term framing, no short-term TF.
    assert "4H/1D/1W" in card
    assert "حجم تکمیل‌شده روزانه" in card
    assert "+25.0٪" in card
    plain = format_spot_hunter_card_fa(SpotHunterSignal(**kw))
    assert "VIP" not in plain.splitlines()[0]


def test_spot_worker_vip_routing():
    from smart_money.spot_hunter import SpotHunterWorker
    main, vip = _StubPub(), _StubPub()
    eng = object.__new__(SpotHunterWorker)
    eng.publisher = main
    eng.vip_publisher = vip
    eng._vip_cache = (0, set())
    eng._kv_get = lambda k, d=None: d
    assert eng._pub_for_base("BTC") is vip
    assert eng._pub_for_base("ZZZZ") is main
    assert eng._pub_for_rec({"vip": True}) is vip
    assert eng._pub_for_rec({}) is main
    eng.vip_publisher = None
    assert eng._pub_for_base("BTC") is main  # transitional law


def test_build_albrox_plan_pick_tfs_restricts_candidates(monkeypatch):
    # Owner spot horizon law: pick_tfs restricts plan selection to
    # the listed (mid/long) timeframes even when a short TF scores
    # higher.
    import smart_money.vsm_albrox as vx
    bundle = {"30m": object(), "4h": object(), "1d": object()}
    monkeypatch.setattr(vx, "load_albrox_frames",
                        lambda symbol, klines_loader=None, **_kw: bundle)
    evals = {
        "30m": _fake_eval("30m", 99, [101.0, 102.0, 103.0], 4.0, True),
        "4h": _fake_eval("4h", 40, [104.0, 108.0, 112.0], 4.0, True),
        "1d": _fake_eval("1d", 60, [106.0, 110.0, 114.0], 4.0, True),
    }
    monkeypatch.setattr(vx, "_evaluate_tf",
                        lambda b, tf, frame, entry, direction: evals.get(tf))
    built = vx.build_albrox_plan(
        {"base": "AAA", "symbol": "AAAUSDT", "direction": "LONG",
         "price": 100.0},
        klines_loader=lambda *a, **k: [], pick_tfs=("4h", "1d", "1w"))
    assert built is not None
    plan, _bundle = built
    assert plan["tf"] in ("4h", "1d")


def test_entry_feature_extra_vip_tag_passthrough():
    # Owner VIP tag separation (2026-12-29 evening): the OPEN-row tag
    # is what routes dashboard stats -- written only when VIP.
    from smart_money.outcome_log import entry_feature_extra
    assert entry_feature_extra({"vip": True}).get("vip") is True
    assert "vip" not in entry_feature_extra({"vip": False})
    assert "vip" not in entry_feature_extra({})
    assert "vip" not in entry_feature_extra(None)
