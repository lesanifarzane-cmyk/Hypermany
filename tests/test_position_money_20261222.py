"""Regression tests for the 2026-12-22 money-management + WIN-exit-at-entry
rules (owner): $1,000 capital · $100 entry (10%) · 60% live / 40% safe-entry
split · TP1-touch → breakeven trailing stop rides just above entry → a touch
of that stop is a WIN («خروج در نقطه ورود بعد از تاچ تی پی یک»), not a loss;
emergency-exit (flow fade / reversal) fires while in profit and tags the
position as WIN when TP1 was hit.  The money section is now Persian-only."""
from __future__ import annotations

import pytest

from smart_money import position_money
from smart_money.flow_engine import (
    FlowEngineConfig,
    FlowEngineWorker,
)

# ── unit: position_money math ────────────────────────────────────────────

def test_be_gap_sl_long_and_short():
    assert position_money.be_gap_sl(100.0, "LONG") == pytest.approx(100.20)
    assert position_money.be_gap_sl(100.0, "SHORT") == pytest.approx(99.80)


def test_total_pnl_tp1_split_60_40():
    # 60 USD at TP1 (price 103.5) + 40 USD at exit (99.8), entry 100 LONG.
    total = position_money.total_pnl(
        "LONG", 100.0, tp1_px=103.5, exit_px=99.8, tp1_hit=True)
    assert total["tp1_hit"] is True
    assert total["live_usd"] == pytest.approx(60.0)
    assert total["safe_usd"] == pytest.approx(40.0)
    assert total["live_leg_pnl"] == pytest.approx(60.0 * 0.035)
    assert total["safe_leg_pnl"] == pytest.approx(40.0 * (-0.002))
    assert total["total_usd"] == pytest.approx(2.10 - 0.08)
    assert total["total_pct"] == pytest.approx(total["total_usd"] / 100.0 * 100.0)


def test_close_money_lines_win_vs_loss_wording():
    win = position_money.close_money_lines(
        "LONG", 100.0, tp1_px=103.5, tp1_hit=True,
        exit_px=99.8, reason="CLOSED_WIN_TRAIL")
    assert any("وین پوزیشن" in ln for ln in win)
    assert any("بخش اول" in ln and "بخش دوم" in ln for ln in win)  # 60/40 leg lines
    loss = position_money.close_money_lines(
        "LONG", 100.0, tp1_px=None, tp1_hit=False,
        exit_px=94.0, reason="CLOSED_SL")
    assert any("لوز پوزیشن" in ln for ln in loss)


def test_is_win_reason_covers_trail_and_emergency_win():
    assert position_money._is_win_reason("CLOSED_WIN_TRAIL") is True
    assert position_money._is_win_reason("CLOSED_WIN_TRAIL_TP2") is True
    assert position_money._is_win_reason("CLOSED_WIN_EMERGENCY") is True
    assert position_money._is_win_reason("CLOSED_TP3") is True
    assert position_money._is_win_reason("CLOSED_SL") is False
    assert position_money._is_win_reason("CLOSED_EMERGENCY") is False


def test_money_block_lines_contains_capital_split_and_risk():
    lines = position_money.money_block_lines(
        entry=100.0, stop=95.0, direction="LONG",
        targets=[103.0, 106.0, 110.0], e2=101.0, leverage=10)
    text = "\n".join(lines)
    assert "1,000" in text                     # capital
    assert "$100" in text                      # position
    assert "۶۰٪" in text and "۴۰٪" in text     # split
    assert "5.00٪" in text                     # risk distance
    assert "TP1" in text and "TP3" in text     # target lines
    assert "مدیریت سرمایه" in text
    assert "بخش اول" in text and "بخش دوم" in text


# ── unit: worker domino semantics ────────────────────────────────────────

