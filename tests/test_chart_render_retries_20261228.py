"""Owner 2026-12-28: many confirmation messages arrived WITHOUT a
chart.  render_albrox_chart now runs a retry ladder inside the
canonical ALBROX pipeline (full -> no forming append -> plain
metadata); flow _publish retries once on a freshly loaded bundle;
a still-chartless confirmation logs flow_chart_missing so the rate
is visible in host logs instead of silent.
"""

import logging
import types

import pandas as pd

import smart_money.albrox as ax
import smart_money.vsm_albrox as vx


def _plan():
    return {
        "base": "TEST", "symbol": "TESTUSDT", "direction": "LONG",
        "entry": 100.0, "e2": 100.0, "stop": 96.0, "sl_info": {},
        "ladder": {"targets": [110.0, 120.0, 130.0],
                   "weights": [60.0, 20.0, 20.0]},
        "tp_sources": [], "render_zones": [], "tf": "1h", "style": "SCALP",
        "risk": 4.0, "usd24": 5_000_000.0, "rr_tp1": 2.5, "ev_r": 3.0,
        "quality_reject": "", "veto": "",
        "trend": {"state": "UP"}, "candle": {},
        "tool": {"tool_confirmation_ts": "2026-12-01T10:00:00+00:00",
                 "confirmed_at": "2026-12-01T10:00:00+00:00",
                 "tool_entry_ts": "2026-12-01T10:00:00+00:00",
                 "tool_right_ts": "2026-12-02T00:00:00+00:00",
                 "tool_width_bars": 14.0,
                 "tool_geometry_schema": "CONFIRMATION_BUCKET_CANDLE_COUNT_V2"},
    }


def _bundle():
    ts = pd.date_range("2026-12-01", periods=50, freq="1h", tz="UTC")
    frame = pd.DataFrame({
        "timestamp": ts, "open": 100.0, "high": 101.0, "low": 99.0,
        "close": 100.5, "volume": 1.0, "turnover": 1000.0})
    return {"1h": frame,
            "forming_1h": {"timestamp": ts[-1] + pd.Timedelta(hours=1),
                           "close": 100.5},
            "ticker": {"live_price": 100.5}}


def test_render_ladder_recovers_without_forming(monkeypatch):
    seen_bundles = []
    calls = {"n": 0}

    def fake_render(agg):
        calls["n"] += 1
        seen_bundles.append(dict(agg.bundle))
        return None if calls["n"] == 1 else b"PNGOK"

    monkeypatch.setattr(ax, "render_viva_chart", fake_render)
    png = vx.render_albrox_chart(_plan(), _bundle(), code="C1",
                                 live_price=100.5)
    assert png == b"PNGOK"
    assert calls["n"] == 2
    assert "forming_1h" in seen_bundles[0]        # attempt 1: full
    assert "forming_1h" not in seen_bundles[1]    # attempt 2: stripped


def test_render_ladder_all_fail_returns_none(monkeypatch):
    monkeypatch.setattr(ax, "render_viva_chart", lambda agg: None)
    assert vx.render_albrox_chart(_plan(), _bundle(), code="C1") is None


def test_render_ladder_plain_metadata_third_attempt(monkeypatch):
    seen_md = []

    def fake_render(agg):
        seen_md.append(dict(getattr(agg.candidate, "metadata", {}) or {}))
        return None

    monkeypatch.setattr(ax, "render_viva_chart", fake_render)
    assert vx.render_albrox_chart(_plan(), _bundle(), code="C1") is None
    assert len(seen_md) == 3
    assert seen_md[2].get("pattern_type") == "SMART_MONEY_STRUCTURAL"


# ── flow _publish: reload retry + chartless warning ────────────────────

def _flow_sig():
    return {"symbol": "ABCUSDT", "base": "ABC", "direction": "LONG",
            "price": 100.0,
            "mm": {"entry": 100.0, "sl": 96.0, "tp1": 110.0,
                   "tp2": 120.0, "tp3": 130.0, "leverage": 12},
            "vol_24h_usd": 1_000_000.0,
            "buy_usd_5m": 9_000.0, "sell_usd_5m": 1_000.0,
            "cvd_1h_usd": 20_000.0, "vol_ratio": 3.0,
            "bid_5pct_usd": 5_000.0, "ask_5pct_usd": 4_000.0,
            "buy_share_15m": 0.65, "executed_buy_15m_usd": 9_000.0,
            "executed_sell_15m_usd": 5_000.0}


def _publish_worker(monkeypatch, render_seq):
    import smart_money.flow_engine as fe

    calls = {"charts": 0, "texts": 0}
    seq = list(render_seq)

    def fake_render(plan, bundle, code=None, live_price=0.0, **kw):
        calls["charts"] += 1
        return seq.pop(0) if seq else None

    monkeypatch.setattr("smart_money.vsm_albrox.render_albrox_chart",
                        fake_render)
    monkeypatch.setattr("smart_money.vsm_albrox.load_albrox_frames",
                        lambda sym, klines_loader=None: {"1h": object()})
    monkeypatch.setattr(
        "smart_money.vsm_albrox.build_albrox_plan",
        lambda sig, klines_loader=None: (_plan(), {"1h": object()}))
    monkeypatch.setattr(fe, "format_flow_signal_card_fa",
                        lambda sig, code: f"CARD {code}")

    class Pub:
        chat_id = "-1001"

        def send_chart(self, png, caption, reply_to_message_id=0):
            calls["chart_msgs"] = calls.get("chart_msgs", 0) + 1
            return 77

        def send(self, text, reply_to_message_id=0):
            calls["texts"] += 1
            return 78

    eng = fe.FlowEngineWorker.__new__(fe.FlowEngineWorker)
    eng.publisher = Pub()
    eng.separator = None
    eng.next_code_fn = lambda: "VIVA-HYMY-V0000007"
    eng.klines_fn = lambda *a, **k: []
    eng.cfg = types.SimpleNamespace()
    eng._hourly_cap_ok = lambda now: True
    eng._mark_sent = lambda *a, **k: None
    eng._sent_at = []
    eng.last_diag = {}
    eng._kv_store = {}
    _pfx = fe.FlowEngineWorker.KV_PREFIX
    eng.kv_get = lambda k, d=None: eng._kv_store.get(
        str(k).removeprefix(_pfx), d)
    eng.kv_set = lambda k, v: eng._kv_store.__setitem__(
        str(k).removeprefix(_pfx), v)
    return eng, calls


def test_flow_publish_reload_recovers_chart(monkeypatch):
    eng, calls = _publish_worker(monkeypatch, [None, b"PNGDATA"])
    assert eng._publish(_flow_sig(), [], 1_800_000_000_000) is True
    assert calls["charts"] == 2                  # initial + reload
    assert calls.get("chart_msgs") == 1          # chart actually sent


def test_flow_publish_chartless_warns(monkeypatch, caplog):
    eng, calls = _publish_worker(monkeypatch, [None, None])
    with caplog.at_level(logging.WARNING, logger="smart_money.flow_engine"):
        ok = eng._publish(_flow_sig(), [], 1_800_000_000_000)
    assert ok is True                            # chartless still sends
    assert calls.get("chart_msgs", 0) == 0
    assert "flow_chart_missing" in caplog.text
