"""Owner 2026-12-29 laws:

* unique-ID engine: futures ``VIVA-VSM-F######`` / spot
  ``VIVA-VSMS-P######`` minted once ever (atomic sequence ->
  bijective six digits 1-9, no adjacent repeats); NO invented
  fallbacks (time/hash/random/placeholder) anywhere;
* track/link binding can never overwrite a still-OPEN position
  (the TRUST->FF cross-link class), and finals quarantine on any
  code/symbol mismatch;
* single-entry cards: the synthesized 60%/40% second leg is gone;
* stop law: the fast monitor pass executes hard TP/SL on FRESH
  (uncached) prices and never runs the soft evidence block;
* zone law: entry inside/against opposing FVG/IFVG/OB/FLIP/
  supply-demand inventory (or baseless in range) is vetoed.
"""
from __future__ import annotations

import re

import pytest

NOW_MS = 1_800_000_000_000
FUT_RE = re.compile(r"^VIVA-VSM-F[1-9]{6}$")
SPOT_RE = re.compile(r"^VIVA-VSMS-P[1-9]{6}$")


# ── ID engine ────────────────────────────────────────────────────────────

def test_public_id_engine_format_uniqueness_no_adjacent_repeats():
    from smart_money.public_ids import (
        MAX_SEQ_PER_SERIES, encode_digits, format_public_id,
        is_new_public_id, parse_public_id)
    seen = set()
    for seq in list(range(1, 50_001)) + [MAX_SEQ_PER_SERIES - 1,
                                         MAX_SEQ_PER_SERIES]:
        d = encode_digits(seq)
        assert len(d) == 6 and all(c in "123456789" for c in d)
        assert all(d[i] != d[i - 1] for i in range(1, 6)), d
        assert d not in seen
        seen.add(d)
    for series, pat in (("F", FUT_RE), ("P", SPOT_RE)):
        code = format_public_id(1832, series)
        assert pat.match(code), code
        assert is_new_public_id(code)
        assert parse_public_id(code) == (series, 1832)
    # legacy codes are recognised as NOT new-engine
    assert parse_public_id("VIVA-HYMY-I0001832") is None
    assert not is_new_public_id("VIVA-HYMY-I0001832")
    with pytest.raises(ValueError):
        encode_digits(MAX_SEQ_PER_SERIES + 1)


def test_code_ledger_refuses_duplicate_mints():
    from smart_money.public_ids import CodeLedger
    ledger = CodeLedger(lambda: "VIVA-VSM-F121212")
    assert ledger.mint() == "VIVA-VSM-F121212"
    with pytest.raises(RuntimeError):
        ledger.mint()
    empty = CodeLedger(lambda: "")
    with pytest.raises(RuntimeError):
        empty.mint()


def test_store_mints_new_format_per_market(tmp_path):
    from smart_money.store import SqlRadarStore
    store = SqlRadarStore(tmp_path / "ids2.sqlite", use_postgres=False)
    codes = [store.next_public_code(m)
             for m in ("VSM", "IGNITE", "PERP", "SPOT", "SPOT")]
    assert len(set(codes)) == 5
    for c in codes[:3]:
        assert FUT_RE.match(c), c
    for c in codes[3:]:
        assert SPOT_RE.match(c), c


def test_aggregate_public_code_never_hash_mints():
    from smart_money.aggregate import format_public_code_from_id
    # stored/new codes pass verbatim; internal legacy ids NEVER
    # synthesize a (collidable) hashed code.
    assert format_public_code_from_id("VIVA-VSM-F121212", "PERP") == "VIVA-VSM-F121212"
    assert format_public_code_from_id("VIVA-HYMY-I0000007", "PERP") == "VIVA-HYMY-I0000007"
    assert format_public_code_from_id("smagg-abcdef123456-1h", "PERP") == ""
    assert format_public_code_from_id("", "PERP") == ""


def test_chart_footer_prefers_new_public_id():
    from types import SimpleNamespace

    from bot.messages_v7 import _artifact_signal_id
    cand = SimpleNamespace(
        metadata={"public_code": "VIVA-VSM-F121212",
                  "artifact_signal_id": "smagg-zzz-1h"},
        signal_id="smagg-zzz-1h")
    assert _artifact_signal_id(cand) == "VIVA-VSM-F121212"
    legacy = SimpleNamespace(
        metadata={"public_code": "VIVA-HYMY-I0001832",
                  "artifact_signal_id": "smagg-zzz-1h"},
        signal_id="smagg-zzz-1h")
    assert _artifact_signal_id(legacy) == "smagg-zzz-1h"


# ── flow worker harness (mirrors test_position_law_20261225) ─────────────

class _Pub:
    chat_id = "-1001"

    def __init__(self):
        self.sent = []

    def send(self, text, **kw):
        self.sent.append(text)
        return 500 + len(self.sent)


