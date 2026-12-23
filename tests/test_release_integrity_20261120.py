"""Regression contract for the 2026-11-20 production audit repair."""
from __future__ import annotations

import threading
from datetime import datetime, timezone

import pandas as pd
import pytest


def _candidate(signal_id="REL-1", *, tf="30m", sl=96.0, metadata=None):
    from analysis.models import SignalCandidate

    now = datetime.now(timezone.utc).isoformat()
    return SignalCandidate(
        signal_id=signal_id, symbol="BTCUSDT", style="DAYTRADE",
        setup_code="PINVAL", setup_name="PINVAL", strategy_fa="PINVAL",
        direction="LONG", score=10, status="APPROACHING",
        entry_zone_bottom=99.0, entry_zone_top=100.0,
        planned_entry=100.0, sl=sl, tp1=104.0, tp2=112.0,
        rr_tp1=1.0, rr_tp2=3.0, bias="BULLISH",
        trigger_timeframe=tf, mandatory_gates={"zone": True},
        created_at=now, confirmed_at=now, metadata=dict(metadata or {}),
    )


def _frame(n=10, *, start="2026-11-20T00:00:00Z", freq="30min"):
    ts = pd.date_range(start, periods=n, freq=freq)
    return pd.DataFrame({
        "timestamp": ts,
        "open": [100.0] * n,
        "high": [101.0] * n,
        "low": [99.0] * n,
        "close": [100.0 + i / 100 for i in range(n)],
        "volume": [1000.0] * n,
    })


def test_deep_lanes_have_independent_singleflight_slots():
    import main

    discovery_release = threading.Event()
    spot_release = threading.Event()
    discovery_started = threading.Event()
    spot_started = threading.Event()
    dslot, sslot = [None], [None]

    def discovery():
        discovery_started.set()
        discovery_release.wait(2)

    def spot():
        spot_started.set()
        spot_release.wait(2)

    first_d = main._start_singleflight(dslot, "test-discovery", discovery)
    first_s = main._start_singleflight(sslot, "test-spot", spot)
    assert discovery_started.wait(1) and spot_started.wait(1)
    assert first_d is not None and first_s is not None and first_d is not first_s
    assert main._start_singleflight(dslot, "duplicate-discovery", discovery) is None
    assert main._start_singleflight(sslot, "duplicate-spot", spot) is None
    discovery_release.set(); spot_release.set()
    first_d.join(2); first_s.join(2)


def test_scheduler_never_runs_startup_discovery_or_retention_inline():
    source = open("main.py", encoding="utf-8").read()
    main_body = source.split("def main()", 1)[1]
    assert '_launch_discovery("startup")' in main_body
    assert "if SETTINGS.run_scan_on_start:\n        run_discovery_scan()" not in main_body
    assert "_start_singleflight(_SPOT_THREAD" in main_body
    assert "_start_singleflight(\n                    _TELEGRAM_RETENTION_THREAD" in main_body
    assert "_start_singleflight(\n                    _DATA_RETENTION_THREAD" in main_body
    assert "purge_stale_unconfirmed_posts" not in main_body
    assert "run_retention(" not in main_body


