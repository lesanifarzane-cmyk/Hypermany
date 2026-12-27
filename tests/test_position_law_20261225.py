"""Owner 2026-12-25 laws:

* ONE active confirmed signal per symbol -- while a position is OPEN no
  second signal publishes on that base (same direction repeat OR
  opposite flip), in VSM and in spot alike;
* zone exit: a LONG reaching major supply with sell-dominant 5m net
  exits there (mirror for SHORT into demand) -- the flip then needs a
  FRESH confirmation after the close;
* leverage 20x in every VSM card calculation ($60 live + $40 safe);
* ignite confirms respect the same law via active_fn/track_fn and never
  publish into the Innovation channel;
* spot ignite cards carry the position-context reading (bottom/top x
  net side) and the conditional-entry line.
"""
from __future__ import annotations

import pytest

NOW_MS = 1_800_000_000_000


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
    # Owner 2026-12-26: ignite confirms now REQUIRE real volume evidence
    # (siding split + readable depth) -- supply both in fixtures.  Spot
    # book around the 4.48 test price; futures book around ~103.
    monkeypatch.setattr(ob_spot, "get_ourbit_spot_depth",
                        lambda sym, **k: {
                            "bids": [(4.45, 1000.0), (4.42, 1000.0)],
                            "asks": [(4.52, 1000.0), (4.55, 1000.0)]})
    monkeypatch.setattr(ct, "fetch_live_price",
                        lambda sym, fallback=0.0: float(fallback or 0.0))
    monkeypatch.setattr(cv, "completed_volume_section", lambda *a, **k: "")
    monkeypatch.setattr(cv, "buy_sell_net", lambda *a, **k: None)
    import smart_money.flow_engine as _fe
    monkeypatch.setattr(_fe, "fetch_flow_depth", lambda s, **k: {
        "bids": [(102.0, 5000.0), (101.0, 5000.0)],
        "asks": [(104.0, 5000.0), (105.0, 5000.0)]})
    monkeypatch.setattr(cv, "executed_flow_summary", lambda *a, **k: None)


# ── flow worker helpers ──────────────────────────────────────────────────

class _Pub:
    chat_id = "-1001"

    def __init__(self):
        self.sent = []

    def send(self, text, **kw):
        self.sent.append(text)
        return 500 + len(self.sent)


def _flow_worker(kv):
    from smart_money.flow_engine import FlowEngineConfig, FlowEngineWorker
    return FlowEngineWorker(
        cfg=FlowEngineConfig(), publisher=_Pub(),
        next_code_fn=lambda: "VIVA-HYMY-V0000099",
        tickers_fn=lambda: [], klines_fn=lambda s: [],
        depth_fn=lambda s: {"bids": [], "asks": []},
        kv_get=lambda k, d=None: kv.get(k, d),
        kv_set=lambda k, v: kv.__setitem__(k, v),
    )


def _open_state(**over):
    state = {
        "code": "VIVA-HYMY-V0000009", "base": "AAA", "symbol": "AAAUSDT",
        "direction": "LONG", "entry": 100.0, "sl": 95.0,
        "tp1": 120.0, "tp2": 140.0, "tp3": 160.0,
        "capital": 1000.0, "position_usd": 100.0, "e2": 98.0,
        "zone_resistance": 110.0, "zone_support": 90.0,
        "zone_top": 112.0, "zone_bottom": 88.0,
        "root_id": 501, "chart_id": 0, "last_msg_id": 501,
        "hits": [], "opened_at_ms": NOW_MS - 3_600_000, "status": "OPEN",
        "albrox": {},
    }
    state.update(over)
    return state


def _seed_open(kv, state):
    kv["sm_flow:pos_index"] = [state["code"]]
    kv[f"sm_flow:pos:{state['code']}"] = state


def test_flow_publish_blocked_while_position_open_any_direction():
    kv = {}
    worker = _flow_worker(kv)
    _seed_open(kv, _open_state())
    bars = []
    for direction in ("SHORT", "LONG"):
        sig = {"base": "AAA", "symbol": "AAAUSDT", "direction": direction,
               "price": 101.0}
        assert worker._publish(sig, bars, NOW_MS) is False
    assert worker.publisher.sent == []
    assert getattr(worker, "_repeat_blocked_n", 0) == 2


