"""Owner 2026-12-30: daily-page results completeness (nonce 93).

Production diag (outcome-diag2/3) proved 95 CLOSE outcomes in
``sm_outcome_events`` had NO matching OPEN anywhere -- 88 ignite_vsm
+ 7 scorer, all closed before the ``closed_recent`` durable index
existed (2026-12-28).  Telegram posted those results; the strict
OPEN-day daily pages could never pair them, so they were invisible
in the app.  All 95 durable KV position states survive.

Fixes pinned here:
1. Reconcile's code universe now includes the DB-derived close/open
   code sets, so pre-index orphan closes get their OPEN backfilled
   from KV state (idempotent, never re-emits a paired code).
2. The outcome DB mirror retries once and LOGS persistent failures
   (rate-limited) instead of swallowing them silently.
3. The daily closes LIST is no longer truncated at 100 (stats always
   counted every close; the list hid Dec-27's results 101..123).
"""

import contextlib
from datetime import datetime, timedelta

import smart_money.flow_engine as fe
import smart_money.outcome_log as ol


# ── worker stub (same pattern as test_protective_floor_20261228) ──────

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
    s = {"code": "ORPH1", "base": "AEVO", "symbol": "AEVOUSDT",
         "direction": "SHORT", "entry": 0.5, "sl": 0.52,
         "initial_sl": 0.52, "tp1": 0.48, "tp2": 0.46, "tp3": 0.44,
         "strat": "SWING", "peak_px": 0.0, "hits": [],
         "opened_at_ms": 1_800_000_000_000, "status": "CLOSED_SL",
         "leverage": 20, "position_usd": 40.0, "lane": "ignite_vsm",
         "chat_id": "-1001", "text_msg_id": 5, "last_msg_id": 5,
         "confirm_text": ""}
    s.update(over)
    return s


def _capture(monkeypatch, rows):
    captured = []
    monkeypatch.setattr(ol, "load_outcomes", lambda since_ms=0: list(rows))
    monkeypatch.setattr(
        ol, "record_outcome", lambda **kw: captured.append(kw) or True)
    return captured


def test_reconcile_heals_orphan_open_outside_kv_indexes(monkeypatch):
    """The 2026-12-30 production shape: CLOSE in DB, durable state in
    KV, but the code is in NEITHER pos_index NOR closed_recent (closed
    before the index existed).  Reconcile must still backfill OPEN."""
    captured = _capture(monkeypatch, [
        {"code": "ORPH1", "event": "CLOSE", "ts_ms": 1_800_050_000_000}])
    eng = _worker()
    eng.publisher = type("_P", (), {"chat_id": "-1001"})()
    eng._kv_store["closed_recent"] = []
    eng._kv_store["pos_index"] = []
    eng._kv_store["pos:ORPH1"] = _state()
    stats = eng._reconcile_outcomes(1_800_100_000_000)
    assert stats["open_emitted"] == 1
    assert stats["close_emitted"] == 0          # CLOSE already in DB
    opens = [c for c in captured if c["event"] == "OPEN"]
    assert len(opens) == 1
    assert opens[0]["code"] == "ORPH1"
    assert opens[0]["lane"] == "ignite_vsm"
    assert opens[0]["ts_ms"] == 1_800_000_000_000   # state's opened_at_ms
    assert opens[0]["symbol"] == "AEVOUSDT"


def test_reconcile_never_reemits_paired_code(monkeypatch):
    captured = _capture(monkeypatch, [
        {"code": "ORPH1", "event": "OPEN", "ts_ms": 1_800_000_000_000},
        {"code": "ORPH1", "event": "CLOSE", "ts_ms": 1_800_050_000_000}])
    eng = _worker()
    eng.publisher = type("_P", (), {"chat_id": "-1001"})()
    eng._kv_store["pos:ORPH1"] = _state()
    stats = eng._reconcile_outcomes(1_800_100_000_000)
    assert stats["open_emitted"] == 0 and stats["close_emitted"] == 0
    assert captured == []


