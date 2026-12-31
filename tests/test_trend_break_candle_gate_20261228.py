"""Owner 2026-12-28 chart-illegality round.

18 live signal charts showed entries AGAINST the trend, inside ranges
before any valid break ("wait for a valid break" yet entered), and
against strong opposing candles at entry.  Law now: trend/break/candle
legality is evaluated per timeframe on CLOSED bars; a vetoed timeframe
never wins while a legal one exists, and when every timeframe vetoes
the plan is returned WITH the veto as quality_reject so both publish
lanes withhold it (never the legacy fallback).

Also covered: frozen chart-tool anchors (the tool must never drift
after confirmation; the live forming candle sits inside it), and the
win-rate link audit (first-occurrence TP links, per-chat edit guard).
"""

from types import SimpleNamespace

import pandas as pd

import smart_money.albrox as ax
import smart_money.vsm_albrox as vx


# ── synthetic tapes ────────────────────────────────────────────────────

def _frame_from_closes(closes, *, wick=0.3):
    rows = []
    prev = None
    for i, c in enumerate(closes):
        o = prev if prev is not None else c
        rows.append({
            "timestamp": pd.Timestamp("2026-12-01", tz="UTC")
            + pd.Timedelta(hours=i),
            "open": float(o), "high": float(max(o, c) + wick),
            "low": float(min(o, c) - wick), "close": float(c),
            "turnover": 1_000_000.0,
        })
        prev = c
    return pd.DataFrame(rows)


def _zigzag(points, *, seg=6):
    """Linear closes through turning-point prices every ``seg`` bars."""
    closes = []
    for a, b in zip(points[:-1], points[1:]):
        for k in range(seg):
            closes.append(a + (b - a) * (k / seg))
    closes.append(points[-1])
    return closes


def _down_frame():
    # swing highs 120 -> 116 -> 112 -> 108 ; swing lows 110 -> 106 -> 102
    return _frame_from_closes(
        _zigzag([115, 120, 110, 116, 106, 112, 102, 108, 100, 104, 99]))


def _up_frame():
    return _frame_from_closes(
        _zigzag([105, 100, 110, 104, 114, 108, 118, 112, 120, 116, 121]))


def _range_frame(end_break=False):
    closes = _zigzag([105, 110, 100, 110, 100, 110, 100, 110, 100], seg=8)
    closes += [103.0, 104.5, 104.0, 104.5, 104.0]
    if end_break:
        closes += [107.0, 111.0]
    return _frame_from_closes(closes)


def _set_last_bar(frame, *, o, h, l, c):
    f = frame.copy()
    f.iloc[-1] = {**f.iloc[-1].to_dict(), "open": o, "high": h,
                  "low": l, "close": c}
    return f


ATR = 2.0


# ── trend law ──────────────────────────────────────────────────────────

def test_long_against_downtrend_vetoed():
    veto, info = vx._legality(_down_frame(), ATR, "LONG")
    assert info["trend"]["state"] == "DOWN"
    # Hardened 2026-12-31: break-against veto outranks plain trend veto (more specific)
    assert veto in (vx.TREND_VETO_AGAINST, vx.TREND_VETO_BREAK_AGAINST)


def test_short_with_downtrend_legal():
    veto, info = vx._legality(_down_frame(), ATR, "SHORT")
    assert info["trend"]["state"] == "DOWN"
    assert veto == ""


def test_short_against_uptrend_vetoed():
    veto, info = vx._legality(_up_frame(), ATR, "SHORT")
    assert info["trend"]["state"] == "UP"
    assert veto in (vx.TREND_VETO_AGAINST, vx.TREND_VETO_BREAK_AGAINST)


def test_long_with_uptrend_legal():
    veto, info = vx._legality(_up_frame(), ATR, "LONG")
    assert veto == ""


def test_range_without_break_vetoed():
    veto, info = vx._legality(_range_frame(), ATR, "LONG")
    assert info["trend"]["state"] == "RANGE"
    assert info["trend"]["broken_long"] is False
    assert veto == vx.TREND_VETO_NO_BREAK


def test_range_with_break_legal():
    veto, info = vx._legality(_range_frame(end_break=True), ATR, "LONG")
    assert info["trend"]["broken_long"] is True
    assert veto == ""


# ── candle law ─────────────────────────────────────────────────────────

