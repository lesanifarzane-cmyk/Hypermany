"""VSM → ALBROX handoff tests (owner 2026-12-20).

«وقتی یک نماد انتخاب میشه برای سیگنال باید بقیه کارها به ستاپ البروکس
سپرده بشه» — these tests drive the REAL ALBROX plan engines (structural stop,
target zones, ladder, smart-money MM) with synthetic tapes and prove the VSM
publish path hands the chart off to the canonical wallet-chart renderer, with
the legacy flow plan/chart as a no-drop fallback.
"""
from __future__ import annotations

from smart_money.flow_engine import (
    FlowEngineConfig,
    FlowEngineWorker,
    compute_flow_mm,
)
from smart_money.vsm_albrox import (
    build_albrox_plan,
    build_chart_candidate,
    plan_mm,
    render_albrox_chart,
)

T0 = 1_797_200_000_000
_TF_STEP = {"1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}


def _tf_bars(tf: str, n: int = 120, price: float = 100.0):
    """Swing-rich gentle uptrend so the structural engines find pivots."""
    rows = []
    px = price
    step = _TF_STEP.get(tf, 300_000)
    for i in range(n):
        drift = 0.004 if (i % 7) not in (5, 6) else -0.002
        o = px
        c = px * (1.0 + drift)
        rows.append({
            "open_time_ms": T0 + i * step,
            "close_time_ms": T0 + (i + 1) * step - 1,
            "open": o,
            "high": max(o, c) * 1.004,
            "low": min(o, c) * 0.996,
            "close": c,
            "volume_quote": 1_000_000.0,
            "taker_buy_quote": 550_000.0,
        })
        px = c
    return rows


def _loader(symbol, interval="5m", limit=120):
    return _tf_bars(interval, n=max(60, min(int(limit or 120), 140)))


def _sig(price=100.0, direction="LONG"):
    cfg = FlowEngineConfig()
    if direction == "LONG":
        mm = compute_flow_mm(price=price, direction="LONG",
                             low_10h=price * 0.97, high_10h=price * 1.04,
                             cfg=cfg)
    else:
        mm = compute_flow_mm(price=price, direction="SHORT",
                             low_10h=price * 0.97, high_10h=price * 1.04,
                             cfg=cfg)
    return {
        "base": "AAA", "symbol": "AAAUSDT", "direction": direction,
        "lane": "ACCUM_FLOW", "price": price, "mm": mm,
        "detected_at_ms": T0,
        "executed_buy_15m_usd": 3_000_000.0,
        "executed_sell_15m_usd": 1_800_000.0,
        # Owner 2026-12-26: real-volume evidence legs for _publish.
        "buy_usd_5m": 1_200_000.0, "sell_usd_5m": 600_000.0,
        "depth_unknown": False,
        "buy_share_15m": 0.625, "cvd_1h_usd": 1_200_000.0,
        "depth_ratio_5pct": 1.4, "depth_ratio_10pct": 1.2,
        "depth_ratio_20pct": 1.1, "bid_5pct_usd": 4_000_000.0,
        "ask_5pct_usd": 2_800_000.0, "vol_ratio": 3.2,
        "zone_top": price * 1.01, "zone_bottom": price * 0.975,
        "range_12_pct": 4.2, "low_10h": price * 0.97,
        "reasons": ["جریان خرید اجرایی"],
    }


def test_albrox_plan_stop_ladder_and_mm_shape():
    """The plan numbers come from the ALBROX engines, not the flow shortcut."""
    from smart_money.albrox import find_structural_stop

    entry = 130.0
    sig = _sig(price=entry, direction="LONG")
    built = build_albrox_plan(sig, klines_loader=_loader)
    assert built is not None
    plan, bundle = built
    # The stop IS the ALBROX structural stop on the chosen timeframe frame.
    atr_stop, _ = find_structural_stop(
        bundle[plan["tf"]], entry, "LONG", timeframe=plan["tf"])
    assert abs(plan["stop"] - atr_stop) < 1e-9
    assert plan["stop"] < entry
    # Calibration 2026-12-27 TF purity: HTF target bonuses removed, so the
    # 30m plan may now win the structural score on this synthetic tape.
    assert plan["tf"] in ("30m", "1h", "4h")
    targets = plan["ladder"]["targets"]
    assert len(targets) == 3
    assert targets[0] < targets[1] < targets[2]
    assert plan["ladder"]["weights"] == [50.0, 25.0, 25.0]
    # Trailing policy = ALBROX ladder policy (BE on TP1 -> TP1 on TP2).
    assert plan["ladder"]["trail_stops"][0] > plan["stop"]
    mm = plan_mm(plan)
    assert mm["albrox"] is True
    assert mm["sl"] == plan["stop"]
    assert mm["tp1"] == targets[0] and mm["tp3"] == targets[2]
    assert mm["risk_abs"] == abs(entry - plan["stop"])
    # Calibration 2026-12-27: single entry point — no second entry (e2).
    assert mm["entry2"] == 0.0
    assert int(mm["leverage"]) >= 1


def test_chart_candidate_metadata_contract():
    entry = 130.0
    sig = _sig(price=entry, direction="LONG")
    plan, _ = build_albrox_plan(sig, klines_loader=_loader)
    cand = build_chart_candidate(plan, code="VIVA-HYMY-V000042")
    assert cand.setup_code == "ALBROX"
    assert cand.signal_id == "VIVA-HYMY-V000042"
    assert cand.planned_entry == entry
    md = cand.metadata
    assert md["smart_money_aggregate"] is True
    assert md["trigger_timeframe"] == plan["tf"]
    assert md["original_sl"] == plan["stop"]
    assert md["target_ladder"]["targets"] == plan["ladder"]["targets"]
    assert md["aggregate_entry_2"] == plan["e2"]
    assert "render_zones" in md and md["smart_money_zones_locked"] is True
    assert md["smart_money_mm"].get("entry") == entry


def test_render_albrox_chart_real_png():
    """End-to-end through the CANONICAL wallet-chart renderer (generate_chart)."""
    entry = 130.0
    sig = _sig(price=entry, direction="LONG")
    plan, bundle = build_albrox_plan(sig, klines_loader=_loader)
    png = render_albrox_chart(plan, bundle, code="VIVA-HYMY-V000042",
                              live_price=entry)
    assert png and png[:8] == b"\x89PNG\r\n\x1a\n"


class _Pub:
    def __init__(self):
        self.sent = []
        self.charts = []
        self.chat_id = "-1001"

    def send(self, text, **kw):
        self.sent.append(text)
        return len(self.sent)

    def send_chart(self, png, caption, **kw):
        self.charts.append((png, caption))
        return 100 + len(self.charts)


def _worker(klines_fn):
    kv: dict[str, object] = {}
    return FlowEngineWorker(
        cfg=FlowEngineConfig(), publisher=_Pub(),
        next_code_fn=lambda: "VIVA-HYMY-V000042",
        tickers_fn=lambda: [], klines_fn=klines_fn,
        depth_fn=lambda s: {}, metadata_fn=lambda: {},
        exclude_assets_fn=lambda: set(),
        kv_get=lambda k, d=None: kv.get(k, d),
        kv_set=lambda k, v: kv.__setitem__(k, v),
    ), kv


def test_publish_hands_off_to_albrox(monkeypatch):
    import smart_money.vsm_albrox as va

    captured = {}

    def fake_render(plan, bundle, *, code, live_price=0.0):
        captured["plan"] = plan
        captured["code"] = code
        return b"ALBROX-PNG"

    monkeypatch.setattr(va, "render_albrox_chart", fake_render)
    worker, kv = _worker(_loader)
    sig = _sig(price=130.0)
    # Flow's shortcut stop sits at -10%; ALBROX's structural stop is banded
    # 3–5% on 1h/4h — deterministic separation for the swap assertion.
    sig["mm"] = compute_flow_mm(price=130.0, direction="LONG",
                                low_10h=110.0, high_10h=140.0,
                                cfg=FlowEngineConfig())
    assert worker._publish(sig, [], T0 + 1) is True
    # Card shows the ALBROX plan numbers (structural stop, not flow's 0.97×).
    assert captured["code"] == "VIVA-HYMY-V000042"
    plan = captured["plan"]
    assert plan["stop"] != sig["mm"]["sl"]
    card = worker.publisher.sent[0]
    assert f"{plan['stop']:.6g}" in card
    assert f"{plan['ladder']['targets'][0]:.6g}" in card
    # The chart handoff reached the ALBROX renderer.
    assert worker.publisher.charts[0][0] == b"ALBROX-PNG"
    # Position state keeps the ALBROX plan for the result chart.
    state = kv["sm_flow:pos:VIVA-HYMY-V000042"]
    assert state["albrox"]["ladder"]["targets"] == plan["ladder"]["targets"]
    assert state["sl"] == plan["stop"]
    assert worker._albrox_ok_n == 1


def test_publish_falls_back_to_flow_plan_without_albrox():
    """Old-style klines stub (no interval kwarg) -> legacy plan/chart, no drop."""
    worker, kv = _worker(lambda s: [])  # 5m-only style loader
    sig = _sig(price=100.0)
    assert worker._publish(sig, [], T0 + 1) is True
    card = worker.publisher.sent[0]
    assert f"{sig['mm']['sl']:.6g}" in card  # flow plan still shown
    assert worker._albrox_fallback_n == 1
    state = kv["sm_flow:pos:VIVA-HYMY-V000042"]
    assert state["sl"] == sig["mm"]["sl"]


def test_close_chart_prefers_stored_albrox_plan(monkeypatch):
    import smart_money.flow_engine as fe
    import smart_money.vsm_albrox as va

    plan_calls = []

    def fake_render(plan, bundle, *, code, live_price=0.0):
        plan_calls.append(dict(plan))
        return b"ALBROX-RESULT"

    monkeypatch.setattr(va, "render_albrox_chart", fake_render)
    monkeypatch.setattr(fe, "render_flow_chart", lambda sig, bars: b"LEGACY")
    from smart_money.vsm_albrox import build_albrox_plan
    plan, _ = build_albrox_plan(_sig(price=130.0), klines_loader=_loader)
    state0 = {
        "code": "VIVA-HYMY-V000042", "base": "AAA", "symbol": "AAAUSDT",
        "direction": "LONG", "entry": 130.0, "sl": plan["stop"],
        "tp1": plan["ladder"]["targets"][0],
        "tp2": plan["ladder"]["targets"][1],
        "tp3": plan["ladder"]["targets"][2],
        "root_id": 501, "chart_id": 502, "last_msg_id": 501,
        "hits": [], "opened_at_ms": 1, "status": "OPEN",
        "albrox": {"ladder": plan["ladder"], "stop": plan["stop"],
                   "tf": plan["tf"], "style": plan["style"],
                   "entry": 130.0, "e2": plan["e2"],
                   "direction": "LONG", "symbol": "AAAUSDT",
                   "base": "AAA", "risk": plan["risk"],
                   "sl_info": plan["sl_info"],
                   "tp_sources": plan["tp_sources"],
                   "render_zones": plan["render_zones"]},
    }
    worker, kv = _worker(_loader)
    kv["sm_flow:pos_index"] = ["VIVA-HYMY-V000042"]
    kv["sm_flow:pos:VIVA-HYMY-V000042"] = dict(state0)
    sent = worker._check_open_signals({"AAA": 99.0}, now_ms=10_000)
    assert sent == 1  # SL hit -> close card + result chart
    assert plan_calls and plan_calls[0]["stop"] == plan["stop"]
    assert worker.publisher.charts[-1][0] == b"ALBROX-RESULT"
