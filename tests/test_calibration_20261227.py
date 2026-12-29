"""Calibration round 2026-12-27 (owner-approved; baseline
CALIB-BASELINE-20261227 in ops/calibration/):

- volume-tiered margin/leverage + $10 risk budget (stop-distance-aware size)
- single entry point (second entry e2 removed)
- TF-pure ALBROX targets (no HTF zones/swings in the trigger-TF plan)
- wide-stop entry-location gate (>10% stop distance rejects the TF plan)
- triple-confirmed 1m flow exit (book + executed trades + volume surge)
- SCALP time-stop (6h, no TP, <0.5% progress -> close)
"""
from __future__ import annotations

import pytest

from smart_money import position_money as pm


# ── volume tiers ─────────────────────────────────────────────────────────

def test_volume_tier_boundaries():
    assert pm.volume_tier(8_000_000.0)[:2] == (70.0, 20)
    assert pm.volume_tier(7_000_000.0)[:2] == (70.0, 20)
    assert pm.volume_tier(6_999_999.0)[:2] == (50.0, 15)
    assert pm.volume_tier(3_000_000.0)[:2] == (50.0, 15)
    assert pm.volume_tier(2_999_999.0)[:2] == (40.0, 12)
    assert pm.volume_tier(500_000.0)[:2] == (40.0, 12)
    assert pm.volume_tier(499_999.0)[:2] == (20.0, 10)
    assert pm.volume_tier(0.0)[:2] == (20.0, 10)      # unknown -> safest
    assert pm.volume_tier(-5.0)[:2] == (20.0, 10)


def test_margin_for_trade_risk_budget_cases():
    # ATOM-like loser card: 2.59% stop, mid-volume coin -> $40 tier @12x
    # shrunk so the $ risk at the stop is exactly the $10 budget.
    m = pm.margin_for_trade(2_000_000.0, 0.958, 0.933161, "LONG")
    assert m["leverage"] == 12
    assert m["margin_usd"] == pytest.approx(32.14, abs=0.05)
    assert m["risk_usd"] == pytest.approx(10.0, abs=0.01)
    # ZKC-like loser card: 7.5% stop -> margin floored at $10 (was $100,
    # risk $150; now risk $15 on a huge-lev top-tier coin).
    m = pm.margin_for_trade(50_000_000.0, 0.01989, 0.0183983, "LONG")
    assert m["margin_usd"] == 10.0
    assert m["risk_usd"] == pytest.approx(15.03, abs=0.05)
    # Tight stop on a thin coin: tier cap binds, risk well under budget.
    m = pm.margin_for_trade(300_000.0, 1.0, 0.99, "LONG")
    assert m["margin_usd"] == 20.0 and m["leverage"] == 10
    assert m["risk_usd"] == pytest.approx(2.0, abs=0.01)
    # SHORT mirror.
    m = pm.margin_for_trade(2_000_000.0, 0.958, 0.982839, "SHORT")
    assert m["risk_usd"] == pytest.approx(10.0, abs=0.01)


def test_margin_for_trade_never_exceeds_tier_cap():
    for vol in (0.0, 400_000.0, 1_000_000.0, 5_000_000.0, 90_000_000.0):
        m = pm.margin_for_trade(vol, 100.0, 99.9, "LONG")  # 0.1% stop
        assert m["margin_usd"] <= m["tier_cap_usd"] + 1e-9


# ── card rendering ───────────────────────────────────────────────────────

def test_money_block_single_entry_no_second_entry():
    lines = pm.money_block_lines(
        entry=100.0, stop=97.4, targets=[103.0, 106.0, 110.0],
        direction="LONG", e2=None, leverage=12, position=32.14,
        tier_label="حجم ۲۴ ساعته بین ۵۰۰ هزار تا ۳ میلیون دلار")
    text = "\n".join(lines)
    assert "تک‌نقطه‌ای" in text
    assert "ورود دوم" not in text
    assert "دو ناحیه" not in text
    assert "رده‌ی حجم" in text
    assert "$32.14" in text


def test_money_block_legacy_two_zone_still_renders_when_e2_given():
    lines = pm.money_block_lines(
        entry=100.0, stop=97.0, targets=[103.0], direction="LONG",
        e2=98.3, leverage=20, position=100.0)
    text = "\n".join(lines)
    assert "دو ناحیه" in text  # backward-compat path untouched


def test_spot_block_unchanged_flat_100():
    lines = pm.money_block_lines(
        entry=2.0, stop=1.9, targets=[2.2], direction="LONG", e2=None,
        header="مدیریت سرمایه (اسپات)")
    text = "\n".join(lines)
    assert "۱۰٪" in text and "$100.00" in text


# ── plan_mm / chart candidate ────────────────────────────────────────────