def test_strong_opposing_candle_vetoed():
    f = _up_frame()
    last_close = float(f["close"].iloc[-2])
    # big bearish body (2.2 >= 0.7 * ATR=1.4) against a LONG entry
    f = _set_last_bar(f, o=last_close + 0.2, h=last_close + 0.5,
                      l=last_close - 2.4, c=last_close - 2.0)
    veto, info = vx._legality(f, ATR, "LONG")
    assert info["candle"]["last_dir"] == "against"
    assert info["candle"]["strong_against"] is True
    assert veto == vx.CANDLE_VETO


def test_bullish_engulfing_confirms_and_records():
    f = _up_frame()
    hi = float(f["close"].iloc[-2])
    # prev bar: small bearish; last bar: big bullish body engulfing it
    f.iloc[-2, f.columns.get_loc("open")] = hi + 0.4
    f.iloc[-2, f.columns.get_loc("close")] = hi
    f.iloc[-2, f.columns.get_loc("high")] = hi + 0.6
    f.iloc[-2, f.columns.get_loc("low")] = hi - 0.1
    f = _set_last_bar(f, o=hi - 0.1, h=hi + 2.2, l=hi - 0.3, c=hi + 1.9)
    veto, info = vx._legality(f, ATR, "LONG")
    assert info["candle"]["engulfing"] is True
    assert info["candle"]["last_dir"] == "with"
    assert veto == ""


def test_pin_bar_confirms_and_records():
    f = _up_frame()
    base = float(f["close"].iloc[-2])
    f = _set_last_bar(f, o=base, h=base + 0.7, l=base - 2.2, c=base + 0.3)
    veto, info = vx._legality(f, ATR, "LONG")
    assert info["candle"]["pin_bar"] is True
    assert veto == ""


def test_opposing_engulfing_vetoed():
    f = _up_frame()
    lo = float(f["close"].iloc[-2])
    f.iloc[-2, f.columns.get_loc("open")] = lo - 0.4
    f.iloc[-2, f.columns.get_loc("close")] = lo
    f.iloc[-2, f.columns.get_loc("high")] = lo + 0.1
    f.iloc[-2, f.columns.get_loc("low")] = lo - 0.6
    f = _set_last_bar(f, o=lo + 0.1, h=lo + 0.3, l=lo - 2.0, c=lo - 1.8)
    veto, info = vx._legality(f, ATR, "LONG")
    assert info["candle"]["opp_engulfing"] is True
    assert veto == vx.CANDLE_VETO


def test_junk_frame_fails_open():
    veto, info = vx._legality(object(), ATR, "LONG")
    assert veto == ""
    assert info["candle"]["compressed"] is False


# ── plan-level integration ─────────────────────────────────────────────

def _patch_plan_engines(monkeypatch):
    monkeypatch.setattr(ax, "_frame_atr", lambda frame: 1.0)
    monkeypatch.setattr(ax, "collect_target_zones",
                        lambda *a, **k: ([], []))
    monkeypatch.setattr(
        ax, "build_smart_money_ladder",
        lambda *a, **k: ({"targets": [110.0, 120.0, 130.0],
                          "weights": [60.0, 20.0, 20.0]}, [], []))
    monkeypatch.setattr(ax, "_timeframe_structural_score",
                        lambda *a, **k: 1.0)
    monkeypatch.setattr(ax, "_select_chart_render_zones",
                        lambda *a, **k: [])
    monkeypatch.setattr(ax, "find_structural_stop",
                        lambda *a, **k: (96.0, {"source": "X"}))


def _sig(direction="LONG"):
    return {"base": "TEST", "symbol": "TESTUSDT", "direction": direction,
            "price": 100.0, "vol_24h_usd": 5_000_000.0}


def test_plan_all_timeframes_vetoed_withholds_with_reason(monkeypatch):
    _patch_plan_engines(monkeypatch)
    down = _down_frame()
    bundle = {"30m": down, "1h": down, "4h": down, "ticker": {}}
    monkeypatch.setattr(vx, "load_albrox_frames",
                        lambda symbol, klines_loader=None: bundle)
    built = vx.build_albrox_plan(_sig("LONG"),
                                 klines_loader=lambda *a, **k: [])
    assert built is not None  # vetoed plan, withheld via quality_reject
    plan, _bundle = built
    assert plan["veto"] in (vx.TREND_VETO_AGAINST, vx.TREND_VETO_BREAK_AGAINST)
    assert plan["quality_reject"] in (vx.TREND_VETO_AGAINST, vx.TREND_VETO_BREAK_AGAINST)
    assert plan["trend"]["state"] == "DOWN"