def test_reconcile_heals_missing_close_outside_kv_indexes(monkeypatch):
    """Mirror image: OPEN in DB, CLOSED state in KV, code absent from
    both indexes -> CLOSE backfilled from state (exit estimated)."""
    captured = _capture(monkeypatch, [
        {"code": "ORPH2", "event": "OPEN", "ts_ms": 1_800_000_000_000}])
    eng = _worker()
    eng.publisher = type("_P", (), {"chat_id": "-1001"})()
    eng._kv_store["pos:ORPH2"] = _state(
        code="ORPH2", status="CLOSED_TP3",
        hits=[["TP1", 48.0], ["TP2", 46.0], ["TP3", 0.44]])
    stats = eng._reconcile_outcomes(1_800_100_000_000)
    assert stats["close_emitted"] == 1
    assert stats["open_emitted"] == 0
    closes = [c for c in captured if c["event"] == "CLOSE"]
    assert closes[0]["reason"] == "CLOSED_TP3"
    assert closes[0]["extra"]["backfilled"] is True


# ── outcome DB mirror: retry once, log persistent failure ─────────────

class _FakeConn:
    def __init__(self, fail_first=False, always_fail=False):
        self.calls = []
        self.fail_first = fail_first
        self.always_fail = always_fail

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        if self.always_fail or (self.fail_first and len(self.calls) == 1):
            raise RuntimeError("pooler blip")


def _patch_mirror(monkeypatch, conn):
    import database.candidate_store as cs

    @contextlib.contextmanager
    def _fake_connection():
        yield conn

    monkeypatch.setattr(cs, "_connection", _fake_connection)
    monkeypatch.setattr(ol, "_db_mirror_enabled", lambda: True)
    monkeypatch.setitem(ol._OUTCOME_DB_STATE, "ready", True)
    monkeypatch.setitem(ol._OUTCOME_DB_STATE, "mirror_fail_log_at", 0.0)


_REC = {"ts_ms": 1_800_000_000_000, "lane": "ignite_vsm",
        "symbol": "AEVOUSDT", "direction": "SHORT", "event": "OPEN",
        "entry": 0.5, "exit_price": 0.0, "reason": "", "code": "ORPH1",
        "extra": {"score": 3}}


def test_db_append_retries_transient_failure(monkeypatch):
    conn = _FakeConn(fail_first=True)
    _patch_mirror(monkeypatch, conn)
    ol._db_append(dict(_REC))          # must not raise
    assert len(conn.calls) == 2        # blip + successful retry
    assert "INSERT INTO sm_outcome_events" in conn.calls[-1][0]


def test_db_append_persistent_failure_never_raises(monkeypatch):
    conn = _FakeConn(always_fail=True)
    _patch_mirror(monkeypatch, conn)
    ol._db_append(dict(_REC))          # must not raise
    assert len(conn.calls) == 2        # initial + one retry, then stop


# ── daily closes list: no 100-row truncation ──────────────────────────

def test_daily_closes_list_shows_every_close_of_the_day(monkeypatch):
    import viva_live

    try:
        from zoneinfo import ZoneInfo
        teh = ZoneInfo("Asia/Tehran")
    except Exception:
        teh = __import__("datetime").timezone(timedelta(hours=3, minutes=30))
    start = int(datetime(2026, 12, 27, 6, 0, tzinfo=teh).timestamp() * 1000)
    rows = []
    for i in range(150):
        o = start + i * 60_000
        rows.append({"ts_ms": o, "lane": "scorer", "symbol": "TESTUSDT",
                     "direction": "LONG", "event": "OPEN", "entry": 100.0,
                     "exit_price": 0.0, "reason": "", "code": f"T{i:04d}",
                     "pnl_pct": None, "extra": {}})
        rows.append({"ts_ms": o + 3_600_000, "lane": "scorer",
                     "symbol": "TESTUSDT", "direction": "LONG",
                     "event": "CLOSE", "entry": 100.0, "exit_price": 110.0,
                     "reason": "CLOSED_TP3", "code": f"T{i:04d}",
                     "pnl_pct": 10.0, "extra": {}})
    monkeypatch.setattr(ol, "load_outcomes", lambda since_ms=0: list(rows))

    import database.bot_kv as bot_kv
    monkeypatch.setattr(bot_kv, "get_json", lambda k, d=None: d)

    st = viva_live._build_state(live=False, day="2026-12-27")
    dy = st["daily"]
    assert dy["day"] == "2026-12-27"
    assert dy["vsm"]["closed"] == 150
    assert len(dy["closes"]) == 150   # was capped at 100 pre-2026-12-30