def _worker(state0, sent=None, **klines):
    sent = sent if sent is not None else []

    class _Pub:
        def __init__(self):
            self.sent = []

        def send(self, text, *, reply_to_message_id=0, **kw):
            self.sent.append(text)
            sent.append(text)
            return 900 + len(self.sent)

    w = FlowEngineWorker.__new__(FlowEngineWorker)
    w.cfg = FlowEngineConfig()
    w.publisher = _Pub()
    w.separator = None
    w.next_code_fn = lambda: "X"
    w.klines_fn = klines.get("klines", lambda symbol: [])
    w.monitor_klines_fn = klines.get("monitor", lambda *a, **kw: [])
    w._sent_at = []
    store = {"sm_flow:pos_index": ["VIVA-HYMY-V0000007"],
             "sm_flow:pos:VIVA-HYMY-V0000007": dict(state0)}
    w.kv_get = lambda key, default=None: store.get(key, default)
    w.kv_set = lambda key, value: store.__setitem__(key, value)
    return w, store


def _base_state():
    return {
        "code": "VIVA-HYMY-V0000007", "base": "AAA", "symbol": "AAAUSDT",
        "direction": "LONG", "entry": 100.0, "sl": 95.0,
        "tp1": 103.0, "tp2": 106.0, "tp3": 110.0,
        "root_id": 501, "chart_id": 502, "last_msg_id": 501,
        "hits": [], "opened_at_ms": 1, "status": "OPEN",
    }


def test_be_gap_stop_after_tp1_is_a_win_not_loss():
    state = _base_state()
    state["hits"] = [("TP1", 103.2)]
    state["sl"] = position_money.be_gap_sl(100.0, "LONG")  # 100.2
    w, store = _worker(state)
    sent = w._check_open_signals({"AAA": 99.8}, now_ms=30_000)
    assert sent == 1
    st = store["sm_flow:pos:VIVA-HYMY-V0000007"]
    assert st["status"] == "CLOSED_WIN_TRAIL"
    text = w.publisher.sent[-1]
    assert "خروج در نقطه ورود بعد از تاچ تی پی یک" in text
    assert "وین پوزیشن" in text
    assert st["status"] != "CLOSED_SL"


def test_pre_tp1_sl_is_a_loss():
    state = _base_state()
    w, store = _worker(state)
    sent = w._check_open_signals({"AAA": 94.0}, now_ms=30_000)
    assert sent == 1
    st = store["sm_flow:pos:VIVA-HYMY-V0000007"]
    assert st["status"] == "CLOSED_SL"
    text = w.publisher.sent[-1]
    assert "لوز پوزیشن" in text
    assert "وین پوزیشن" not in text


def test_tp3_touch_is_a_win_with_money_lines():
    state = _base_state()
    state["hits"] = [("TP1", 103.2), ("TP2", 106.5)]
    state["sl"] = 103.0  # TP1-trailing stop
    w, store = _worker(state)
    sent = w._check_open_signals({"AAA": 110.5}, now_ms=30_000)
    assert sent >= 1
    st = store["sm_flow:pos:VIVA-HYMY-V0000007"]
    assert st["status"] == "CLOSED_TP3"
    text = w.publisher.sent[-1]
    assert "🏁 بستن معامله با هدف سوم" in text
    assert "وین پوزیشن" in text
    assert "بخش اول — قیمت زنده" in text  # 60% leg line


def _strict_patches(monkeypatch):
    # Owner 2026-12-26 strict law: emergency exits need the zone
    # extreme + ~70% opposing flow + adequate REAL depth.
    import data.venue_fallback as vf
    import smart_money.completed_volume as cv
    monkeypatch.setattr(cv, "buy_sell_net", lambda *a, **k: None)
    monkeypatch.setattr(vf, "fallback_depth_book", lambda *a, **k: {
        "bids": [(100.5, 100.0), (100.0, 100.0)],
        "asks": [(101.5, 100.0), (102.0, 100.0)]})


def test_emergency_exit_flow_fade_no_tp1_is_not_win(monkeypatch):
    _strict_patches(monkeypatch)
    state = _base_state()
    state["hits"] = []
    state["sl"] = 95.0
    state["zone_top"] = 101.5
    state["zone_bottom"] = 90.0

    def klines(symbol, **kw):
        rows = []
        for i in range(4):
            rows.append({
                "open_time_ms": 1_800_000_000_000 + i * 300_000,
                "open": 100.5, "high": 101.0, "low": 99.0, "close": 100.0,
                "volume_quote": 100_000.0, "taker_buy_quote": 20_000.0,
            })
        return rows

    w, store = _worker(state, klines=klines)
    sent = w._check_open_signals({"AAA": 101.0}, now_ms=30_000)
    assert sent == 1
    st = store["sm_flow:pos:VIVA-HYMY-V0000007"]
    # No TP1 hit → the emergency exit is a LOSS-grade exit (no TP1 money line).
    assert st["status"] == "CLOSED_EMERGENCY"
    text = w.publisher.sent[-1]
    assert "🚨 خروج اضطراری" in text