def test_plan_legal_timeframe_wins_over_vetoed(monkeypatch):
    _patch_plan_engines(monkeypatch)
    bundle = {"30m": _down_frame(), "1h": _up_frame(),
              "4h": _down_frame(), "ticker": {}}
    monkeypatch.setattr(vx, "load_albrox_frames",
                        lambda symbol, klines_loader=None: bundle)
    built = vx.build_albrox_plan(_sig("LONG"),
                                 klines_loader=lambda *a, **k: [])
    plan, _bundle = built
    assert plan["tf"] == "1h"
    assert plan["veto"] == ""
    assert plan["quality_reject"] == ""  # rr/ev fine on the patched ladder
    mm = vx.plan_mm(plan)
    assert mm["trend_state"] == "UP"
    assert mm["quality_reject"] == ""


def test_plan_range_no_break_withheld(monkeypatch):
    _patch_plan_engines(monkeypatch)
    rng = _range_frame()
    bundle = {"30m": rng, "1h": rng, "4h": rng, "ticker": {}}
    monkeypatch.setattr(vx, "load_albrox_frames",
                        lambda symbol, klines_loader=None: bundle)
    built = vx.build_albrox_plan(_sig("LONG"),
                                 klines_loader=lambda *a, **k: [])
    plan, _bundle = built
    assert plan["quality_reject"] == vx.TREND_VETO_NO_BREAK


# ── frozen tool anchors ────────────────────────────────────────────────

def test_plan_tool_anchors_live_candle_inside():
    frame = _up_frame()
    forming_ts = pd.Timestamp("2026-12-01 13:20", tz="UTC")
    bundle = {"1h": frame,
              "forming_1h": {"timestamp": forming_ts, "close": 121.0}}
    tool = vx._plan_tool_anchors("1h", bundle)
    assert tool["tool_confirmation_ts"] == forming_ts.isoformat()
    left = pd.Timestamp(tool["tool_entry_ts"])
    right = pd.Timestamp(tool["tool_right_ts"])
    # bucket math is tz-naive (production frames are naive UTC from ms)
    assert left <= forming_ts.tz_localize(None) < right  # live candle INSIDE
    assert (right - left) == pd.Timedelta(hours=14)  # 1h width law


def test_plan_tool_anchors_fall_back_to_last_closed():
    frame = _up_frame()
    tool = vx._plan_tool_anchors("1h", {"1h": frame})
    last_ts = pd.Timestamp(frame["timestamp"].iloc[-1])
    assert tool["tool_confirmation_ts"] == last_ts.isoformat()


def test_candidate_tool_anchors_never_drift_on_later_stamp():
    from smart_money.albrox import _stamp_tool_anchors

    plan = {
        "base": "TEST", "symbol": "TESTUSDT", "direction": "LONG",
        "entry": 100.0, "e2": 100.0, "stop": 96.0, "sl_info": {},
        "ladder": {"targets": [110.0, 120.0, 130.0], "weights": [60, 20, 20]},
        "tp_sources": [], "render_zones": [], "tf": "1h", "style": "SCALP",
        "risk": 4.0, "usd24": 5_000_000.0,
        "tool": {"tool_confirmation_ts": "2026-12-01T10:00:00+00:00",
                 "confirmed_at": "2026-12-01T10:00:00+00:00",
                 "tool_entry_ts": "2026-12-01T10:00:00+00:00",
                 "tool_right_ts": "2026-12-02T00:00:00+00:00",
                 "tool_width_bars": 14.0,
                 "tool_geometry_schema": "CONFIRMATION_BUCKET_CANDLE_COUNT_V2"},
    }
    cand = vx.build_chart_candidate(plan, code="VIVA-HYMY-V0000001")
    assert cand.metadata["tool_entry_ts"] == "2026-12-01T10:00:00+00:00"
    # a result render DAYS later with a fresh frame must not move the tool
    later = _frame_from_closes([200.0 + i for i in range(50)])
    later["timestamp"] = (pd.Timestamp("2026-12-05", tz="UTC")
                          + pd.to_timedelta(range(50), unit="h"))
    _stamp_tool_anchors(cand, later, "1h")
    # instants identical (isoformat tz suffix may be normalised on rewrite)
    assert pd.Timestamp(cand.metadata["tool_entry_ts"]) == \
        pd.Timestamp("2026-12-01T10:00:00+00:00").tz_localize(None)
    assert pd.Timestamp(cand.metadata["tool_right_ts"]) == \
        pd.Timestamp("2026-12-02T00:00:00+00:00").tz_localize(None)
    assert pd.Timestamp(cand.metadata["tool_confirmation_ts"]) == \
        pd.Timestamp("2026-12-01T10:00:00+00:00").tz_localize(None)


# ── outcome instrumentation ────────────────────────────────────────────

