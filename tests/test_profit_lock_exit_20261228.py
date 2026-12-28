"""Owner 2026-12-28: ~80% stop-outs today.  Positions that had been in
profit round-tripped to the initial stop because pre-TP1 there was NO
peak-based protection (BE trail arms only after TP1; the triple-1m flow
exit needs a rare alignment; the emergency law is deliberately strict).

New PROFIT LOCK: track the peak favorable excursion per position; once
armed, exit WITH the remaining profit when the giveback is deep
(hard, unconditional) or confirmed by one deterioration signal (soft).
Calibrated per style (SCALP tighter than SWING).
"""

import smart_money.flow_engine as fe
from smart_money.flow_engine import profit_lock_decision


def _dec(px, peak=103.0, strat="SWING", conf=False, direction="LONG",
         entry=100.0, sl=96.0, tp1=110.0):
    return profit_lock_decision(direction=direction, entry=entry,
                                initial_sl=sl, tp1=tp1, peak_px=peak,
                                px=px, strat=strat, confirmed_against=conf)


# entry 100 / sl 96 -> risk 4. peak 103 -> peak_r 0.75. tp1 110 -> 2.5R.

def test_not_armed_no_lock():
    d, info = _dec(100.8, peak=102.0)   # peak_r 0.5 < arm 0.65 (SWING)
    assert d is None
    assert info["peak_r"] == 0.5


def test_hard_giveback_fires_without_confirmation():
    d, info = _dec(100.6)               # cur 0.15R, giveback 0.80 >= 0.75
    assert d is not None
    assert d["reason_code"] == "CLOSED_PROFIT_LOCK"
    assert d["hard"] is True


def test_soft_giveback_needs_confirmation():
    d, _ = _dec(101.2, conf=False)      # giveback 0.60, SWING soft 0.50
    assert d is None
    d, info = _dec(101.2, conf=True)
    assert d is not None and d["hard"] is False
    assert abs(info["giveback"] - 0.6) < 1e-9


def test_shallow_giveback_never_fires():
    d, _ = _dec(101.8, conf=True)       # giveback 0.40 < SWING soft 0.50
    assert d is None
    d, _ = _dec(101.8, strat="SCALP", conf=True)   # SCALP soft 0.40 fires
    assert d is not None


def test_below_profit_floor_no_lock():
    d, _ = _dec(100.1, conf=True)       # cur_r 0.025 < 0.05 floor
    assert d is None


def test_short_mirror():
    d, _ = _dec(99.4, peak=97.0, direction="SHORT", sl=104.0, tp1=90.0)
    assert d is not None and d["hard"] is True


def test_arm_scales_with_close_tp1():
    # TP1 only 0.55R away: arm = max(0.30, 0.55*0.55)=0.3025R
    d, info = _dec(101.4, peak=101.4, tp1=102.2, strat="SWING")
    assert d is None                    # armed but no giveback yet
    assert info["arm_r"] == 0.3025
    d, _ = _dec(100.45, peak=101.4, tp1=102.2, strat="SWING", conf=True)
    assert d is not None                # giveback ~0.68 confirmed


def test_junk_inputs_fail_open():
    d, _ = profit_lock_decision(direction="LONG", entry=0, initial_sl=0,
                                tp1=0, peak_px=0, px=0)
    assert d is None
    d, _ = _dec(0)
    assert d is None


# ── worker-level + loop integration ────────────────────────────────────

def _worker():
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


def _state(**over):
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


def test_profit_lock_check_soft_needs_confirmation(monkeypatch):
    eng = _worker()
    st = _state(strat="SWING")
    eng._lock_confirmation = lambda state: False
    assert eng._profit_lock_check(st, 101.2) is None
    eng._lock_confirmation = lambda state: True
    d = eng._profit_lock_check(st, 101.2)
    assert d is not None and d["reason_code"] == "CLOSED_PROFIT_LOCK"
    # hard path ignores the confirmation entirely
    eng._lock_confirmation = lambda state: False
    d = eng._profit_lock_check(st, 100.6)
    assert d is not None and d["hard"] is True


def test_loop_closes_with_profit_lock_and_positive_pnl(monkeypatch):
    captured = {}
    import smart_money.outcome_log as ol

    monkeypatch.setattr(ol, "record_outcome",
                        lambda **kw: captured.update(kw))
    eng = _worker()
    sent = []

    class Pub:
        chat_id = "-1001"

        def send(self, text, **kw):
            sent.append(text)
            return 90 + len(sent)

        def send_photo(self, *a, **k):
            return 500

    eng.publisher = Pub()
    eng.separator = None
    eng._lock_confirmation = lambda state: True
    eng._kv_store["pos_index"] = ["C1"]
    eng._kv_store["pos:C1"] = _state()
    closed = eng._check_open_signals({"TEST": 101.2}, 1_800_000_000_000 + 3_600_000)
    assert closed >= 1
    final = eng._kv_store["pos:C1"]
    assert final["status"] == "CLOSED_PROFIT_LOCK"
    assert captured["reason"] == "CLOSED_PROFIT_LOCK"
    assert captured["extra"]["pnl_usd"] > 0


def test_loop_tracks_peak_when_no_lock_fires(monkeypatch):
    eng = _worker()

    class Pub:
        chat_id = "-1001"

        def send(self, text, **kw):
            return 90

    eng.publisher = Pub()
    eng.separator = None
    st = _state(strat="SWING")
    st.pop("peak_px")
    eng._kv_store["pos_index"] = ["C1"]
    eng._kv_store["pos:C1"] = st
    # price runs to 102 (peak_r 0.5, below SWING arm) -> stays open,
    # but the peak must be persisted for later cycles.
    eng._check_open_signals({"TEST": 102.0}, 1_800_000_000_000 + 3_600_000)
    final = eng._kv_store["pos:C1"]
    assert final["status"] == "OPEN"
    assert final["peak_px"] == 102.0


def test_loop_profit_lock_skipped_after_tp1(monkeypatch):
    eng = _worker()

    class Pub:
        chat_id = "-1001"

        def send(self, text, **kw):
            return 90

    eng.publisher = Pub()
    eng.separator = None
    eng._lock_confirmation = lambda state: True
    eng._kv_store["pos_index"] = ["C1"]
    # TP1 already hit: breakeven-gap trail governs, lock must not fire
    # even with a deep giveback from the peak.
    eng._kv_store["pos:C1"] = _state(hits=[("TP1", 110.5)], sl=100.2)
    eng._check_open_signals({"TEST": 101.2}, 1_800_000_000_000 + 3_600_000)
    final = eng._kv_store["pos:C1"]
    assert final["status"] == "OPEN"