def test_spot_universe_does_not_wait_for_deep_discovery_lock(monkeypatch):
    import data.ourbit as ourbit
    import data.universe as universe

    rows = [
        {"symbol": "BTCUSDT", "last_price": 100.0, "turnover24h": 1000.0},
        {"symbol": "XAUUSDT", "last_price": 100.0, "turnover24h": 900.0},
        {"symbol": "SILVERUSDT", "last_price": 100.0, "turnover24h": 800.0},
        {"symbol": "BRENTOILUSDT", "last_price": 100.0, "turnover24h": 700.0},
    ]
    details = {
        "BTCUSDT": {"symbol": "BTC_USDT", "baseCoin": "BTC", "quoteCoin": "USDT"},
        "XAUUSDT": {"symbol": "XAU_USDT", "baseCoin": "XAU", "quoteCoin": "USDT",
                    "conceptPlate": ["ob_trade_zone_metals"]},
        "SILVERUSDT": {"symbol": "SILVER_USDT", "baseCoin": "SILVER", "quoteCoin": "USDT",
                       "conceptPlate": ["ob_trade_zone_metals"]},
        "BRENTOILUSDT": {"symbol": "BRENTOIL_USDT", "baseCoin": "BRENTOIL", "quoteCoin": "USDT",
                         "conceptPlate": ["ob_trade_zone_energy"]},
    }
    monkeypatch.setattr(ourbit, "get_ourbit_tickers", lambda use_cache=True: rows)
    monkeypatch.setattr(ourbit, "get_contract_details", lambda force=False: details)
    monkeypatch.setattr(ourbit, "get_ourbit_hot_contracts",
                        lambda limit=100, use_cache=True: [])

    result = {}
    universe.UNIVERSE._lock.acquire()
    try:
        worker = threading.Thread(
            target=lambda: result.setdefault(
                "value", universe.current_ourbit_composition(4)), daemon=True)
        worker.start()
        worker.join(0.5)
        assert not worker.is_alive(), "Spot composition blocked on discovery lock"
    finally:
        universe.UNIVERSE._lock.release()
    symbols, metrics = result["value"]
    assert symbols == ["BTCUSDT", "XAUUSDT", "SILVERUSDT", "BRENTOILUSDT"]
    assert [metrics[s]["asset_class"] for s in symbols] == [
        "CRYPTO", "METAL", "METAL", "COMMODITY"]

    source = open("main.py", encoding="utf-8").read()
    spot_body = source.split("def run_spot_scan()", 1)[1].split("\ndef ", 1)[0]
    # The active lane owns an exact-100 Bybit Spot composition. The legacy
    # Ourbit composition remains testable above but is no longer the Spot route.
    assert "current_spot_composition(SPOT_SYMBOL_LIMIT)" in spot_body
    assert "current_ourbit_composition" not in spot_body
    assert 'category="spot"' in spot_body
    assert "UNIVERSE.get()" not in spot_body


def test_spot_receipts_commit_per_successful_symbol():
    import main

    calls = []

    class Marker:
        @staticmethod
        def spot_tf_mark(symbol, _bundle, timeframes):
            calls.append(("tf", symbol, tuple(timeframes)))

        @staticmethod
        def spot_unchanged_mark(symbol, _bundle):
            calls.append(("aggregate", symbol))

    batch = [("BTCUSDT", object(), ("4h",), Marker),
             ("ETHUSDT", object(), ("1d",), Marker)]
    result = main._commit_spot_receipts(batch, {"ETHUSDT"})
    assert result == {"marked": 1, "deferred": 1, "mark_errors": 0}
    assert calls == [("tf", "BTCUSDT", ("4h",)), ("aggregate", "BTCUSDT")]
    calls.clear()
    result = main._commit_spot_receipts(batch, set(), global_failure=True)
    assert result == {"marked": 0, "deferred": 2, "mark_errors": 0}
    assert calls == []