_PLAN = {"entry": 100.0, "stop": 97.4, "direction": "LONG", "e2": 100.0,
         "tf": "1h", "style": "SCALP", "usd24": 2_000_000.0,
         "sl_info": {},
         "ladder": {"targets": [103.0, 106.0, 110.0],
                    "weights": [60.0, 20.0, 20.0],
                    "trail_stops": [True, True, False]}}


def test_plan_mm_single_entry_tiered():
    from smart_money.vsm_albrox import plan_mm
    mm = plan_mm(_PLAN)
    assert mm["entry2"] == 0.0
    assert mm["leverage"] == 12                    # $500k–$3M tier
    assert mm["margin_usd"] == pytest.approx(32.05, abs=0.1)
    assert mm["risk_usd"] <= 10.0 + 1e-9
    assert mm["style"] == "SCALP"
    assert mm["vol24_usd"] == 2_000_000.0


def test_chart_candidate_single_entry_metadata():
    from smart_money.vsm_albrox import build_chart_candidate
    plan = dict(_PLAN, symbol="AAAUSDT", base="AAA", risk=2.6, atr=1.0,
                tp_sources=[], render_zones=[])
    cand = build_chart_candidate(plan, code="VIVA-HYMY-V0000777")
    md = cand.metadata
    assert md["aggregate_entry_weights"] == [100.0]
    assert md["aggregate_entry_2"] == 100.0
    assert md["aggregate_entry_blended"] == 100.0
    assert md["aggregate_entry_2_source"] == "SINGLE_ENTRY_20261227"
    assert md["calibration_leverage"] == 12


# ── TF purity + wide-stop gate (real ALBROX engines on synthetic tape) ───

def _handoff_helpers():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "th_handoff", "tests/test_vsm_albrox_handoff.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_evaluate_tf_targets_include_htf_only():
    # Owner 2026-12-29 (selective restore of the 2026-12-26 vintage):
    # HTF zone/swing candidates are BACK in the ladder pool -- the
    # calibration-era TF-purity filter is removed.  Sources may still
    # only come from the trigger TF or its HTF (never a random
    # timeframe), and render zones stay trigger-only by construction.
    from smart_money.albrox import _HTF_MAP
    from smart_money.vsm_albrox import _evaluate_tf, load_albrox_frames
    th = _handoff_helpers()
    bundle = load_albrox_frames("AAAUSDT", klines_loader=th._loader)
    for tf in ("30m", "1h", "4h"):
        frame = bundle.get(tf)
        if frame is None:
            continue
        ev = _evaluate_tf(bundle, tf, frame, 130.0, "LONG")
        assert ev is not None, tf
        allowed = {tf.lower(), str(_HTF_MAP.get(tf) or "").lower()}
        for src in ev["tp_sources"]:
            src_tf = str(src.get("timeframe") or "").lower()
            if src_tf:
                assert src_tf in allowed, (tf, src)


def test_wide_stop_gate_rejects_tf(monkeypatch):
    # Owner 2026-12-29: the calibration-era ">10% stop" TF rejection is
    # REMOVED -- a wide-stop TF now evaluates normally, and the RR/EV
    # payout gate (rr_pass) is the decider: a 15% stop against a ~2%
    # TP1 band cannot pay for its risk, so rr_pass must be False (the
    # plan is then withheld by the payout gate, not by TF fiat).
    from smart_money import albrox as ax
    from smart_money.vsm_albrox import _evaluate_tf, load_albrox_frames
    th = _handoff_helpers()
    bundle = load_albrox_frames("AAAUSDT", klines_loader=th._loader)
    frame = bundle.get("1h")
    assert frame is not None

    def far_stop(fr, entry, direction, **kw):
        return entry * 0.85, {}   # 15% stop distance

    monkeypatch.setattr(ax, "find_structural_stop", far_stop)
    ev = _evaluate_tf(bundle, "1h", frame, 130.0, "LONG")
    assert ev is not None
    assert ev["rr_pass"] is False
    assert ev["rr_tp1"] < 0.55


# ── flow exit + scalp time-stop ──────────────────────────────────────────

class _Pub:
    chat_id = ""
    def send(self, *a, **k):
        return 1


def _worker(kv, klines_by_tf):
    from smart_money.flow_engine import FlowEngineConfig, FlowEngineWorker

    def _klines(sym, interval="5m", limit=100):
        return list(klines_by_tf.get(interval) or [])

    return FlowEngineWorker(
        cfg=FlowEngineConfig(), publisher=_Pub(),
        next_code_fn=lambda: "VIVA-HYMY-V0000099",
        tickers_fn=lambda: [], klines_fn=_klines,
        depth_fn=lambda s: {"bids": [], "asks": []},
        kv_get=lambda k, d=None: kv.get(k, d),
        kv_set=lambda k, v: kv.__setitem__(k, v))


