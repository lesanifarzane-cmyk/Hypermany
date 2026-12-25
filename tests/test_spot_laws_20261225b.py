"""Owner 2026-12-25 spot laws:
* the 2.6x 2h-volume gate, the wash-trade guard and the 65-point score
  gate are REMOVED from the decision path (shadow-counted instead);
* every remaining spot gate is counted (per-gate reject counters,
  persisted like VSM's rejects);
* spot book depth comes from Ourbit first (Binance fallback only);
* per-signal outcomes are logged (lane x direction) with a weekly
  calibration summary; the VSM hourly cap counts its suppressions.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import smart_money.completed_volume as _cv
from smart_money.spot_hunter import (
    SpotHunterConfig,
    SpotHunterWorker,
    score_ourbit_candidate,
    spot_depth_ourbit_first,
)


@pytest.fixture(autouse=True)
def _cv_passing(monkeypatch):
    monkeypatch.setattr(_cv, "completed_volume_ratios",
                        lambda *a, **k: {"ratio_5m": 2.0, "ratio_1m": 1.8})


def _bars(*, base_px=0.05, surge_vol=1_200_000.0, surge_close=0.054,
          surge_high=0.0545, prior_vol=150_000.0, n=30,
          start_ms=1_797_200_000_000):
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
    target = float(buy_share) if buy_share is not None else 0.75
    deals = []
    for i in range(n):
        qty = 1000 + i * 137
        deals.append({
            "price": 0.05 + i * 0.00001, "qty": qty,
            "quote_usd": 0.05 * qty, "is_buy": False,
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
    return {
        "bids": [(0.0499, 60_000), (0.0495, 80_000)],
        "asks": [(0.0501, 60_000), (0.0505, 80_000)],
    }


def _score(base, bars, *, now_ms=None, deals=None, rejects=None, **kw):
    return score_ourbit_candidate(
        base, bars,
        deals_loader=lambda _p: deals if deals is not None else _good_deals(),
        depth_loader=lambda _p: _depth(),
        cfg=kw.pop("cfg", None) or SpotHunterConfig(),
        now_ms=now_ms, rejects=rejects, **kw)


# ── removed gates: emit + shadow counters ────────────────────────────────

def test_vol_ratio_below_2_6_emits_with_shadow():
    bars, now_ms = _bars(surge_vol=300_000.0)  # ratio 2.0 < 2.6
    rj: dict[str, int] = {}
    sig = _score("LOWVOL", bars, now_ms=now_ms, rejects=rj)
    assert sig is not None
    assert rj.get("shadow_vol_ratio_below_2_6", 0) >= 1


def test_wash_thin_tape_emits_with_filled_metrics():
    bars, now_ms = _bars()
    thin = [
        {"price": 0.05, "qty": 1000, "quote_usd": 3000.0, "is_buy": True},
        {"price": 0.05, "qty": 2000, "quote_usd": 1000.0, "is_buy": False},
    ]
    rj: dict[str, int] = {}
    sig = _score("THIN", bars, now_ms=now_ms, deals=thin, rejects=rj)
    assert rj.get("shadow_wash_too_few_deals", 0) >= 1
    assert sig is not None
    assert sig.buy_share == pytest.approx(0.75)
    assert sig.bid_depth_2pct_usd > 0
    assert 0.0 < sig.spread_pct < 1.0


def test_score_below_65_emits_with_shadow():
    bars, now_ms = _bars()
    rj: dict[str, int] = {}
    sig = _score("LOWSCR", bars, now_ms=now_ms,
                 deals=_good_deals(buy_share=0.50), rejects=rj)
    assert rj.get("shadow_score_below_min", 0) >= 1
    assert sig is not None and sig.score < 65


def test_remaining_gate_still_rejects_with_counter():
    bars, now_ms = _bars(surge_vol=10_000.0)  # below the 2h volume floor
    rj: dict[str, int] = {}
    assert _score("FLOOR", bars, now_ms=now_ms, rejects=rj) is None
    assert rj.get("vol_floor_2h", 0) >= 1


# ── persisted counters + pair_ms ─────────────────────────────────────────

def test_load_state_preserves_pair_ms_and_reject_counts():
    w = SpotHunterWorker.__new__(SpotHunterWorker)
    saved = {"cooldowns": {}, "recent_ms": [], "pair_ms": {"ABC": [111, 222]},
             "reject_counts": {"pool_vol24h_low": 7}}
    w._kv_get = lambda key, default=None: dict(saved)
    state = w._load_state()
    assert state["pair_ms"] == {"ABC": [111, 222]}
    assert state["reject_counts"] == {"pool_vol24h_low": 7}
    w._reject_counts = {}
    w._bump_reject("pool_vol24h_low")
    w._bump_reject("shadow_wash_weak_buy_share")
    assert w._reject_counts == {"pool_vol24h_low": 1,
                                "shadow_wash_weak_buy_share": 1}


# ── Ourbit-first spot depth ──────────────────────────────────────────────

def test_spot_depth_ourbit_first_then_fallback(monkeypatch):
    import data.ourbit_spot as ob

    calls = []

    def fake_fallback(pair):
        calls.append(pair)
        return {"bids": [(1.0, 1.0)], "asks": [(2.0, 1.0)]}

    monkeypatch.setattr(ob, "get_ourbit_spot_depth",
                        lambda pair, limit=0: {"bids": [(9.0, 9.0)],
                                               "asks": [(9.5, 9.0)]})
    book = spot_depth_ourbit_first("4_USDT", fallback_fn=fake_fallback)
    assert book["bids"] == [(9.0, 9.0)] and calls == []

    monkeypatch.setattr(ob, "get_ourbit_spot_depth",
                        lambda pair, limit=0: {"bids": [], "asks": []})
    book = spot_depth_ourbit_first("4_USDT", fallback_fn=fake_fallback)
    assert book["bids"] == [(1.0, 1.0)] and calls == ["4_USDT"]


# ── outcome log + weekly calibration ─────────────────────────────────────

def test_outcome_log_and_weekly_summary(tmp_path, monkeypatch):
    from smart_money import outcome_log as ol

    monkeypatch.setenv("HYPERMANY_OUTCOME_LOG", str(tmp_path / "out.jsonl"))
    now = 1_800_000_000_000
    assert ol.record_outcome(lane="scorer", symbol="4USDT", direction="LONG",
                             event="OPEN", entry=100.0, code="C1",
                             ts_ms=now - 1000)
    assert ol.record_outcome(lane="scorer", symbol="4USDT", direction="LONG",
                             event="CLOSE", entry=100.0, exit_price=110.0,
                             reason="CLOSED_TP3", code="C1", ts_ms=now - 500)
    assert ol.record_outcome(lane="ignite_vsm", symbol="5USDT",
                             direction="SHORT", event="OPEN", entry=100.0,
                             code="C2", ts_ms=now - 900)
    assert ol.record_outcome(lane="ignite_vsm", symbol="5USDT",
                             direction="SHORT", event="CLOSE", entry=100.0,
                             exit_price=103.0, reason="CLOSED_SL", code="C2",
                             ts_ms=now - 400)
    assert ol.record_outcome(lane="spot_hunter", symbol="6USDT",
                             direction="LONG", event="OPEN", entry=2.0,
                             code="S1", ts_ms=now - 300)
    text = ol.weekly_summary(days=7, now_ms=now)
    assert "scorer LONG" in text and "WIN 1" in text
    assert "ignite_vsm SHORT" in text and "SL 1" in text
    assert "spot_hunter" in text
    rows = ol.load_outcomes(since_ms=now - 86_400_000)
    assert len(rows) == 5
    scorer_close = [r for r in rows if r["event"] == "CLOSE"
                    and r["lane"] == "scorer"][0]
    assert scorer_close["pnl_pct"] == pytest.approx(10.0)


# ── VSM hourly-cap suppression counter ───────────────────────────────────

def test_hourly_cap_suppressed_counter():
    from smart_money.flow_engine import FlowEngineWorker

    eng = object.__new__(FlowEngineWorker)
    eng.cfg = SimpleNamespace(max_cards_per_hour=1)
    eng._sent_at = [1_000_000]
    eng._cap_suppressed_ts = []
    assert eng._hourly_cap_ok(2_000_000) is False
    assert eng._cap_suppressed_ts == [2_000_000]
    assert eng._hourly_cap_ok(2_000_000 + 3_600_001) is True
    assert eng._cap_suppressed_ts == [2_000_000]
