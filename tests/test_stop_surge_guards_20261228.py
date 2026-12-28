"""Owner 2026-12-28 stop-out surge round.

Complaints: stop-outs surged right after the quality round; two of the
three sample charts are IGNITE cards with TP1 RR ~0.40 (below the 0.55
gate); 'the rules produce the opposite result'.  Root-cause candidates
found in code:

1. When every timeframe rejected the structure, build_albrox_plan
   returned None and BOTH lanes fell back to the legacy mm -- which has
   NO RR/EV gate and a fixed-band stop.  Now: AlbroxWithheld ->
   WITHHOLD (frames loaded but no legal structure).
2. The RR/EV verdict depended on quality_reject string plumbing.
   Now both lanes also run mm_payout_reject() directly on the final mm.
3. Innovation silence: the catalog discovery layer required a
   CONFIRMED EXCLUSIVE verdict (needs a ListedOn fetch); one failed
   source silenced every layer.  Catalog now tracks PENDING_VERIFY
   and announces FRESH (<=48h) listings like the ListedOn layer.
"""

import types

import pandas as pd
import pytest

import smart_money.albrox as ax
import smart_money.vsm_albrox as vx


# ── mm_payout_reject ───────────────────────────────────────────────────

def test_mm_payout_reject_rr04_shape():
    # ZIL/PIPPIN-shaped numbers from the owner's screenshots: entry
    # 0.001141, stop 0.001055, TP1 0.001175 -> RR ~0.40.
    mm = {"entry": 0.001141, "sl": 0.001055, "tp1": 0.001175,
          "tp2": 0.001203, "tp3": 0.001241}
    assert vx.mm_payout_reject(mm) == "RR_TP1_LOW"


def test_mm_payout_reject_good_and_junk():
    good = {"entry": 100.0, "sl": 96.0, "tp1": 110.0, "tp2": 120.0,
            "tp3": 130.0}
    assert vx.mm_payout_reject(good) == ""
    assert vx.mm_payout_reject({}) == ""
    assert vx.mm_payout_reject(None) == ""


# ── NO_STRUCTURE withhold ──────────────────────────────────────────────

def _flat_frame(n=60):
    closes = [100.0 + (i % 7) for i in range(n)]
    rows = []
    prev = None
    for i, c in enumerate(closes):
        o = prev if prev is not None else c
        rows.append({
            "timestamp": pd.Timestamp("2026-12-01", tz="UTC")
            + pd.Timedelta(hours=i),
            "open": float(o), "high": float(max(o, c) + 0.5),
            "low": float(min(o, c) - 0.5), "close": float(c),
            "turnover": 1_000_000.0,
        })
        prev = c
    return pd.DataFrame(rows)


def test_build_plan_raises_no_structure_when_all_tfs_reject(monkeypatch):
    monkeypatch.setattr(ax, "_frame_atr", lambda frame: 10.0)
    monkeypatch.setattr(ax, "collect_target_zones", lambda *a, **k: ([], []))
    monkeypatch.setattr(ax, "build_smart_money_ladder",
                        lambda *a, **k: ({"targets": [110.0]}, [], []))
    monkeypatch.setattr(ax, "_timeframe_structural_score",
                        lambda *a, **k: 1.0)
    # risk 4.0 < 1.5 * ATR(10.0) on every timeframe
    monkeypatch.setattr(ax, "find_structural_stop",
                        lambda *a, **k: (96.0, {"source": "X"}))
    frame = _flat_frame()
    bundle = {"30m": frame, "1h": frame, "4h": frame, "ticker": {}}
    monkeypatch.setattr(vx, "load_albrox_frames",
                        lambda symbol, klines_loader=None: bundle)
    with pytest.raises(vx.AlbroxWithheld):
        vx.build_albrox_plan(
            {"base": "TEST", "symbol": "TESTUSDT", "direction": "LONG",
             "price": 100.0, "vol_24h_usd": 5_000_000.0},
            klines_loader=lambda *a, **k: [])


# ── flow lane: withhold on NO_STRUCTURE + direct RR recheck ───────────

def _flow_worker(monkeypatch, build_fake):
    import smart_money.flow_engine as fe

    calls = {"sent": 0}

    class Pub:
        chat_id = "-1001"

        def send(self, text, **kw):
            calls["sent"] += 1
            return 55

    class Sep:
        def maybe_send_before(self, *a, **k):
            return None

        def mark_posted(self, *a, **k):
            return None

    monkeypatch.setattr("smart_money.vsm_albrox.build_albrox_plan", build_fake)
    monkeypatch.setattr(fe, "format_flow_signal_card_fa",
                        lambda sig, code: f"CARD {code}")
    eng = fe.FlowEngineWorker.__new__(fe.FlowEngineWorker)
    eng.publisher = Pub()
    eng.separator = Sep()
    eng.next_code_fn = lambda: "VIVA-HYMY-V0000007"
    eng.klines_fn = lambda *a, **k: []
    eng.cfg = types.SimpleNamespace()
    eng._hourly_cap_ok = lambda now: True
    eng._mark_sent = lambda *a, **k: None
    eng._sent_at = []
    eng.last_diag = {}
    eng._kv_store = {}
    eng.kv_get = lambda k, d=None: eng._kv_store.get(k, d)
    eng.kv_set = lambda k, v: eng._kv_store.__setitem__(k, v)
    return eng, calls