def _flow_worker(kv, code_fn=None):
    from smart_money.flow_engine import FlowEngineConfig, FlowEngineWorker
    return FlowEngineWorker(
        cfg=FlowEngineConfig(), publisher=_Pub(),
        next_code_fn=code_fn or (lambda: "VIVA-VSM-F121212"),
        tickers_fn=lambda: [], klines_fn=lambda s: [],
        depth_fn=lambda s: {"bids": [], "asks": []},
        kv_get=lambda k, d=None: kv.get(k, d),
        kv_set=lambda k, v: kv.__setitem__(k, v),
    )


def _open_state(**over):
    state = {
        "code": "VIVA-VSM-F121212", "base": "AAA", "symbol": "AAAUSDT",
        "direction": "LONG", "entry": 100.0, "sl": 95.0,
        "tp1": 120.0, "tp2": 140.0, "tp3": 160.0,
        "capital": 1000.0, "position_usd": 100.0, "e2": 0.0,
        "root_id": 501, "text_msg_id": 501, "chart_id": 0,
        "chat_id": "-1001", "last_msg_id": 501,
        "hits": [], "opened_at_ms": NOW_MS - 3_600_000, "status": "OPEN",
        "albrox": {}, "leverage": 10,
    }
    state.update(over)
    return state


def _seed_open(kv, state):
    kv["sm_flow:pos_index"] = [state["code"]]
    kv[f"sm_flow:pos:{state['code']}"] = state


def test_track_position_refuses_overwrite_open_binding():
    kv = {}
    worker = _flow_worker(kv)
    _seed_open(kv, _open_state())
    worker._track_position(
        {"base": "ZZZ", "symbol": "ZZZUSDT", "direction": "SHORT",
         "mm": {"entry": 5.0, "sl": 6.0, "tp1": 4.0, "tp2": 3.0,
                "tp3": 2.0}, "albrox": {}},
        code="VIVA-VSM-F121212", root_id=999, chart_id=0,
        now_ms=NOW_MS + 1000)
    kept = kv["sm_flow:pos:VIVA-VSM-F121212"]
    assert kept["symbol"] == "AAAUSDT"
    assert kept["text_msg_id"] == 501


def test_track_position_refuses_empty_code():
    kv = {}
    worker = _flow_worker(kv)
    worker._track_position(
        {"base": "ZZZ", "symbol": "ZZZUSDT", "direction": "SHORT",
         "mm": {"entry": 5.0, "sl": 6.0, "tp1": 4.0, "tp2": 3.0,
                "tp3": 2.0}, "albrox": {}},
        code="", root_id=999, chart_id=0, now_ms=NOW_MS)
    assert not [k for k in kv if k.startswith("sm_flow:pos:")]


def test_flow_card_single_entry_no_ghost_second_leg():
    from smart_money.flow_engine import format_flow_signal_card_fa
    sig = {
        "symbol": "AAAUSDT", "base": "AAA", "direction": "LONG",
        "price": 100.0, "detected_at_ms": NOW_MS, "reasons": ["حجم تکمیل‌شده"],
        "mm": {"entry": 100.0, "sl": 95.0, "tp1": 110.0, "tp2": 120.0,
               "tp3": 130.0, "entry2": 0.0, "leverage": 10,
               "margin_usd": 40.0},
    }
    card = format_flow_signal_card_fa(sig, code="VIVA-VSM-F121212")
    assert "تک‌نقطه‌ای" in card          # single-entry rendering
    assert "دو ناحیه" not in card        # no synthesized 60%/40% leg
    assert "VIVA-VSM-F121212" in card


def test_monitor_hard_only_executes_sl_and_skips_soft_block(monkeypatch):
    kv = {}
    worker = _flow_worker(kv)
    _seed_open(kv, _open_state())
    calls = []
    for name in ("_protective_floor_check", "_emergency_exit_check",
                 "_scalp_time_stop_check", "_zone_exit_check",
                 "_sell_warning_check"):
        monkeypatch.setattr(
            worker, name,
            (lambda n: (lambda *a, **k: calls.append((n, dict(k))) or None))(name))
    # Owner 2026-12-29 fast-monitor fix: the hard pass DOES run the
    # pure-math exits (scalp time-stop + hard profit-lock/floor via
    # hard_math_only=True -- no fetches), but must NEVER touch the
    # evidence-fetching checks (emergency/zone/sell-warning).
    worker._check_open_signals({"AAA": 101.0}, NOW_MS, hard_only=True)
    names = [n for n, _k in calls]
    assert "_emergency_exit_check" not in names
    assert "_zone_exit_check" not in names
    assert "_sell_warning_check" not in names
    floor_kwargs = [k for n, k in calls if n == "_protective_floor_check"]
    assert floor_kwargs and all(k.get("hard_math_only") for k in floor_kwargs)
    assert kv["sm_flow:pos:VIVA-VSM-F121212"]["status"] == "OPEN"
    # full pass DOES run the soft block on the same picture
    calls.clear()
    worker._check_open_signals({"AAA": 101.0}, NOW_MS)
    assert calls, "soft block must run on the scan cadence"


