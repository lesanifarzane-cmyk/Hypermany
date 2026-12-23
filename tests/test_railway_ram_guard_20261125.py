from __future__ import annotations

import inspect
import threading
import time

import pandas as pd

import main
from analysis.models import SignalCandidate
from database import candidate_store
from data import fetcher


def _candidate(signal_id: str, *, symbol: str = "BTCUSDT",
               status: str = "QUALITY_HOLD") -> SignalCandidate:
    return SignalCandidate(
        signal_id=signal_id,
        symbol=symbol,
        style="SWING",
        setup_code="PINVAL",
        setup_name="Pin",
        strategy_fa="Pin",
        direction="LONG",
        score=9,
        status=status,
        entry_zone_bottom=99.0,
        entry_zone_top=100.0,
        planned_entry=100.0,
        sl=98.0,
        tp1=103.0,
        tp2=105.0,
        rr_tp1=1.5,
        rr_tp2=2.5,
        bias="BULLISH",
        trigger_timeframe="15m",
        mandatory_gates={"geometry": True},
        metadata={"confirm_tf": "5m", "blob": "x" * 20_000},
    )


def test_candidate_fingerprint_is_fixed_size_digest_and_detects_change():
    candidate = _candidate("digest-1")
    first = main._candidate_persist_fingerprint(candidate)
    assert len(first) == 64
    assert first == main._candidate_persist_fingerprint(candidate)
    candidate.metadata["new_fact"] = 1
    assert main._candidate_persist_fingerprint(candidate) != first


def test_active_candidate_batches_expand_only_the_requested_chunk(monkeypatch):
    payloads = [_candidate(f"batch-{index}").to_json() for index in range(7)]
    monkeypatch.setattr(candidate_store, "_active_payload_snapshot", lambda: payloads)
    batches = list(candidate_store.iter_active_candidate_batches(3))
    assert [len(batch) for batch in batches] == [3, 3, 1]
    assert [item.signal_id for batch in batches for item in batch] == [
        f"batch-{index}" for index in range(7)
    ]


def test_lightweight_active_book_never_reads_geometry_payload(monkeypatch, tmp_path):
    monkeypatch.setenv("CANDIDATE_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CANDIDATE_DB_PATH", str(tmp_path / "candidates.db"))
    candidate_store._reset_active_cache()
    candidate_store.init_candidate_store()
    candidate = _candidate("book-1", symbol="ETHUSDT", status="APPROACHING")
    assert candidate_store.add_candidate(candidate)
    book = candidate_store.get_active_candidate_book()
    assert book == [{
        "signal_id": "book-1",
        "symbol": "ETHUSDT",
        "setup_code": "PINVAL",
        "status": "APPROACHING",
        "trigger_tf": "15m",
        "created_at": candidate.created_at,
    }]
    assert "payload" not in book[0]


def test_shared_monitor_frame_is_fetched_once_across_batches(monkeypatch):
    first = _candidate("frame-1")
    second = _candidate("frame-2")
    frame = pd.DataFrame({
        "timestamp": pd.date_range("2026-11-25", periods=30, freq="5min"),
        "open": [100.0] * 30,
        "high": [101.0] * 30,
        "low": [99.0] * 30,
        "close": [100.0] * 30,
        "volume": [1.0] * 30,
    })
    calls = []

    monkeypatch.setattr(main, "_tf_fetch_window", lambda _tf: True)
    monkeypatch.setattr(main, "_expected_closed_bar", lambda _tf: "")
    monkeypatch.setattr(main, "get_klines", lambda *args, **kwargs: calls.append(args) or frame)
    confirm_module = __import__(
        "analysis.confirm_r62", fromlist=["normalize_confirm_tf", "frame_is_fresh"])
    monkeypatch.setattr(confirm_module, "normalize_confirm_tf", lambda _candidate: None)
    monkeypatch.setattr(confirm_module, "frame_is_fresh", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        __import__("analysis.setups_v7", fromlist=["confirm_late_tf"]),
        "confirm_late_tf", lambda _tf: None)

    shared = {}
    main._candidate_market_frames([first], shared)
    main._candidate_market_frames([second], shared)
    # Score 9 is now publication-eligible, so the regular holder keeps both its
    # confirmation and trigger frames. The second batch reuses both identities.
    assert {args[1] for args in calls} == {"5m", "15m"}
    assert len(calls) == 2
    assert (second.signal_id, "5m") in main._SEEN_CLOSED
    assert (second.signal_id, "15m") in main._SEEN_CLOSED


def test_heavy_discovery_and_spot_bodies_are_process_serialized(monkeypatch):
    monkeypatch.setattr(main, "_release_transient_memory", lambda _lane: {})
    state = {"inside": 0, "peak": 0}
    state_lock = threading.Lock()
    start = threading.Barrier(3)

    def body():
        with state_lock:
            state["inside"] += 1
            state["peak"] = max(state["peak"], state["inside"])
        time.sleep(0.04)
        with state_lock:
            state["inside"] -= 1

    def worker(name):
        start.wait()
        main._run_heavy_lane(name, body)

    threads = [
        threading.Thread(target=worker, args=(name,))
        for name in ("discovery", "spot")
    ]
    for thread in threads:
        thread.start()
    start.wait()
    for thread in threads:
        thread.join(timeout=2)
    assert state["peak"] == 1
    scheduler_source = inspect.getsource(main.main)
    assert '_run_heavy_lane("discovery", run_discovery_scan)' in scheduler_source
    assert '_run_heavy_lane("spot", run_spot_scan)' in scheduler_source


def test_production_monitor_merges_bounded_batches(monkeypatch):
    batches = [[object()] * 2, [object()] * 3]
    monkeypatch.setattr(candidate_store, "iter_active_candidate_batches",
                        lambda _size: iter(batches))
    shared_ids = []

    def fake_monitor(batch, *, shared_frames):
        shared_ids.append(id(shared_frames))
        return {"active": len(batch), "approaching": 1,
                "confirmed": 0, "cancelled": 0,
                "rejects": {"WAIT": len(batch)}}

    monkeypatch.setattr(main, "monitor_candidates", fake_monitor)
    monkeypatch.setattr(main, "_release_if_memory_pressure", lambda _lane: False)
    result = main._monitor_candidates_batched()
    assert result["active"] == 5
    assert result["approaching"] == 2
    assert result["rejects"] == {"WAIT": 5}
    assert len(set(shared_ids)) == 1


def test_market_cache_trim_enforces_requested_resident_bounds():
    frame = pd.DataFrame({"timestamp": [pd.Timestamp("2026-11-25")], "close": [1.0]})
    fetcher.clear_market_cache()
    try:
        with fetcher._CACHE_LOCK:
            for index in range(8):
                fetcher._CACHE[("cache", index)] = (time.monotonic() + 60, frame.copy())
        with fetcher._TAPE_LOCK:
            for index in range(8):
                key = ("ourbit", f"S{index}USDT", "15m")
                fetcher._TAPE[key] = frame.copy()
                fetcher._TAPE_TOUCHED_AT[key] = float(index)
        result = fetcher.trim_market_cache(max_cache_entries=3, max_tapes=4)
        assert result["cache_left"] == 3
        assert result["tape_left"] == 4
        assert result["cache_removed"] == 5
        assert result["tape_removed"] == 4
    finally:
        fetcher.clear_market_cache()


def test_discovery_does_not_expand_heavy_candidate_payloads_for_slot_counts():
    source = inspect.getsource(main.run_discovery_scan)
    assert "get_active_candidates()" not in source
    assert source.count("get_active_candidate_book()") == 1
    assert "_scan_open_by_setup" in source
