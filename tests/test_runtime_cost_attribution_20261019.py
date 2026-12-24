"""Proof that cost telemetry measures the real runtime boundaries."""
from __future__ import annotations

import time
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


def _reset_cost_guard(monkeypatch):
    import runtime_cost_guard as guard

    guard._reset_for_tests()
    monkeypatch.setenv("RUNTIME_COST_GUARD_WINDOW_SECONDS", "300")
    # Avoid incidental alarms obscuring this attribution proof.
    monkeypatch.setenv("RUNTIME_COST_GUARD_KLINE_15M_MAX", "1000000")
    monkeypatch.setattr(guard.time, "process_time", lambda: 10.0)
    return guard


def test_exclusive_spans_and_events_produce_normalized_runtime_attribution(monkeypatch):
    guard = _reset_cost_guard(monkeypatch)
    warm = guard.observe_runtime_metrics(
        0, tape_cold_fetches=0, tape_evictions=0,
        quality_hold_count=0, now_mono=100.0)
    assert warm["status"] == "warming"

    with guard.cost_span("scheduler", lane="spot", operation="cycle"):
        time.sleep(0.003)
        with guard.cost_span("detector", lane="spot_full", operation="scan"):
            sum(i * i for i in range(5000))
    guard.record_cost_event(
        "retry", lane="bybit_spot", operation="http_429",
        count=1, retries=1, units=2)

    monkeypatch.setattr(guard.time, "process_time", lambda: 10.25)
    sample = guard.observe_runtime_metrics(
        10, tape_cold_fetches=2, tape_evictions=0,
        quality_hold_count=0, now_mono=400.0)

    assert sample["sample_complete"] is True
    assert sample["process_cpu_delta"] == pytest.approx(0.25)
    for category in ("scheduler", "network_fetch", "detector", "renderer",
                     "retry", "db_kv", "background_loop"):
        assert category in sample["cost_attribution_15m"]
    assert sample["cost_attribution_15m"]["scheduler"]["calls"] == 3.0
    assert sample["cost_attribution_15m"]["detector"]["calls"] == 3.0
    assert sample["cost_attribution_15m"]["retry"]["retries"] == 3.0
    assert sample["cost_attribution_lanes_15m"]["detector:spot_full"]["calls"] == 3.0
    assert sample["cost_unattributed_cpu_seconds"] >= 0.0


def test_fetcher_network_wrapper_attributes_real_bybit_call(monkeypatch):
    import data.fetcher as fetcher
    import runtime_cost_guard as guard

    guard._reset_for_tests()
    monkeypatch.setattr(fetcher, "_request_impl", lambda *a, **k: {"retCode": 0})
    assert fetcher._request("/v5/market/kline", {
        "category": "spot", "symbol": "BTCUSDT"}) == {"retCode": 0}
    snap = guard.runtime_attribution_snapshot()
    row = snap["lanes"]["network_fetch:bybit_spot"]
    assert row["calls"] == 1.0 and row["wall_seconds"] >= 0.0


def test_candidate_store_transaction_wrapper_attributes_real_db_boundary(monkeypatch, tmp_path):
    from database import candidate_store
    import runtime_cost_guard as guard

    guard._reset_for_tests()
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(candidate_store, "_db_path", lambda: str(tmp_path / "cost.db"))
    with candidate_store._connection() as conn:
        assert conn.execute("SELECT 1").fetchone()[0] == 1
    row = guard.runtime_attribution_snapshot()["lanes"]["db_kv:sqlite"]
    assert row["calls"] == 1.0 and row["wall_seconds"] >= 0.0


def test_production_wiring_has_all_required_cost_boundaries():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    fetcher = (ROOT / "data" / "fetcher.py").read_text(encoding="utf-8")
    ourbit = (ROOT / "data" / "ourbit.py").read_text(encoding="utf-8")
    store = (ROOT / "database" / "candidate_store.py").read_text(encoding="utf-8")
    messages = (ROOT / "bot" / "messages_v7.py").read_text(encoding="utf-8")

    assert 'cost_span("scheduler"' in main
    assert 'cost_span("background_loop"' in main
    assert 'cost_span("detector"' in main
    assert 'cost_span("network_fetch", lane=f"bybit_{category}"' in fetcher
    assert 'cost_span("network_fetch", lane="ourbit"' in ourbit
    assert 'cost_span("db_kv"' in store
    assert 'cost_span("renderer"' in messages
    assert 'cost_span("network_fetch", lane="telegram"' in messages
    assert 'record_cost_event(\n                    "retry"' in messages
