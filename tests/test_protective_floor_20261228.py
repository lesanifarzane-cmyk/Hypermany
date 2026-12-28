"""Owner 2026-12-28: protective floor («کف حفاظتی») + stats integrity.

1. After TP1 (stage 1) / TP2 (stage 2) the REMAINING volume exits on
   reversal evidence BEFORE price returns to the banked level:
   hard giveback (unconditional), soft giveback + one deterioration
   confirmation, or approach (halfway back peak->level) + STRONG
   confirmation.  After any protective exit the symbol is locked
   60m -- re-entry (same or flipped) needs a fresh confirmation.
2. Outcome reconciliation repairs OPEN/CLOSE gaps from durable
   position states (TP-hit closes missing from the log biased the
   24h win-rate down) and resends undelivered final result cards.
"""

import smart_money.flow_engine as fe
import smart_money.outcome_log as ol
from smart_money.flow_engine import protective_floor_decision


def _floor(px, peak=114.0, stage=1, target=110.0, strat="SWING",
           conf=False, strong=False, direction="LONG",
           entry=100.0, sl=96.0):
    return protective_floor_decision(
        direction=direction, entry=entry, initial_sl=sl, peak_px=peak,
        px=px, stage=stage, stage_target=target, strat=strat,
        confirmed_against=conf, strong_confirmed=strong)


# entry 100 / sl 96 -> risk 4.  TP1 110 = 2.5R, TP2 120 = 5R.


def test_stage1_approach_needs_strong_confirmation():
    # peak 114 (3.5R) -> px 110.8 (2.7R): giveback 0.23 (< soft 0.45)
    # but 80% of the way back peak->TP1: approach fires only strong.
    d, info = _floor(110.8)
    assert d is None and info["approach"] >= 0.5
    d, _ = _floor(110.8, conf=True)          # normal conf not enough
    assert d is None
    d, _ = _floor(110.8, strong=True)
    assert d is not None and d["reason_code"] == "CLOSED_FLOOR_TP1"
    assert d["approach_exit"] is True


def test_stage1_soft_giveback_confirmed():
    # peak 3.5R -> px 107.5 (1.875R): giveback 0.464 >= SWING soft .45
    d, _ = _floor(107.5)
    assert d is None
    d, _ = _floor(107.5, conf=True)
    assert d is not None and d["reason_code"] == "CLOSED_FLOOR_TP1"
    assert d["hard"] is False


def test_stage1_hard_giveback_unconditional():
    # px 105.6 (1.4R): giveback 0.60 >= SWING hard 0.60
    d, _ = _floor(105.6)
    assert d is not None and d["hard"] is True


def test_stage1_not_armed_below_banked_level():
    # peak never reached TP1: even a collapse must not floor-exit.
    d, info = _floor(100.5, peak=109.0)
    assert d is None and info["peak_r"] < info["target_r"]


def test_stage1_below_profit_floor_no_exit():
    d, _ = _floor(100.1, conf=True, strong=True)   # cur_r 0.025 < 0.05
    assert d is None


def test_stage2_levels():
    # SWING stage2: hard .55 / soft .40, target TP2 120 (5R).
    # peak 128 (7R) -> px 122 (5.5R): gb 0.21 (< soft) but 75% of the
    # way back peak->TP2: approach needs strong confirmation.
    d, _ = _floor(122.0, peak=128.0, stage=2, target=120.0)
    assert d is None
    d, _ = _floor(122.0, peak=128.0, stage=2, target=120.0, strong=True)
    assert d is not None and d["reason_code"] == "CLOSED_FLOOR_TP2"
    # SCALP stage2 hard 0.50: peak 7R -> px 114 (3.5R) gb 0.50 fires
    d, _ = _floor(114.0, peak=128.0, stage=2, target=120.0, strat="SCALP")
    assert d is not None and d["hard"] is True


def test_stage1_short_mirror():
    # SHORT: TP1 90 (2.5R), peak 86 (3.5R), px 89.2 (2.7R) -> the same
    # 80% approach as the LONG case, strong confirmation required.
    d, _ = _floor(89.2, peak=86.0, target=90.0, sl=104.0,
                  direction="SHORT")
    assert d is None
    d, _ = _floor(89.2, peak=86.0, target=90.0, sl=104.0,
                  direction="SHORT", strong=True)
    assert d is not None and d["reason_code"] == "CLOSED_FLOOR_TP1"


# ── worker / loop integration ──────────────────────────────────────────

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
    eng._hourly_cap_ok = lambda now: True
    return eng


def _state(**over):
    s = {"code": "C1", "base": "TEST", "symbol": "TESTUSDT",
         "direction": "LONG", "entry": 100.0, "sl": 100.2,
         "initial_sl": 96.0, "tp1": 110.0, "tp2": 120.0, "tp3": 130.0,
         "strat": "SWING", "peak_px": 112.0, "hits": [("TP1", 110.5)],
         "opened_at_ms": 1_800_000_000_000, "status": "OPEN",
         "leverage": 12, "position_usd": 40.0, "lane": "scorer",
         "chat_id": "-1001", "text_msg_id": 5, "last_msg_id": 5,
         "confirm_text": ""}
    s.update(over)
    return s


class _Pub:
    chat_id = "-1001"

    def __init__(self, fail=False):
        self.fail = fail
        self.sent = []

    def send(self, text, **kw):
        if self.fail:
            raise RuntimeError("telegram down")
        self.sent.append(text)
        return 90 + len(self.sent)

    def send_photo(self, *a, **k):
        return 500