def test_emergency_exit_with_tp1_is_win(monkeypatch):
    _strict_patches(monkeypatch)
    state = _base_state()
    state["hits"] = [("TP1", 103.2)]
    state["sl"] = position_money.be_gap_sl(100.0, "LONG")  # 100.2
    state["zone_top"] = 101.5
    state["zone_bottom"] = 90.0

    def klines(symbol, **kw):
        rows = []
        for i in range(4):
            rows.append({
                "open_time_ms": 1_800_000_000_000 + i * 300_000,
                "open": 100.5, "high": 101.0, "low": 99.0, "close": 100.0,
                "volume_quote": 100_000.0, "taker_buy_quote": 20_000.0,
            })
        return rows

    w, store = _worker(state, klines=klines)
    # px=101.0 > be-gap sl (100.2) and px > entry → in profit, flow fades.
    # S9 two-stage law (2026-12-24): post-TP1 sell dominance first issues a
    # trader-decision WARNING (position stays open); the severe fade on the
    # next cycle then auto-exits as a WIN emergency.
    sent = w._check_open_signals({"AAA": 101.0}, now_ms=30_000)
    assert sent == 1
    st = store["sm_flow:pos:VIVA-HYMY-V0000007"]
    assert st["status"] == "OPEN"
    assert float(st.get("sell_warn_tp1_ms") or 0) > 0
    text = w.publisher.sent[-1]
    assert "هشدار فروش بالاتر از خرید" in text
    assert "تصمیم نگه‌داری یا خروج با تریدر است" in text
    sent = w._check_open_signals({"AAA": 101.0}, now_ms=90_000)
    assert sent == 1
    st = store["sm_flow:pos:VIVA-HYMY-V0000007"]
    assert st["status"] == "CLOSED_WIN_EMERGENCY"
    text = w.publisher.sent[-1]
    assert "🚨 خروج اضطراری بعد از تی پی یک" in text
    assert "وین پوزیشن" in text
    assert "بخش اول — قیمت زنده" in text


def test_emergency_exit_skipped_when_not_in_profit():
    state = _base_state()
    state["sl"] = 95.0

    def klines(symbol, **kw):
        rows = []
        for i in range(4):
            rows.append({
                "open_time_ms": 1_800_000_000_000 + i * 300_000,
                "open": 99.5, "high": 100.0, "low": 98.0, "close": 99.0,
                "volume_quote": 100_000.0, "taker_buy_quote": 20_000.0,
            })
        return rows

    w, store = _worker(state, klines=klines)
    # px=98.5 < entry (100) → in loss → no emergency exit, no close card.
    sent = w._check_open_signals({"AAA": 98.5}, now_ms=30_000)
    assert sent == 0
    st = store["sm_flow:pos:VIVA-HYMY-V0000007"]
    assert st["status"] == "OPEN"


def test_hit_card_shows_count_and_money_line():
    state = _base_state()
    state["hits"] = [("TP1", 103.2)]
    w, _ = _worker(state)
    card = w._hit_card_fa(state, "🎯 هدف TP1", 103.2, final=False,
                         just_hit_count=1)
    assert "1 هدف خورده" in card
    assert "سود/زیان معامله" in card
    assert "بخش اول — قیمت زنده" not in card  # single money line, not close text


def test_close_card_shows_winner_and_money_block():
    state = _base_state()
    state["hits"] = [("TP1", 103.2), ("TP2", 106.5)]
    state["sl"] = 103.0
    state["status"] = "CLOSED_WIN_TRAIL_TP2"
    w, _ = _worker(state)
    card = w._hit_card_fa(state, "🏁 خروج با استاپ تریلینگ", 103.6, final=True)
    assert "2 هدف خورده" in card
    assert "وین پوزیشن" in card
    assert "بخش اول — قیمت زنده" in card
    assert "🚨" not in card  # trailing stop is not an emergency exit