def test_entry_feature_extra_carries_legality():
    from smart_money.outcome_log import entry_feature_extra

    out = entry_feature_extra({
        "trend_state": "UP", "candle_last_dir": "with",
        "candle_engulfing": 1.0, "candle_pin_bar": 0.0,
        "candle_body_atr": 1.234, "tf": "1h"})
    assert out["trend_state"] == "UP"
    assert out["candle_last_dir"] == "with"
    assert out["candle_engulfing"] == 1.0
    assert out["candle_body_atr"] == 1.23


def test_loser_profile_legality_buckets():
    import importlib.util
    import pathlib

    path = (pathlib.Path(__file__).resolve().parent.parent
            / "ops" / "analysis" / "loser_profile.py")
    spec = importlib.util.spec_from_file_location("loser_profile", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    rows = [
        {"code": "C1", "event": "OPEN", "ts_ms": 1, "direction": "LONG",
         "symbol": "AAAUSDT", "entry": 100.0,
         "extra": {"trend_state": "DOWN", "candle_last_dir": "against"}},
        {"code": "C1", "event": "CLOSE", "ts_ms": 2, "direction": "LONG",
         "symbol": "AAAUSDT", "entry": 100.0, "exit": 90.0,
         "reason": "CLOSED_SL", "extra": {"pnl_usd": -10.0}},
        {"code": "C2", "event": "OPEN", "ts_ms": 3, "direction": "LONG",
         "symbol": "BBBUSDT", "entry": 100.0,
         "extra": {"trend_state": "UP", "candle_last_dir": "with"}},
        {"code": "C2", "event": "CLOSE", "ts_ms": 4, "direction": "LONG",
         "symbol": "BBBUSDT", "entry": 100.0, "exit": 110.0,
         "reason": "CLOSED_TP3", "extra": {"pnl_usd": 25.0}},
    ]
    rep = mod.summarize(mod.pair_trades(rows))
    assert rep["by_trend_state"]["DOWN"]["n"] == 1.0
    assert rep["by_trend_state"]["DOWN"]["net_usd"] < 0
    assert rep["by_trend_state"]["UP"]["net_usd"] > 0
    assert rep["by_candle_last_dir"]["against"]["n"] == 1.0


# ── win-rate link audit ────────────────────────────────────────────────

def test_apply_tp_link_first_occurrence_only():
    from smart_money.flow_engine import _apply_tp_link

    text = "entry <code>100</code> tp <code>107.5</code> dup <code>107.5</code>"
    out = _apply_tp_link(text, 107.5, "https://t.me/c/222/9")
    assert out.count('<a href="https://t.me/c/222/9">') == 1
    assert out.index('<a href') < out.index("dup")


def test_apply_tp_link_avoid_collision():
    from smart_money.flow_engine import _apply_tp_link

    text = "entry <code>107.5</code> tp <code>107.5</code>"
    out = _apply_tp_link(text, 107.5, "https://t.me/c/222/9",
                         avoid=[107.5])
    assert out == text


def _worker_with_publisher(pub_chat, results_chat):
    from smart_money.flow_engine import FlowEngineWorker

    w = FlowEngineWorker.__new__(FlowEngineWorker)
    calls = []
    w.publisher = SimpleNamespace(
        chat_id=pub_chat,
        edit_text=lambda mid, txt: calls.append((mid, txt)) or True)
    w.results_publisher = SimpleNamespace(chat_id=results_chat)
    w.results_chat_id = results_chat
    return w, calls


def test_mark_main_confirm_skips_wrong_chat():
    w, calls = _worker_with_publisher("-100111", "-100222")
    state = {"code": "VIVA-HYMY-V0000001", "chat_id": "-100333",
             "text_msg_id": 42, "confirm_text": "tp <code>110</code>",
             "entry": 100.0, "sl": 96.0, "tp1": 110.0, "tp2": 120.0,
             "tp3": 130.0}
    w._mark_main_confirm(state, "TP1", 9)
    assert calls == []  # would edit an unrelated message in another chat


def test_mark_main_confirm_edits_own_chat():
    w, calls = _worker_with_publisher("-100111", "-100222")
    state = {"code": "VIVA-HYMY-V0000001", "chat_id": "-100111",
             "text_msg_id": 42, "confirm_text": "tp <code>110</code>",
             "entry": 100.0, "sl": 96.0, "tp1": 110.0, "tp2": 120.0,
             "tp3": 130.0}
    w._mark_main_confirm(state, "TP1", 9)
    assert len(calls) == 1 and calls[0][0] == 42
    assert "https://t.me/c/222/9" in calls[0][1]