def _flow_sig(mm):
    return {"symbol": "ABCUSDT", "base": "ABC", "direction": "LONG",
            "price": 100.0, "mm": mm,
            "vol_24h_usd": 1_000_000.0,
            "buy_usd_5m": 9_000.0, "sell_usd_5m": 1_000.0,
            "cvd_1h_usd": 20_000.0, "vol_ratio": 3.0,
            "bid_5pct_usd": 5_000.0, "ask_5pct_usd": 4_000.0,
            "buy_share_15m": 0.65, "executed_buy_15m_usd": 9_000.0,
            "executed_sell_15m_usd": 5_000.0}


def test_flow_publish_withholds_no_structure(monkeypatch):
    def raising(*a, **k):
        raise vx.AlbroxWithheld("NO_STRUCTURE")

    eng, calls = _flow_worker(monkeypatch, raising)
    sig = _flow_sig({"entry": 100.0, "sl": 96.0, "tp1": 110.0,
                     "tp2": 120.0, "tp3": 130.0})
    assert eng._publish(sig, [], 1_800_000_000_000) is False
    assert calls["sent"] == 0


def test_flow_publish_direct_rr_recheck_withholds(monkeypatch):
    eng, calls = _flow_worker(monkeypatch, lambda *a, **k: None)
    sig = _flow_sig({"entry": 100.0, "sl": 95.0, "tp1": 102.0,
                     "tp2": 110.0, "tp3": 120.0, "leverage": 20})
    assert eng._publish(sig, [], 1_800_000_000_000) is False
    assert calls["sent"] == 0


def test_flow_publish_good_legacy_mm_still_publishes(monkeypatch):
    eng, calls = _flow_worker(monkeypatch, lambda *a, **k: None)
    sig = _flow_sig({"entry": 100.0, "sl": 97.0, "tp1": 104.5,
                     "tp2": 107.5, "tp3": 112.0, "leverage": 20})
    assert eng._publish(sig, [], 1_800_000_000_000) is True
    assert calls["sent"] == 1


# ── innovation: catalog PENDING + fresh listing card ───────────────────

def test_innovation_catalog_pending_fresh_listing_announced():
    from smart_money.ourbit_innovation import (
        OurbitInnovationConfig, OurbitInnovationWorker)

    now = 1_797_500_000_000
    sent = []

    class _Pub:
        chat_id = "-100777"

        def send(self, text, **_kw):
            sent.append(text)
            return len(sent)

    sym_rows = [
        {"base": "NEWTOK", "full_name": "New Token", "concept_plate": [],
         "etf": False, "buy_fee_rate": 0.001,
         "open_time_ms": now - 3_600_000, "volume_quote": 500_000.0,
         "vol_change_24h_pct": 50.0, "rate_24h": 0.1, "price": 1.5},
        {"base": "OLDTOK", "full_name": "Old Token", "concept_plate": [],
         "etf": False, "buy_fee_rate": 0.001,
         "open_time_ms": now - 20 * 86_400_000, "volume_quote": 900_000.0,
         "vol_change_24h_pct": 10.0, "rate_24h": 0.05, "price": 2.5},
    ]
    kv = {}
    w = OurbitInnovationWorker(
        cfg=OurbitInnovationConfig(catalog_probe_per_step=5),
        publisher=_Pub(),
        kv_get=lambda k, d=None: kv.get(k, d),
        kv_set=lambda k, v: kv.__setitem__(k, v),
        notices_fn=lambda: [],
        article_fn=lambda _u: "",
        symbols_fn=lambda: list(sym_rows),
        klines_fn=lambda *_a, **_k: [],
        deals_fn=lambda *_a, **_k: [],
        binance_bases_fn=lambda: set(),
        mexc_bases_fn=lambda: set(),
        # ListedOn unreachable -> PENDING_VERIFY for everything.
        listedon_fn=lambda b: (503, ""),
        listedon_exchange_fn=lambda: (False, []),
    )
    n_sent = w.step(now_ms=now)
    assert n_sent >= 1
    assert any("NEWTOK" in t for t in sent)
    assert not any("OLDTOK" in t for t in sent)
    assert w._state["tokens"]["NEWTOK"]["exclusivity"] == "PENDING_VERIFY"
    assert w._state["tokens"]["OLDTOK"]["status"] == "ACTIVE"