def _fat_book():
    return {"bids": [(109.0, 100.0), (108.0, 100.0)],
            "asks": [(110.0, 100.0), (111.0, 100.0)]}


def test_zone_exit_closes_long_at_supply_with_sell_dominance(monkeypatch):
    import smart_money.completed_volume as cv
    import data.venue_fallback as vf
    monkeypatch.setattr(cv, "buy_sell_net", lambda *a, **k: {
        "buy_usd": 300.0, "sell_usd": 700.0,
        "net_usd": -400.0, "buy_share": 0.30, "source": "binance_futures"})
    # Owner 2026-12-26 strict law: adequate REAL depth must back the exit.
    monkeypatch.setattr(vf, "fallback_depth_book",
                        lambda *a, **k: _fat_book())
    kv = {}
    worker = _flow_worker(kv)
    _seed_open(kv, _open_state())
    sent = worker._check_open_signals({"AAA": 109.5}, NOW_MS)
    assert sent >= 1
    state = kv["sm_flow:pos:VIVA-HYMY-V0000009"]
    assert state["status"] == "CLOSED_ZONE_EXIT"
    assert kv["sm_flow:pos_index"] == []
    assert any("زون عرضه" in s for s in worker.publisher.sent)


def test_zone_exit_needs_opposing_dominance(monkeypatch):
    import smart_money.completed_volume as cv
    monkeypatch.setattr(cv, "buy_sell_net", lambda *a, **k: {
        "buy_usd": 650.0, "sell_usd": 350.0,
        "net_usd": 300.0, "buy_share": 0.65, "source": "binance_futures"})
    kv = {}
    worker = _flow_worker(kv)
    _seed_open(kv, _open_state())
    worker._check_open_signals({"AAA": 109.5}, NOW_MS)
    # buy dominance at supply -> no zone exit, position stays open
    assert kv["sm_flow:pos:VIVA-HYMY-V0000009"]["status"] == "OPEN"
    assert kv["sm_flow:pos_index"] == ["VIVA-HYMY-V0000009"]


def test_leverage_20_in_flow_and_plan_mm():
    from smart_money.flow_engine import FlowEngineConfig, compute_flow_mm
    mm = compute_flow_mm(price=100.0, direction="LONG", low_10h=90.0,
                         high_10h=110.0, cfg=FlowEngineConfig())
    assert mm["leverage"] == 20
    from smart_money.vsm_albrox import plan_mm
    plan = {"entry": 100.0, "stop": 97.0, "direction": "LONG", "e2": 100.0,
            "tf": "30m",
            "ladder": {"targets": [103.0, 106.0, 110.0],
                       "weights": [50.0, 25.0, 25.0],
                       "trail_stops": [True, True]}}
    # Calibration 2026-12-27: leverage is tiered by 24h turnover — unknown
    # turnover takes the safest tier (10x); a >$7M coin keeps 20x.
    assert plan_mm(plan)["leverage"] == 10
    assert plan_mm({**plan, "usd24": 8_000_000.0})["leverage"] == 20
    assert plan_mm({**plan, "usd24": 8_000_000.0})["entry2"] == 0.0


# ── ignite guards ────────────────────────────────────────────────────────

def _bars(px0=100.0, step_px=0.1, vol_q=10_000.0):
    bars = []
    slot = NOW_MS - (NOW_MS % 300_000)
    for i in range(60):
        ts = slot - (59 - i) * 300_000
        o = px0 + i * step_px
        c = o + step_px * 0.5
        bars.append({
            "open_time_ms": ts, "close_time_ms": ts + 299_999,
            "open": o, "high": c + abs(step_px) * 0.4, "low": o - abs(step_px) * 0.4,
            "close": c, "volume_base": vol_q / c, "volume_quote": vol_q,
            "taker_buy_quote": vol_q * 0.7,
        })
    return bars