def _bars_1m(last_vol=2000.0, last_tb=600.0, base_vol=1000.0, base_tb=500.0):
    """20 completed 1m bars + 1 forming bar (must be ignored)."""
    bars = []
    for _ in range(19):
        bars.append({"volume_quote": base_vol, "taker_buy_quote": base_tb})
    bars.append({"volume_quote": last_vol, "taker_buy_quote": last_tb})
    bars.append({"volume_quote": 50.0, "taker_buy_quote": 50.0})  # forming
    return bars


_STATE = {"symbol": "AAAUSDT", "direction": "LONG", "entry": 100.0,
          "sl": 97.0, "tp1": 103.0, "strat": "SCALP",
          "opened_at_ms": 1_000_000, "hits": []}


def _book(bid_usd=300.0, ask_usd=700.0):
    return {"bids": [(100.0, bid_usd / 100.0)], "asks": [(100.0, ask_usd / 100.0)]}


def test_flow_exit_triple_confirm_fires(monkeypatch):
    import smart_money.flow_engine as fe
    monkeypatch.setattr(fe, "fetch_flow_depth", lambda s: _book())
    w = _worker({}, {"1m": _bars_1m()})   # last bar 70% sell, 2x volume
    out = w._flow_exit_check(dict(_STATE), 100.5)   # in profit, pre-TP1
    assert out is not None and out["reason"] == "FLOW_EXIT"


def test_flow_exit_guards(monkeypatch):
    import smart_money.flow_engine as fe
    w = _worker({}, {"1m": _bars_1m()})
    # balanced book -> no exit
    monkeypatch.setattr(fe, "fetch_flow_depth", lambda s: _book(500, 500))
    assert w._flow_exit_check(dict(_STATE), 100.5) is None
    # empty book (honest unknown) -> no exit
    monkeypatch.setattr(fe, "fetch_flow_depth",
                        lambda s: {"bids": [], "asks": []})
    assert w._flow_exit_check(dict(_STATE), 100.5) is None
    # opposing book but last-bar volume NOT surging -> no exit
    monkeypatch.setattr(fe, "fetch_flow_depth", lambda s: _book())
    w2 = _worker({}, {"1m": _bars_1m(last_vol=1100.0, last_tb=330.0)})
    assert w2._flow_exit_check(dict(_STATE), 100.5) is None
    # volume surge + book against, but executed flow still with us -> none
    w3 = _worker({}, {"1m": _bars_1m(last_vol=2000.0, last_tb=1600.0)})
    assert w3._flow_exit_check(dict(_STATE), 100.5) is None
    # not in profit -> never (owner: close at positive profit only)
    monkeypatch.setattr(fe, "fetch_flow_depth", lambda s: _book())
    w4 = _worker({}, {"1m": _bars_1m()})
    assert w4._flow_exit_check(dict(_STATE), 99.0) is None
    # SHORT mirror: 70% buy pressure + heavy ask... bid-heavy book fires
    st = dict(_STATE, direction="SHORT", entry=100.0)
    monkeypatch.setattr(fe, "fetch_flow_depth", lambda s: _book(700, 300))
    w5 = _worker({}, {"1m": _bars_1m(last_vol=2000.0, last_tb=1400.0)})
    assert w5._flow_exit_check(st, 99.5) is not None


def test_flow_exit_skipped_after_tp1(monkeypatch):
    import smart_money.flow_engine as fe
    monkeypatch.setattr(fe, "fetch_flow_depth", lambda s: _book())
    w = _worker({}, {"1m": _bars_1m()})
    monkeypatch.setattr(w, "_flow_fade_emergency", lambda *a, **k: None)
    monkeypatch.setattr(w, "_strict_emergency", lambda *a, **k: None)
    # Flow-exit conditions hold, but TP1 already hit -> only strict laws run.
    assert w._emergency_exit_check(dict(_STATE), 101.0, 2_000_000,
                                   tp1_hit=True) is None


def test_scalp_time_stop():
    w = _worker({}, {})
    opened = 1_000_000
    later = opened + 7 * 3600 * 1000
    st = dict(_STATE, opened_at_ms=opened)
    out = w._scalp_time_stop_check(st, 100.2, later)    # +0.2% < 0.5%
    assert out is not None and out["reason_code"] == "CLOSED_TIME_STOP"
    assert w._scalp_time_stop_check(st, 100.8, later) is None     # progressed
    assert w._scalp_time_stop_check(st, 100.2,
                                    opened + 5 * 3600 * 1000) is None  # young
    swing = dict(st, strat="SWING")
    assert w._scalp_time_stop_check(swing, 100.2, later) is None
    hit = dict(st, hits=[("TP1", 103.0)])
    assert w._scalp_time_stop_check(hit, 100.2, later) is None
    # losing much also counts as no progress (already handled by SL, but
    # the time-stop may close it earlier at a smaller loss)
    out2 = w._scalp_time_stop_check(st, 98.0, later)
    assert out2 is not None
