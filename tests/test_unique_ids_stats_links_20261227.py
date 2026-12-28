"""Owner 2026-12-27 bugfix regressions (identity/stats/link layer ONLY --
signal analysis untouched):

1. Unique public IDs: ignite label codes came from a per-symbol in-memory
   burst counter (``I{BASE3}{seq:03d}``) -- collisions across restarts and
   same-prefix symbols collapsed bot-stats pairs (17 shown vs 40+ signals,
   1 closed vs 20-30) and cross-linked win-rate cards to other symbols'
   confirmations.  Production now allocates from the store IGNITE
   sequence; unwired contexts get a random-suffixed fallback.
2. ``cohort_stats`` FIFO pairing per code + orphan closes count, spot
   repeat OPENs never inflate totals; both lanes share the anchored
   2026-12-26 04:30 Asia/Tehran stats window.
3. Exact links: win-rate/bot links use the chat+message stored AT TRACK
   TIME for that position (state ``chat_id``), never the current
   publisher's chat.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

import pytest

T0 = 1_767_315_600_000  # any fixed epoch-ms base


def _row(lane, code, event, ts, pnl_usd=None, reason="", repeat=False):
    r = {"lane": lane, "code": code, "event": event, "ts_ms": ts,
         "symbol": "AAAUSDT", "direction": "LONG", "reason": reason,
         "pnl_pct": (5.0 if (pnl_usd or 0) > 0 else -5.0)}
    if pnl_usd is not None:
        r["extra"] = {"pnl_usd": pnl_usd}
    if repeat:
        r["extra"] = {**(r.get("extra") or {}), "repeat": True}
    return r


# ── 1. unique IDs ───────────────────────────────────────────────────────

def test_store_ignite_series_is_unique_and_monotonic(tmp_path):
    # Owner unique-ID engine (2026-12-29): futures lanes (IGNITE/VSM/
    # PERP) share the F series; spot is the P series.  Every mint is
    # distinct forever (atomic DB sequence -> bijective digits).
    import re as _re

    from smart_money.store import SqlRadarStore
    store = SqlRadarStore(tmp_path / "ids.sqlite", use_postgres=False)
    a = store.next_public_code("IGNITE")
    b = store.next_public_code("IGNITE")
    assert _re.fullmatch(r"VIVA-VSM-F[1-9]{6}", a), a
    assert _re.fullmatch(r"VIVA-VSM-F[1-9]{6}", b), b
    assert b != a
    others = {store.next_public_code(m) for m in ("VSM", "SPOT", "PERP")}
    assert a not in others and b not in others
    assert all(_re.fullmatch(r"VIVA-VSMS-P[1-9]{6}", c) or
               _re.fullmatch(r"VIVA-VSM-F[1-9]{6}", c) for c in others)


def test_ignite_label_codes_never_collide_same_prefix_or_restart():
    from smart_money.volume_ignite import VolumeIgnitionRegistry
    seq = iter(range(1, 1000))
    alloc = lambda: f"VIVA-HYMY-I{next(seq):07d}"  # noqa: E731
    r1 = VolumeIgnitionRegistry(code_fn=alloc)
    bonk = r1._alloc_label_code("BONK", 1)   # noqa: SLF001
    bone = r1._alloc_label_code("BONE", 1)   # same first-3 prefix
    assert bonk != bone
    # "restart": fresh registry, same allocator -> sequence continues.
    r2 = VolumeIgnitionRegistry(code_fn=alloc)
    bonk_after_restart = r2._alloc_label_code("BONK", 1)  # noqa: SLF001
    assert bonk_after_restart not in {bonk, bone}


def test_ignite_label_code_without_allocator_never_invents():
    # Owner unique-ID law (2026-12-29): the legacy random/time fallback
    # minting is REMOVED -- without a wired allocator the registry
    # returns "" and the confirmation is withheld upstream.  An ID is
    # never invented locally (that was the cross-link source).
    from smart_money.volume_ignite import VolumeIgnitionRegistry
    a = VolumeIgnitionRegistry()._alloc_label_code("BONK", 1)  # noqa: SLF001
    empty_fn = VolumeIgnitionRegistry(code_fn=lambda: "")
    c = empty_fn._alloc_label_code("BONK", 1)  # noqa: SLF001

    def _boom():
        raise RuntimeError("db down")

    d = VolumeIgnitionRegistry(code_fn=_boom)._alloc_label_code("BONK", 1)  # noqa: SLF001
    assert a == c == d == ""


def test_ignite_burst_keeps_one_stable_code_within_window():
    # Within one burst window the SAME code must come back (dedup law);
    # after expiry a fresh burst mints a NEW code -- now allocated from
    # the injected global sequence instead of the colliding per-symbol
    # counter.  (Drive pattern mirrors test_volume_ignite.)
    from smart_money.volume_ignite import VolumeIgnitionRegistry
    seq = iter(range(1, 1000))
    reg = VolumeIgnitionRegistry(
        code_fn=lambda: f"VIVA-HYMY-I{next(seq):07d}")
    ts = 1_000_000
    for i in range(12):
        reg.observe_5m("BONKUSDT", base_vol=100.0, usd_vol=50_000.0,
                       ts_ms=ts + i * 300_000)
    first = reg.observe_5m("BONKUSDT", base_vol=200.0, usd_vol=100_000.0,
                           ts_ms=ts + 12 * 300_000)
    assert first is not None and first["label_code"] == "VIVA-HYMY-I0000001"
    second = reg.observe_5m("BONKUSDT", base_vol=250.0, usd_vol=125_000.0,
                            ts_ms=ts + 13 * 300_000)
    assert second is not None and second["burst_active"] is True
    assert second["label_code"] == first["label_code"]
    third = reg.observe_5m("BONKUSDT", base_vol=400.0, usd_vol=200_000.0,
                           ts_ms=ts + 12 * 300_000 + 61 * 60_000)
    assert third is not None and third["burst_active"] is False
    assert third["label_code"] == "VIVA-HYMY-I0000002"


# ── 2. cohort stats ─────────────────────────────────────────────────────

def test_cohort_fifo_pairing_duplicate_codes():
    from smart_money.outcome_log import VSM_LANES, cohort_stats
    rows = [
        _row("ignite_vsm", "X", "OPEN", T0),
        _row("ignite_vsm", "X", "CLOSE", T0 + 1, pnl_usd=10.0,
             reason="CLOSED_TP3"),
        _row("ignite_vsm", "X", "OPEN", T0 + 2),
        _row("ignite_vsm", "X", "CLOSE", T0 + 3, pnl_usd=-4.0,
             reason="CLOSED_SL"),
        _row("ignite_vsm", "X", "OPEN", T0 + 4),
    ]
    st = cohort_stats(rows, lanes=VSM_LANES)
    assert st["total"] == 3 and st["closed"] == 2 and st["open"] == 1
    assert st["gross_profit"] == 10.0 and st["gross_loss"] == -4.0
    assert st["net"] == 6.0
    assert st["wins"] == 1 and st["losses"] == 1
    assert st["winrate"] == 50.0


def test_cohort_orphan_close_counts_as_closed_position():
    # Position opened before the 04:30 anchor (OPEN not in window) but
    # closed inside it must still appear in closed/winrate/PnL.
    from smart_money.outcome_log import VSM_LANES, cohort_stats
    rows = [_row("scorer", "Y", "CLOSE", T0 + 1, pnl_usd=7.5,
                 reason="CLOSED_TP3")]
    st = cohort_stats(rows, lanes=VSM_LANES)
    assert st["total"] == 1 and st["closed"] == 1 and st["open"] == 0
    assert st["net"] == 7.5 and st["winrate"] == 100.0


def test_cohort_spot_lanes_and_repeat_open_not_counted():
    from smart_money.outcome_log import VSMS_LANES, cohort_stats
    rows = [
        _row("spot_hunter", "S1", "OPEN", T0),
        _row("spot_hunter", "S1", "OPEN", T0 + 1, repeat=True),
        _row("ignite_spot", "S2", "OPEN", T0 + 2),
        _row("spot_hunter", "S1", "CLOSE", T0 + 3, pnl_usd=4.5,
             reason="CLOSED_TP3"),
        _row("ignite_spot", "S2", "CLOSE", T0 + 4, pnl_usd=-3.0,
             reason="CLOSED_SL"),
    ]
    st = cohort_stats(rows, lanes=VSMS_LANES, leverage=1)
    assert st["total"] == 2 and st["closed"] == 2 and st["open"] == 0
    assert st["net"] == 1.5


def test_stats_window_anchor_is_2026_12_26_0430_tehran():
    from bot.commands import _stats_since_ms
    expected = int(datetime(2026, 12, 26, 1, 0,
                            tzinfo=timezone.utc).timestamp() * 1000)
    assert _stats_since_ms() == expected


# ── 3. exact links ──────────────────────────────────────────────────────

def test_main_code_line_uses_tracked_chat_not_current_publisher():
    from smart_money.flow_engine import FlowEngineWorker

    class _Pub:
        chat_id = "-1009999999999"  # current publisher chat (WRONG target)

    w = FlowEngineWorker.__new__(FlowEngineWorker)
    w.publisher = _Pub()
    state = {"code": "VIVA-HYMY-I0000007", "chat_id": "-1001111111111",
             "text_msg_id": 42, "root_id": 43}
    line = w._main_code_line(state)  # noqa: SLF001
    assert "https://t.me/c/1111111111/42" in line
    assert "9999999999" not in line
    assert "VIVA-HYMY-I0000007" in line


def test_main_code_line_falls_back_to_publisher_chat():
    from smart_money.flow_engine import FlowEngineWorker

    class _Pub:
        chat_id = "-1009999999999"

    w = FlowEngineWorker.__new__(FlowEngineWorker)
    w.publisher = _Pub()
    state = {"code": "VIVA-HYMY-V0000009", "text_msg_id": 0, "root_id": 77}
    line = w._main_code_line(state)  # noqa: SLF001
    assert "https://t.me/c/9999999999/77" in line


def test_bot_spot_open_lines_link_stored_confirmation(monkeypatch):
    import database.bot_kv as kv
    import bot.commands as bc

    now = int(time.time() * 1000)
    state = {"cooldowns": {"AAA": {
        "status": "OPEN", "ts": now - 3_600_000, "code": "VIVA-HYMY-S0000003",
        "msg_id": 55, "last_msg_id": 55, "chat_id": "-1002222222222",
        "entry": 1.5, "price": 1.5}}}
    monkeypatch.setattr(kv, "get_json", lambda k, d=None: state)
    monkeypatch.setenv("SPOT_HUNTER_CHAT_ID", "-1003333333333")
    lines = bc._lane_open_lines("VSMS")  # noqa: SLF001
    assert lines, "expected one open spot line"
    assert "https://t.me/c/2222222222/55" in lines[0]
    assert "3333333333" not in lines[0]


def test_telegram_link_handles_at_handles():
    from smart_money.telegram import telegram_message_link as link
    assert link("@MyChannel", 7) == "https://t.me/MyChannel/7"
    assert link("-1001234567890", 42) == "https://t.me/c/1234567890/42"
    assert link("", 7) == ""