def _ignite_engine(bars=None, **kw):
    from smart_money.volume_ignite import IgnitionEngine, VolumeIgnitionRegistry
    sent, charts = [], []
    bars = bars if bars is not None else _bars()

    def kl(sym, interval, limit):
        return list(bars[-int(limit):])

    eng = IgnitionEngine(
        ticker_fns={"VSM": lambda: [], "SPOT": lambda: []},
        lane_klines={"VSM": kl, "SPOT": kl},
        lane_deals={"VSM": lambda s: [], "SPOT": lambda s: []},
        publish=lambda text, lane: sent.append((text, lane)) or 777,
        chart_publish=lambda png, title, text, lane: charts.append((png, title, text, lane)) or (880, 881),
        registry=VolumeIgnitionRegistry(min_window_usd=0.0, min_minute_usd=0.0),
        now_fn=lambda: NOW_MS / 1000.0,
        **kw,
    )
    return eng, sent, charts


_PAYLOAD = {
    "kind": "1m", "label_code": "VIVA-HYMY-IAAA001", "price": 103.0,
    "ratio": 4.0, "ratio_5m": 4.0, "ratio_1m": 2.0,
    "vol_base": 4_000.0, "vol_usd": 412_000.0,
    "base_1m": 1_000.0, "usd_1m": 103_000.0,
    "buy_tokens": 800.0, "sell_tokens": 200.0,
    "bar_ms": NOW_MS - 60_000,
}


def test_ignite_confirm_suppressed_when_position_active():
    eng, sent, charts = _ignite_engine(active_fn=lambda b, l: True)
    eng._confirm("AAAUSDT", dict(_PAYLOAD), lane="VSM")
    eng._confirm("AAAUSDT", dict(_PAYLOAD), lane="SPOT")
    assert sent == [] and charts == []


def test_ignite_confirm_never_publishes_to_innovation():
    eng, sent, charts = _ignite_engine()
    eng._confirm("AAAUSDT", dict(_PAYLOAD), lane="INNOV")
    assert sent == [] and charts == []


def test_ignite_confirm_tracks_position():
    tracked = []
    # Quality gate 2026-12-27: the default gentle tape builds a plan whose
    # TP1 cannot pay for its stop (RR_TP1_LOW -> withheld by design); use
    # a stronger tape whose ladder passes rr_tp1 >= 0.75 / EV >= 1.10R.
    eng, sent, charts = _ignite_engine(bars=_bars(step_px=0.5),
                                       track_fn=tracked.append)
    eng._confirm("AAAUSDT", dict(_PAYLOAD), lane="VSM")
    assert sent or charts
    assert tracked and tracked[0]["lane"] == "VSM"
    assert tracked[0]["code"] == "VIVA-HYMY-IAAA001"
    assert tracked[0]["entry"] > 0 and tracked[0]["sl"] > 0


def test_spot_ignite_context_and_condition_lines():
    from smart_money.volume_ignite import IgnitionEngine, VolumeIgnitionRegistry
    sent, charts = [], []
    # declining tape ending at the lows; payload price sits at the low
    bars = _bars(px0=5.0, step_px=-0.01, vol_q=50_000.0)

    def kl(sym, interval, limit):
        return list(bars[-int(limit):])

    eng = IgnitionEngine(
        ticker_fns={"SPOT": lambda: []}, lane_klines={"SPOT": kl},
        lane_deals={"SPOT": lambda s: []},
        publish=lambda text, lane: sent.append((text, lane)) or 777,
        chart_publish=lambda png, title, text, lane: charts.append((png, title, text, lane)) or (880, 881),
        registry=VolumeIgnitionRegistry(min_window_usd=0.0, min_minute_usd=0.0),
        now_fn=lambda: NOW_MS / 1000.0,
    )
    eng._burst_lane["UNIUSDT"] = "SPOT"
    eng._confirm("UNIUSDT", {
        "kind": "5m", "label_code": "VIVA-HYMY-IUNI008", "price": 4.48,
        "ratio": 3.5, "ratio_5m": 3.5, "ratio_1m": 0.0,
        "vol_base": 15_387.0, "vol_usd": 68_973.0,
        "base_1m": 0.0, "usd_1m": 0.0,
        "buy_tokens": 1_200.0, "sell_tokens": 300.0,
        "bar_ms": NOW_MS - 300_000,
    }, lane="SPOT")
    texts = [t for t, _l in sent] + [c[2] for c in charts]
    assert len(texts) == 1
    text = texts[0]
    assert "کف ناحیه + خرید غالب" in text
    assert "شرط ورود" in text
    assert "VSMS · جریان سفارشات اسپات" in text