def test_spot_failure_receipt_preserves_exact_identity_reason_and_resolution(monkeypatch):
    import main
    from database import bot_kv

    stored = {}
    monkeypatch.setattr(bot_kv, "get_json",
                        lambda key, default=None: stored.get(key, default))
    monkeypatch.setattr(bot_kv, "set_json",
                        lambda key, value: not stored.__setitem__(key, value))

    assert main._spot_failure_receipt(
        "pieverseusdt", "3d", stage="break_watch",
        reason="CHART_MISSING", geometry_id="789940b498799179",
        public_code="VIVA-SPOT-Y954601", detail="renderer returned None")
    key = ("spot_failure|PIEVERSEUSDT|3D|LIVE|BREAK_WATCH|"
           "789940B498799179")
    assert stored[key]["status"] == "OPEN"
    assert stored[key]["reason"] == "CHART_MISSING"
    assert stored[key]["geometry_id"] == "789940b498799179"
    assert stored[key]["public_code"] == "VIVA-SPOT-Y954601"
    assert stored[key]["attempt_count"] == 1

    assert main._spot_failure_receipt(
        "PIEVERSEUSDT", "3D", stage="BREAK_WATCH",
        reason="SEND_FAILED", geometry_id="789940b498799179")
    assert stored[key]["attempt_count"] == 2
    assert stored[key]["first_at"]
    assert stored[key]["reason"] == "SEND_FAILED"

    assert main._spot_failure_resolve(
        "PIEVERSEUSDT", "3D", stage="BREAK_WATCH",
        geometry_id="789940b498799179", resolution="PUBLISHED:12560")
    assert stored[key]["status"] == "RESOLVED"
    assert stored[key]["resolution"] == "PUBLISHED:12560"


def test_spot_quality_gate_runs_before_artifact_reservation():
    source = open("main.py", encoding="utf-8").read()
    spot_body = source.split("def run_spot_scan()", 1)[1].split("\ndef ", 1)[0]
    confirm_gate = spot_body.index('_spot_score_decision(cand, stage="confirmation_announce")')
    confirmation_snapshot = spot_body.index(
        'confirm_frame = _spot_atomic_chart_frame(')
    confirmation_render = spot_body.index(
        'cand, "confirmation", confirm_frame, confirmed=True')
    alert_gate = spot_body.index(
        '_alert_score_decision(\n                        candidate, stage="spot_watch")')
    alert_publish = spot_body.index(
        '_spot_publish_domino_alert_stage(\n                        aitem, bundles, stage_name)')
    assert confirm_gate < confirmation_snapshot < confirmation_render
    assert alert_gate < alert_publish


def test_spot_aggregate_receipt_is_explicit_two_phase(monkeypatch):
    from analysis import tiered_scan as T

    store = {}

    class KV:
        @staticmethod
        def get_json(key, default=None):
            return store.get(key, default)

        @staticmethod
        def set_json(key, value):
            store[key] = value
            return True

    class Bundle:
        def get(self, _tf):
            return pd.DataFrame({"timestamp": [pd.Timestamp("2026-11-20T00:00:00Z")]})

    monkeypatch.setattr(T, "_kv", lambda: KV)
    bundle = Bundle()
    assert T.spot_unchanged_skip("BTCUSDT", bundle) is False
    assert store == {}  # checking cannot acknowledge work
    assert T.spot_unchanged_mark("BTCUSDT", bundle) is True
    assert T.spot_unchanged_skip("BTCUSDT", bundle) is True


def test_stage_frame_is_closed_and_persisted_across_restart():
    from bot import stage_artifacts as A

    now = pd.Timestamp("2026-11-20T02:45:00Z")
    frame = _frame(6, start="2026-11-20T00:00:00Z", freq="30min")
    closed = A.closed_stage_frame(frame, "30m", now=now)
    # 02:30 bucket is still forming at 02:45; 02:00 is the final closed row.
    assert pd.Timestamp(closed["timestamp"].iloc[-1]) == pd.Timestamp("2026-11-20T02:00:00Z")

    store = {}
    get = lambda key, default=None: store.get(key, default)
    set_ = lambda key, value: store.__setitem__(key, value)
    renders = []

    def renderer(frozen):
        renders.append(frozen.copy())
        return ("png|" + A._frame_hash(frozen)).encode()

    A.clear_memory_cache()
    png, _, record = A.render_once(
        "PERSISTED-CLOSED", "tp1", closed, renderer,
        chart_tf="30m", evidence={"hit": 1}, kv_get=get, kv_set=set_)
    assert record.get("frame_snapshot_gzip")
    A.clear_memory_cache()
    changed = closed.copy()
    changed.loc[changed.index[-1], "close"] += 900.0
    png2, _, _ = A.render_once(
        "PERSISTED-CLOSED", "tp1", changed, renderer,
        chart_tf="30m", evidence={"hit": 1}, kv_get=get, kv_set=set_)
    assert png2 == png
    assert len(renders) == 2
    assert float(renders[-1]["close"].iloc[-1]) != float(changed["close"].iloc[-1])