def test_monitor_step_uses_fresh_uncached_tape_and_hits_stop(monkeypatch):
    import data.ourbit as ob
    seen = {}

    def fake_tickers(use_cache=True):
        seen["use_cache"] = use_cache
        return [{"symbol": "AAAUSDT", "last_price": 94.0}]

    monkeypatch.setattr(ob, "get_ourbit_tickers", fake_tickers)
    kv = {}
    worker = _flow_worker(kv)
    _seed_open(kv, _open_state())
    sent = worker.monitor_step(now_ms=NOW_MS + 60_000)
    assert seen["use_cache"] is False       # never the 60s cache
    assert sent >= 1
    st = kv["sm_flow:pos:VIVA-VSM-F121212"]
    assert st["status"] == "CLOSED_SL"
    assert float(st["closed_exit_px"]) == pytest.approx(94.0)


def test_check_quarantines_code_symbol_mismatch():
    kv = {}
    worker = _flow_worker(kv)
    bad = _open_state(symbol="ZZZUSDT")   # base AAA, symbol ZZZUSDT
    _seed_open(kv, bad)
    worker._check_open_signals({"AAA": 90.0}, NOW_MS)   # would breach SL
    # quarantined: nothing sent, position untouched (still OPEN)
    assert worker.publisher.sent == []
    assert kv["sm_flow:pos:VIVA-VSM-F121212"]["status"] == "OPEN"


# ── zone law ─────────────────────────────────────────────────────────────

def _frame():
    import pandas as pd
    n = 40
    return pd.DataFrame({
        "timestamp": range(n),
        "open": [100.0] * n, "high": [101.0] * n,
        "low": [99.0] * n, "close": [100.0] * n,
        "volume": [1.0] * n, "turnover": [1.0] * n,
    })


def _patch_zones(monkeypatch, zones):
    import analysis.render_kit as rk
    monkeypatch.setattr(rk, "detect_zones",
                        lambda df, direction, **k: list(zones))


def test_zone_verdict_into_and_close_opposition(monkeypatch):
    from smart_money.vsm_albrox import _zone_verdict
    _patch_zones(monkeypatch, [
        {"kind": "SUPPLY", "bias": "SUPPLY", "bottom": 99.0, "top": 101.5},
        {"kind": "DEMAND", "bias": "DEMAND", "bottom": 90.0, "top": 94.0},
    ])
    veto, _info = _zone_verdict(_frame(), "LONG", 100.0, 5.0,
                                trend_state="UP")
    assert veto == "ZONE_INTO_OPPOSITION"

    _patch_zones(monkeypatch, [
        {"kind": "IFVG", "bias": "SUPPLY", "bottom": 100.5, "top": 103.0},
        {"kind": "OB", "bias": "DEMAND", "bottom": 90.0, "top": 94.0},
    ])
    veto, _info = _zone_verdict(_frame(), "LONG", 100.0, 5.0,
                                trend_state="UP")
    assert veto == "ZONE_TOO_CLOSE_OPPOSITION"


def test_zone_verdict_no_support_only_in_range(monkeypatch):
    from smart_money.vsm_albrox import _zone_verdict
    _patch_zones(monkeypatch, [
        {"kind": "SUPPLY", "bias": "SUPPLY", "bottom": 110.0, "top": 115.0},
        {"kind": "DEMAND", "bias": "DEMAND", "bottom": 80.0, "top": 84.0},
    ])
    veto, _ = _zone_verdict(_frame(), "LONG", 100.0, 5.0,
                            trend_state="RANGE")
    assert veto == "ZONE_NO_SUPPORT"
    # confirmed trend/breakout: far base is legitimate location
    veto, _ = _zone_verdict(_frame(), "LONG", 100.0, 5.0,
                            trend_state="UP")
    assert veto == ""
    # support within 2R in range: legal
    _patch_zones(monkeypatch, [
        {"kind": "SUPPLY", "bias": "SUPPLY", "bottom": 110.0, "top": 115.0},
        {"kind": "FVG", "bias": "DEMAND", "bottom": 95.0, "top": 98.0},
    ])
    veto, _ = _zone_verdict(_frame(), "LONG", 100.0, 5.0,
                            trend_state="RANGE")
    assert veto == ""


# ── spot chart code stamp ────────────────────────────────────────────────

def test_spot_chart_renders_with_code_stamp():
    from smart_money.spot_hunter import render_spot_chart
    bars = [
        {"open": 100.0 + i, "high": 102.0 + i, "low": 99.0 + i,
         "close": 101.0 + i, "volume_quote": 1000.0}
        for i in range(12)
    ]
    png = render_spot_chart(
        bars, symbol="AAAUSDT", entry=105.0, sl=98.0,
        tps=[110.0, 115.0, 120.0], live_price=106.0,
        code="VIVA-VSMS-P121212")
    assert png and png[:8] == b"\x89PNG\r\n\x1a\n"