def _setup_loop(eng, state, conf):
    eng.publisher = _Pub()
    eng.separator = None
    eng._sell_warning_check = lambda *a, **k: None
    eng._lock_confirmation = lambda state, strong=False: bool(
        strong if conf == "strong" else conf)
    eng._kv_store["pos_index"] = [state["code"]]
    eng._kv_store[f"pos:{state['code']}"] = state


def test_loop_stage1_floor_closes_on_strong_approach(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        ol, "record_outcome",
        lambda **kw: captured.update(kw) or True)
    eng = _worker()
    _setup_loop(eng, _state(), "strong")
    now = 1_800_000_000_000 + 3_600_000
    assert eng._check_open_signals({"TEST": 109.0}, now) >= 1
    final = eng._kv_store["pos:C1"]
    assert final["status"] == "CLOSED_FLOOR_TP1"
    assert final["closed_exit_px"] == 109.0
    assert final["outcome_logged"] is True
    assert captured["reason"] == "CLOSED_FLOOR_TP1"
    assert captured["extra"]["pnl_usd"] > 0
    # durable indexes + 60m fresh-confirmation lock
    assert "C1" in eng._kv_store["closed_recent"]
    lock = eng._kv_store["floorlock:TEST"]
    assert lock["until_ms"] == now + 3_600_000
    assert lock["reason"] == "CLOSED_FLOOR_TP1"
    # while locked, _publish withholds immediately (either direction)
    assert eng._publish({"base": "TEST", "direction": "SHORT"},
                        [], now + 60_000) is False
    assert eng._floor_lock_active("TEST", now + 3_600_000 + 1) is None


def test_loop_stage1_stays_open_without_confirmation(monkeypatch):
    eng = _worker()
    _setup_loop(eng, _state(), False)
    eng._check_open_signals({"TEST": 109.0}, 1_800_000_000_000 + 3_600_000)
    assert eng._kv_store["pos:C1"]["status"] == "OPEN"
    assert "floorlock:TEST" not in eng._kv_store


def test_outcome_logged_only_on_confirmed_write(monkeypatch):
    monkeypatch.setattr(ol, "record_outcome", lambda **kw: False)
    eng = _worker()
    _setup_loop(eng, _state(), "strong")
    eng._check_open_signals({"TEST": 109.0}, 1_800_000_000_000 + 3_600_000)
    final = eng._kv_store["pos:C1"]
    assert final["status"] == "CLOSED_FLOOR_TP1"
    assert not final.get("outcome_logged")     # stays repairable
    assert "C1" in eng._kv_store["closed_recent"]


def test_undelivered_final_is_queued_for_resend(monkeypatch):
    monkeypatch.setattr(ol, "record_outcome", lambda **kw: True)
    eng = _worker()
    _setup_loop(eng, _state(), "strong")
    eng.publisher = _Pub(fail=True)
    eng._check_open_signals({"TEST": 109.0}, 1_800_000_000_000 + 3_600_000)
    pend = eng._kv_store.get("pending_finals") or []
    assert [p["code"] for p in pend] == ["C1"]


# ── reconciliation ─────────────────────────────────────────────────────

def test_reconcile_backfills_missing_close_once(monkeypatch):
    captured = []
    monkeypatch.setattr(ol, "load_outcomes", lambda since_ms=0: [])
    monkeypatch.setattr(
        ol, "record_outcome",
        lambda **kw: captured.append(kw) or True)
    eng = _worker()
    eng.publisher = _Pub()
    st = _state(code="C9", status="CLOSED_TP3", sl=110.0,
                hits=[("TP1", 110.0), ("TP2", 120.0), ("TP3", 130.0)])
    st.pop("peak_px")
    eng._kv_store["closed_recent"] = ["C9"]
    eng._kv_store["pos:C9"] = st
    stats = eng._reconcile_outcomes(1_800_100_000_000)
    assert stats["open_emitted"] == 1 and stats["close_emitted"] == 1
    close = [c for c in captured if c["event"] == "CLOSE"][0]
    assert close["reason"] == "CLOSED_TP3"
    assert close["exit_price"] == 130.0        # legacy level estimate
    assert close["extra"]["backfilled"] is True
    assert close["extra"]["pnl_usd"] > 0
    # second run sees both rows in the log: emits nothing again
    monkeypatch.setattr(
        ol, "load_outcomes",
        lambda since_ms=0: [{"code": c["code"], "event": c["event"]}
                            for c in captured])
    stats2 = eng._reconcile_outcomes(1_800_200_000_000)
    assert stats2["open_emitted"] == 0 and stats2["close_emitted"] == 0


def test_reconcile_resends_pending_final(monkeypatch):
    monkeypatch.setattr(
        ol, "load_outcomes",
        lambda since_ms=0: [{"code": "C8", "event": "OPEN"},
                            {"code": "C8", "event": "CLOSE"}])
    monkeypatch.setattr(ol, "record_outcome", lambda **kw: True)
    eng = _worker()
    pub = _Pub()
    eng.publisher = pub
    eng._kv_store["pos:C8"] = _state(
        code="C8", status="CLOSED_WIN_TRAIL", closed_exit_px=100.2,
        closed_at_ms=1_800_050_000_000)
    eng._kv_store["pending_finals"] = [
        {"code": "C8", "reason": "CLOSED_WIN_TRAIL",
         "ts_ms": 1_800_050_000_000}]
    stats = eng._reconcile_outcomes(1_800_100_000_000)
    assert stats["finals_resent"] == 1
    assert stats["finals_pending"] == 0
    assert pub.sent
    assert eng._kv_store["pending_finals"] == []