def test_unrendered_legacy_artifact_can_recover_to_final_closed_identity():
    from bot import stage_artifacts as A

    store = {}
    get = lambda key, default=None: store.get(key, default)
    set_ = lambda key, value: store.__setitem__(key, value)
    frame = _frame(4)
    key = A.artifact_key("LEGACY-RESERVED", "tp1")
    store[key] = {
        "signal_id": "LEGACY-RESERVED", "stage": "tp1", "status": "RESERVED",
        "frame_last_ts": pd.Timestamp(frame["timestamp"].iloc[-1]).isoformat(),
        "frame_sha256": "forming-hash", "evidence_sha256": "old-plan-hash",
    }
    A.clear_memory_cache()
    png, _, record = A.render_once(
        "LEGACY-RESERVED", "tp1", frame, lambda _f: b"recovered",
        chart_tf="30m", evidence={"canonical": True}, kv_get=get, kv_set=set_)
    assert png == b"recovered"
    assert record["status"] == "RENDERED"
    assert record["recovery_reason"] == "UNRENDERED_LEGACY_RESERVATION"
    assert record.get("frame_snapshot_gzip")


def test_undelivered_legacy_render_can_recover_once():
    from bot import stage_artifacts as A

    store = {}
    get = lambda key, default=None: store.get(key, default)
    set_ = lambda key, value: store.__setitem__(key, value)
    frame = _frame(4)
    key = A.artifact_key("LEGACY-RENDERED", "spot_s1")
    store[key] = {
        "signal_id": "LEGACY-RENDERED", "stage": "spot_s1",
        "status": "RENDERED", "sha256": "old-undelivered-png",
        "frame_last_ts": pd.Timestamp(frame["timestamp"].iloc[-1]).isoformat(),
        "frame_sha256": "forming-frame", "evidence_sha256": "old-evidence",
        "deliveries": {},
    }
    A.clear_memory_cache()
    png, _, record = A.render_once(
        "LEGACY-RENDERED", "spot_s1", frame, lambda _f: b"final-closed-png",
        chart_tf="30m", evidence={"final": True}, kv_get=get, kv_set=set_)
    assert png == b"final-closed-png"
    assert record["status"] == "RENDERED"
    assert record["recovery_reason"] == "UNDELIVERED_LEGACY_RENDER"
    assert record["recovery_previous_png_sha256"] == "old-undelivered-png"
    assert record.get("frame_snapshot_gzip")


def test_stage_renderer_disables_network_live_candle(monkeypatch):
    import bot.messages_v7 as M
    from bot import stage_artifacts as A

    captured = {}

    def render_once(_sid, _stage, frame, renderer, **_kwargs):
        captured["frame"] = frame.copy()
        return renderer(frame), "", {}

    def generate(_frame, _candidate, **kwargs):
        captured.update(kwargs)
        return b"png"

    monkeypatch.setattr(A, "render_once", render_once)
    monkeypatch.setattr(M, "generate_chart", generate)
    cand = _candidate(metadata={"chart_view_tf": "30m"})
    chart, _ = M._stage_chart(cand, "confirmation", _frame(4), confirmed=True)
    assert chart == b"png"
    assert captured["immutable_frame"] is True


