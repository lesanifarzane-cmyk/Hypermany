"""Owner 2026-12-26 laws:

* delivery cap 5 cards/hour (was 3);
* REAL volume-trading confirmation: a missing/opposing net split, CVD or
  readable depth WITHHOLDS the signal (VSM scorer + ignite VSM/SPOT) --
  Albrox alone never confirms silently;
* futures depth from the credible-exchange fallback (Binance -> Bitget),
  real book state (``depth_unknown`` only when the book is empty);
* STRICT exits: emergency/zone exits need an important S/D extreme +
  confirmed structure change + ~70% opposing real flow with adequate
  depth -- one red candle or a marginal fade NEVER exits;
* the Ourbit assessment plate/tag/window never blocks spot again.
"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    import data.ourbit as ob
    import data.ourbit_spot as ob_spot
    import data.venue_fallback as vf
    import smart_money.card_text as ct
    import smart_money.completed_volume as cv

    monkeypatch.setattr(vf, "_binance_futures_klines", lambda *a, **k: None)
    monkeypatch.setattr(vf, "_binance_spot_klines", lambda *a, **k: None)
    monkeypatch.setattr(vf, "_binance_spot_klines_vision", lambda *a, **k: None)
    monkeypatch.setattr(vf, "_bitget_spot_klines", lambda *a, **k: None)
    monkeypatch.setattr(ob, "get_ourbit_tickers", lambda use_cache=True: [])
    monkeypatch.setattr(ob_spot, "get_ourbit_spot_depth",
                        lambda sym, **k: {"bids": [], "asks": []})
    monkeypatch.setattr(ct, "fetch_live_price",
                        lambda sym, fallback=0.0: float(fallback or 0.0))
    monkeypatch.setattr(cv, "completed_volume_section", lambda *a, **k: "")
    monkeypatch.setattr(cv, "executed_flow_summary", lambda *a, **k: None)


def _fat_book(px=100.0):
    return {"bids": [(px * 0.99, 5000.0), (px * 0.98, 5000.0)],
            "asks": [(px * 1.01, 5000.0), (px * 1.02, 5000.0)]}


# ── cap 5/hour ───────────────────────────────────────────────────────────

def test_hourly_cap_is_five():
    from smart_money.flow_engine import FlowEngineConfig
    assert FlowEngineConfig().max_cards_per_hour == 5


# ── real-volume confirmation evidence (pure) ─────────────────────────────

def _sig(**over):
    # Quality round 2026-12-27: the agreement law now requires real
    # magnitude (55% split, gross5 >= max($5k, 0.3% of vol24), CVD >=
    # max($2k, 0.5% of vol24), depth >= $500 both sides) — fixture sits
    # comfortably above every floor so each test isolates its own leg.
    sig = {
        "vol_24h_usd": 1_000_000.0,
        "buy_usd_5m": 9_000.0, "sell_usd_5m": 1_000.0, "cvd_1h_usd": 20_000.0,
        "executed_buy_15m_usd": 8_000.0, "executed_sell_15m_usd": 2_000.0,
        "depth_unknown": False, "bid_5pct_usd": 50_000.0,
        "ask_5pct_usd": 40_000.0,
    }
    sig.update(over)
    return sig


def test_evidence_ok_when_all_legs_side_and_exist():
    from smart_money.flow_engine import volume_confirmation_evidence
    assert volume_confirmation_evidence(_sig(), direction="LONG") == (True, "")
    short = _sig(buy_usd_5m=1_000.0, sell_usd_5m=9_000.0, cvd_1h_usd=-20_000.0,
                 executed_buy_15m_usd=2_000.0, executed_sell_15m_usd=8_000.0)
    assert volume_confirmation_evidence(short, direction="SHORT") == (True, "")


def test_evidence_missing_split_withholds():
    from smart_money.flow_engine import volume_confirmation_evidence
    ok, why = volume_confirmation_evidence(
        _sig(buy_usd_5m=0.0, sell_usd_5m=0.0), direction="LONG")
    assert ok is False and "net split" in why


def test_evidence_opposing_split_withholds():
    from smart_money.flow_engine import volume_confirmation_evidence
    ok, _ = volume_confirmation_evidence(
        _sig(buy_usd_5m=200.0, sell_usd_5m=800.0), direction="LONG")
    assert ok is False


def test_evidence_opposing_cvd_withholds():
    from smart_money.flow_engine import volume_confirmation_evidence
    ok, why = volume_confirmation_evidence(
        _sig(cvd_1h_usd=-10.0), direction="LONG")
    assert ok is False and "CVD" in why


def test_evidence_missing_depth_withholds():
    from smart_money.flow_engine import volume_confirmation_evidence
    ok, why = volume_confirmation_evidence(
        _sig(depth_unknown=True, bid_5pct_usd=0.0, ask_5pct_usd=0.0),
        direction="LONG")
    assert ok is False and "depth" in why


# ── depth state honesty ──────────────────────────────────────────────────

def test_ignite_signal_depth_unknown_only_when_book_empty():
    from smart_money.flow_engine import build_ignite_flow_signal
    bars = [{
        "open_time_ms": 1_800_000_000_000 + i * 300_000, "open": 100.0,
        "high": 101.0, "low": 99.0, "close": 100.0,
        "volume_quote": 10_000.0, "taker_buy_quote": 7_000.0,
    } for i in range(20)]
    empty = build_ignite_flow_signal("AAA", bars, direction="LONG",
                                     price=100.0, depth={})
    assert empty["depth_unknown"] is True
    real = build_ignite_flow_signal("AAA", bars, direction="LONG",
                                    price=100.0, depth=_fat_book(100.0))
    assert real["depth_unknown"] is False
    assert real["bid_5pct_usd"] > 0 and real["ask_5pct_usd"] > 0


# ── assessment never blocks spot ─────────────────────────────────────────

def test_assessment_tag_and_plate_never_block_credible():
    from data.ourbit_spot import is_credible_spot_asset
    assert is_credible_spot_asset(
        "ARB", tags=["assessment"], mcap_rank=74) is True
    assert is_credible_spot_asset(
        "ARB", concept_plate=["assessment"], mcap_rank=74) is True
    assert is_credible_spot_asset(
        "ARB", concept_plate=["Assessment Zone"], mcap_rank=74) is True
    # the old hard gates still work
    assert is_credible_spot_asset(
        "ARB", tags=["monitoring"], mcap_rank=74) is False
    assert is_credible_spot_asset(
        "ARB", concept_plate=["meme"], mcap_rank=74) is False


# ── strict emergency: depth leg is mandatory ─────────────────────────────

def _flow_worker_bare(klines_bars):
    from smart_money.flow_engine import FlowEngineConfig, FlowEngineWorker
    w = FlowEngineWorker.__new__(FlowEngineWorker)
    w.cfg = FlowEngineConfig()
    w.klines_fn = lambda s, **k: list(klines_bars)
    w.monitor_klines_fn = lambda *a, **k: []
    return w


def _tape(taker_buy, px=100.0):
    return [{
        "open_time_ms": 1_800_000_000_000 + i * 300_000, "open": px,
        "high": px * 1.01, "low": px * 0.99, "close": px,
        "volume_quote": 100_000.0, "taker_buy_quote": taker_buy,
    } for i in range(4)]


def _long_state(**over):
    st = {"direction": "LONG", "entry": 100.0, "symbol": "AAAUSDT",
          "zone_top": 101.5, "zone_bottom": 90.0}
    st.update(over)
    return st


def test_flow_fade_moderate_never_fires(monkeypatch):
    import data.venue_fallback as vf
    monkeypatch.setattr(vf, "fallback_depth_book",
                        lambda *a, **k: _fat_book(101.0))
    w = _flow_worker_bare(_tape(45_000.0))  # buy 45% -> marginal fade
    assert w._flow_fade_emergency(_long_state(), 101.0) is None


def test_flow_fade_opposing70_without_depth_never_fires(monkeypatch):
    import data.venue_fallback as vf
    monkeypatch.setattr(vf, "fallback_depth_book",
                        lambda *a, **k: {"bids": [], "asks": []})
    w = _flow_worker_bare(_tape(15_000.0))  # 85% sell at the zone edge
    assert w._flow_fade_emergency(_long_state(), 101.0) is None


def test_flow_fade_opposing70_with_depth_at_zone_fires(monkeypatch):
    import data.venue_fallback as vf
    monkeypatch.setattr(vf, "fallback_depth_book",
                        lambda *a, **k: _fat_book(101.0))
    w = _flow_worker_bare(_tape(15_000.0))
    em = w._flow_fade_emergency(_long_state(), 101.0)
    assert em is not None and em["reason"] == "FLOW_FADE"


def test_reversal_candle_alone_never_fires(monkeypatch):
    # A reversal pattern with NO opposing flow/depth confirmation must
    # not exit (owner: «با یک کندل قرمز خارج نشو»).
    import data.venue_fallback as vf
    import smart_money.completed_volume as cv
    monkeypatch.setattr(vf, "fallback_depth_book",
                        lambda *a, **k: _fat_book(101.0))
    monkeypatch.setattr(cv, "buy_sell_net", lambda *a, **k: {
        "buy_usd": 900.0, "sell_usd": 100.0, "net_usd": 800.0,
        "buy_share": 0.9, "source": "binance_futures"})
    w = _flow_worker_bare(_tape(90_000.0))
    rev = {"pattern": "ENGULFING", "pattern_fa": "پوشا", "monitor_tf": "15m"}
    assert w._strict_emergency(_long_state(), 101.0, rev=rev) is None


# ── ignite withholds entirely when evidence is missing ───────────────────

def _ignite_engine(bars):
    from smart_money.volume_ignite import IgnitionEngine, VolumeIgnitionRegistry
    sent, charts = [], []

    def kl(sym, interval, limit):
        return list(bars[-int(limit):])

    eng = IgnitionEngine(
        ticker_fns={"VSM": lambda: [], "SPOT": lambda: []},
        lane_klines={"VSM": kl, "SPOT": kl},
        lane_deals={"VSM": lambda s: [], "SPOT": lambda s: []},
        publish=lambda text, lane: sent.append((text, lane)) or 777,
        chart_publish=lambda png, title, text, lane:
            charts.append((png, title, text, lane)) or (880, 881),
        registry=VolumeIgnitionRegistry(min_window_usd=0.0,
                                        min_minute_usd=0.0),
        now_fn=lambda: 1_800_000_000_000 / 1000.0,
    )
    return eng, sent, charts


def _impure_bars(px=100.0):
    # No taker split anywhere -> no real executed side can exist.
    return [{
        "open_time_ms": 1_800_000_000_000 - (59 - i) * 300_000,
        "close_time_ms": 1_800_000_000_000 - (59 - i) * 300_000 + 299_999,
        "open": px + i * 0.1, "high": px + i * 0.1 + 0.05,
        "low": px + i * 0.1 - 0.05, "close": px + i * 0.1 + 0.05,
        "volume_base": 100.0, "volume_quote": 10_000.0,
        "taker_buy_quote": 0.0,
    } for i in range(60)]


def test_ignite_vsm_withheld_without_real_split(monkeypatch):
    import smart_money.flow_engine as fe
    monkeypatch.setattr(fe, "fetch_flow_depth",
                        lambda s, **k: _fat_book(103.0))
    eng, sent, charts = _ignite_engine(_impure_bars())
    eng._burst_lane["AAAUSDT"] = "VSM"
    eng._confirm("AAAUSDT", {
        "kind": "1m", "label_code": "VIVA-HYMY-IAAA001", "price": 103.0,
        "ratio": 4.0, "ratio_5m": 4.0, "ratio_1m": 2.0,
        "vol_base": 4_000.0, "vol_usd": 412_000.0,
        "base_1m": 1_000.0, "usd_1m": 103_000.0,
        "buy_tokens": 800.0, "sell_tokens": 200.0,
        "bar_ms": 1_800_000_000_000 - 60_000,
    }, lane="VSM")
    # Withheld COMPLETELY: no full card and no legacy fallback card.
    assert sent == [] and charts == []


def test_ignite_vsm_withheld_without_depth(monkeypatch):
    import smart_money.flow_engine as fe
    monkeypatch.setattr(fe, "fetch_flow_depth",
                        lambda s, **k: {"bids": [], "asks": []})
    bars = _impure_bars()
    for b in bars:
        b["taker_buy_quote"] = 7_000.0  # real split exists...
    eng, sent, charts = _ignite_engine(bars)
    eng._burst_lane["AAAUSDT"] = "VSM"
    eng._confirm("AAAUSDT", {
        "kind": "1m", "label_code": "VIVA-HYMY-IAAA001", "price": 103.0,
        "ratio": 4.0, "ratio_5m": 4.0, "ratio_1m": 2.0,
        "vol_base": 4_000.0, "vol_usd": 412_000.0,
        "base_1m": 1_000.0, "usd_1m": 103_000.0,
        "buy_tokens": 800.0, "sell_tokens": 200.0,
        "bar_ms": 1_800_000_000_000 - 60_000,
    }, lane="VSM")
    # ...but no readable book -> withheld.
    assert sent == [] and charts == []