def test_confirmation_plan_repairs_empty_snapshot_ladder():
    from analysis.quality_engine import (apply_confirmed_snapshot,
                                         freeze_confirmed_snapshot)

    cand = _candidate(metadata={"confirmed_snapshot": {
        "entry": 100.0, "sl": 96.0, "tp1": 104.0, "tp2": 112.0,
        "targets": [], "weights": [], "direction": "LONG",
        "setup_code": "PINVAL", "trigger_timeframe": "30m",
    }})
    snap = freeze_confirmed_snapshot(cand)
    assert len(snap["targets"]) == 3
    assert snap["weights"] == [60.0, 20.0, 20.0]
    cand.metadata["target_ladder"] = {"targets": [999.0], "weights": [100.0]}
    assert apply_confirmed_snapshot(cand) is True
    assert cand.metadata["target_ladder"]["targets"] == snap["targets"]


def test_final_stop_guard_is_non_mutating_and_respects_detector_ownership():
    from bot.messages_v7 import _final_stop_guard

    cand = _candidate(tf="30m", sl=90.0)
    out = _final_stop_guard(cand)
    assert cand.sl == 90.0
    assert out.sl == pytest.approx(97.75)
    owned = _candidate("REL-OWNED", tf="30m", sl=95.0, metadata={
        "stop_owner": "PINVAL_DETECTOR",
        "stop_owner_policy": "PIN_EXTREME_SWING",
        "stop_owner_locked": True,
        "detector_stop": 95.0,
        "detector_stop_entry": 100.0,
    })
    owned_out = _final_stop_guard(owned)
    assert owned_out.sl == 95.0 and owned.sl == 95.0

    # Exact production defect: caption-only rendering must not slide this
    # frozen SKHYNIX detector stop from 812.05196 to 813.45595.
    sk = _candidate("SKHYNIX-STOP", tf="15m", sl=812.05196, metadata={
        "stop_owner": "PINVAL_DETECTOR",
        "stop_owner_policy": "PIN_EXTREME_SWING",
        "stop_owner_locked": True,
        "detector_stop": 812.05196,
        "detector_stop_entry": 830.0570918367347,
    })
    sk.planned_entry = 830.0570918367347
    sk_out = _final_stop_guard(sk)
    assert sk.sl == pytest.approx(812.05196)
    assert sk_out.sl == pytest.approx(812.05196)
    assert sk_out.sl != pytest.approx(813.45595)


def test_incomplete_snapshot_uses_authoritative_event_ladder(monkeypatch):
    import database.candidate_store as store
    from bot.messages_v7 import _event_chart_candidate

    cand = _candidate("PAXG-LADDER", tf="15m", sl=3585.0,
                      metadata={
                          "confirmed_snapshot": {
                              "entry": 3568.4, "sl": 3585.0,
                              "targets": [], "weights": [],
                              "direction": "SHORT",
                          },
                          "target_ladder": {"targets": [999.0],
                                            "weights": [100.0]},
                      })
    cand.direction = "SHORT"
    cand.planned_entry = 3568.4
    cand.tp1, cand.tp2 = 3527.3077333, 3445.1232
    monkeypatch.setattr(store, "get_candidate", lambda _sid: cand)
    expected = [3527.3077333, 3486.2154667, 3445.1232]
    event_cand = _event_chart_candidate({
        "signal_id": cand.signal_id, "symbol": "PAXGUSDT",
        "direction": "SHORT", "entry": 3568.4, "original_sl": 3585.0,
        "targets": expected, "trigger_timeframe": "15m", "event": "TP1",
    })
    ladder = event_cand.metadata["target_ladder"]
    assert ladder["targets"] == expected
    assert ladder["weights"] == [60.0, 20.0, 20.0]
    assert event_cand.tp1 == expected[0] and event_cand.tp2 == expected[-1]


def test_ready_snapshot_wins_over_later_tohom_entry_before_persistence():
    """Exact XAUT/T320016 split-brain regression from 2026-11-20 01:30 UTC."""
    from analysis.quality_engine import canonicalize_confirmation_plan

    old_targets = [3542.972, 3495.094, 3447.216]
    cand = _candidate("XAUT-T320016", tf="30m", sl=3671.644125,
                      metadata={
                          "entry_source": "TOHOM_SUB_CLOSE",
                          "tohom_confirm_close": 3572.48,
                          "target_ladder": {
                              "targets": old_targets,
                              "weights": [60.0, 20.0, 20.0],
                          },
                          "confirmed_snapshot": {
                              "entry": 3590.85, "sl": 3671.644125,
                              "tp1": old_targets[0], "tp2": old_targets[-1],
                              "targets": old_targets,
                              "weights": [60.0, 20.0, 20.0],
                              "direction": "SHORT", "setup_code": "TECHCLASSIC",
                              "trigger_timeframe": "30m",
                              "frozen_at": "2026-11-20T01:04:31+00:00",
                          },
                      })
    cand.symbol = "XAUTUSDT"
    cand.setup_code = "TECHCLASSIC"
    cand.direction = "SHORT"
    cand.bias = "BEARISH"
    # This is the transient write performed by the TOHOM confirmation lane.
    cand.planned_entry = 3572.48
    cand.tp1, cand.tp2 = old_targets[0], old_targets[-1]

    ladder = canonicalize_confirmation_plan(cand)
    assert cand.planned_entry == pytest.approx(3590.85)
    assert cand.sl == pytest.approx(3671.644125)
    assert ladder["targets"] == pytest.approx(old_targets)
    assert cand.metadata["confirmed_snapshot"]["entry"] == pytest.approx(3590.85)


def test_confirmed_replies_to_latest_preconfirmation_anchor():
    from bot.messages_v7 import _latest_preconfirmation_anchor

    cand = _candidate(metadata={"stage_b_text_mid": 126578,
                                "approaching_message_id": 126600})
    chain = {"ready": 126578, "approach": 126600, "slot": 126500}
    assert _latest_preconfirmation_anchor(cand, chain) == 126600


def test_ourbit_composition_is_97_crypto_plus_three_macro_seats():
    from data.universe import compose_ourbit_priority

    rows = []
    details = {}
    # Tokenized stocks are deliberately more liquid than every crypto.
    for rank, symbol in enumerate(("NVDAUSDT", "QQQUSDT", "SKHYNIXUSDT"), start=1):
        rows.append({"symbol": symbol, "ourbit_rank": rank, "last_price": 10,
                     "turnover24h": 10**12 - rank})
        details[symbol] = {"symbol": symbol, "baseCoin": symbol[:-4],
                           "quoteCoin": "USDT", "conceptPlate": ["ob_trade_zone_stock"]}
    for i in range(110):
        symbol = f"C{i:03d}USDT"
        rows.append({"symbol": symbol, "ourbit_rank": i + 4, "last_price": 10,
                     "turnover24h": 10**9 - i})
        details[symbol] = {"symbol": symbol, "baseCoin": f"C{i:03d}",
                           "quoteCoin": "USDT"}
    macros = {
        "XAUUSDT": ("XAU", ["ob_trade_zone_metals"]),
        "SILVERUSDT": ("SILVER", ["ob_trade_zone_metals"]),
        "BRENTOILUSDT": ("BRENTOIL", ["ob_trade_zone_energy"]),
    }
    for symbol, (base, plate) in macros.items():
        rows.append({"symbol": symbol, "ourbit_rank": len(rows) + 1,
                     "last_price": 10, "turnover24h": 1})
        details[symbol] = {"symbol": symbol, "baseCoin": base,
                           "quoteCoin": "USDT", "conceptPlate": plate}

    native_bases = {f"C{i:03d}" for i in range(110)}
    selected = compose_ourbit_priority(
        rows, details, 100, native_crypto_bases=native_bases)
    roles = [item["universe_role"] for item in selected]
    assert len(selected) == 100
    assert roles.count("CRYPTO") == 97
    assert roles.count("GOLD") == roles.count("SILVER") == roles.count("OIL") == 1
    assert not {"NVDAUSDT", "QQQUSDT", "SKHYNIXUSDT"}.intersection(
        item["symbol"] for item in selected)
