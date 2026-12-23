from __future__ import annotations

import inspect

import pandas as pd


def _frame(stamp: str):
    return pd.DataFrame({
        "timestamp": [pd.Timestamp(stamp)],
        "open": [1.0], "high": [1.0], "low": [1.0],
        "close": [1.0], "volume": [1.0],
    })


def test_expected_closed_stamps_match_direct_and_aggregate_buckets():
    from analysis.tiered_scan import expected_closed_bar_stamp

    now = pd.Timestamp("2026-12-07 14:39:30+00:00")
    assert expected_closed_bar_stamp("15m", now) == "2026-12-07 14:15:00"
    assert expected_closed_bar_stamp("4h", now) == "2026-12-07 08:00:00"
    assert expected_closed_bar_stamp("1d", now) == "2026-12-06 00:00:00"
    assert expected_closed_bar_stamp("3d", now) == "2026-12-03 00:00:00"
    assert expected_closed_bar_stamp("1w", now) == "2026-11-30 00:00:00"


def test_spot_preflight_skips_current_receipts_and_expands_confirm_frames(monkeypatch):
    from analysis import tiered_scan as tier

    now = pd.Timestamp("2026-12-07 14:39:30+00:00")
    receipts = {
        f"spot_tf_bar:BTCUSDT|{tf}": tier.expected_closed_bar_stamp(tf, now)
        for tf in tier.SPOT_GATE_TFS
    }

    class KV:
        @staticmethod
        def get_json(key, default=None):
            return receipts.get(key, default)

    monkeypatch.setattr(tier, "_kv", lambda: KV)
    assert tier.spot_due_tfs_preflight("BTCUSDT", now=now) == []

    # A pinned 4h shape also makes the daily shape due because 4h is its
    # confirmation frame; only those two frames are fetched.
    due = tier.spot_due_tfs_preflight("BTCUSDT", pinned=("4h",), now=now)
    assert due == ["4h", "1d"]
    assert tier.spot_fetch_tfs(due) == ("4h", "1d")

    # A new daily close wakes both long-frame shapes; their deep history is
    # fetched once from the shared daily anchor.
    receipts["spot_tf_bar:BTCUSDT|1d"] = "2026-12-05 00:00:00"
    due = tier.spot_due_tfs_preflight("BTCUSDT", now=now)
    assert due == ["1d", "3d", "1w"]
    assert tier.spot_fetch_tfs(due) == ("1d", "3d", "1w")


def test_discovery_preflight_commits_only_processed_actual_bars():
    import main
    from data.fetcher import MarketBundle
    from analysis.tiered_scan import expected_closed_bar_stamp

    main._LAST_CLOSED_STAMPS.clear()
    main._LAST_FULL_SCAN_AT.clear()
    now = pd.Timestamp("2026-12-07 14:39:30+00:00")
    assert main._discovery_due_tfs("BTCUSDT", now=now) == \
        list(main._DISCOVERY_TRIGGER_TFS)

    frames = {
        tf: _frame(expected_closed_bar_stamp(tf, now))
        for tf in main._DISCOVERY_TRIGGER_TFS
    }
    bundle = MarketBundle("BTCUSDT", frames=frames)
    main._discovery_mark_processed(
        "BTCUSDT", bundle, main._DISCOVERY_TRIGGER_TFS)
    assert main._discovery_due_tfs("BTCUSDT", now=now) == []

    later = pd.Timestamp("2026-12-07 14:46:00+00:00")
    assert main._discovery_due_tfs("BTCUSDT", now=later) == ["15m"]
    # Provider lag: the old actual 15m bar is not acknowledged.
    assert main._discovery_actual_due_tfs(
        "BTCUSDT", bundle, ("15m",)) == []
    bundle.frames["15m"] = _frame(expected_closed_bar_stamp("15m", later))
    assert main._discovery_actual_due_tfs(
        "BTCUSDT", bundle, ("15m",)) == ["15m"]


def test_discovery_open_chain_is_never_removed_by_prefetch_receipts():
    import main
    from data.fetcher import MarketBundle
    from analysis.tiered_scan import expected_closed_bar_stamp

    main._LAST_CLOSED_STAMPS.clear()
    main._LAST_FULL_SCAN_AT.clear()
    now = pd.Timestamp("2026-12-07 14:39:30+00:00")
    frames = {
        tf: _frame(expected_closed_bar_stamp(tf, now))
        for tf in main._DISCOVERY_TRIGGER_TFS
    }
    bundle = MarketBundle("BTCUSDT", frames=frames)
    main._discovery_mark_processed(
        "BTCUSDT", bundle, main._DISCOVERY_TRIGGER_TFS)

    # Closed stamps are identical, but the active chain retains the exact old
    # fail-open scan contract both before and after the provider fetch.
    planned = main._discovery_due_tfs("BTCUSDT", now=now, force=True)
    assert planned == list(main._DISCOVERY_TRIGGER_TFS)
    actual = main._discovery_actual_due_tfs(
        "BTCUSDT", bundle, planned, force=True)
    assert actual == list(main._DISCOVERY_TRIGGER_TFS)


def test_discovery_detector_bundle_contains_only_due_profiles_and_dependencies():
    import main

    assert main._discovery_detection_tfs(("15m",)) == \
        ("4h", "1h", "15m", "5m")
    assert main._discovery_detection_tfs(("30m",)) == \
        ("2h", "1h", "30m", "15m")
    assert main._discovery_detection_tfs(("2h",)) == \
        ("1d", "4h", "2h", "30m")


def test_swing_engine_runs_only_newly_closed_trigger_profile(monkeypatch):
    from analysis import quality_engine as quality
    from data.fetcher import MarketBundle

    seen = []
    import analysis.setups_v7 as setups

    def fake_scan(_bundle, style):
        seen.append((style, setups.PROFILE_OVERRIDE.get("SWING")))
        return []

    # Access the imported module directly; the detector call itself is mocked.
    monkeypatch.setattr(quality, "scan_setups", fake_scan)
    quality.SwingEngine().scan(
        MarketBundle("BTCUSDT", frames={}), trigger_tfs=("2h",))
    assert seen == [("SWING", ("1d", "4h", "2h"))]
    assert not setups.PROFILE_OVERRIDE


def test_prefetch_gates_are_textually_before_heavy_bundle_construction():
    import main

    discovery = inspect.getsource(main.run_discovery_scan)
    assert discovery.index("_discovery_due_tfs(symbol, force=_open_chain)") < \
        discovery.index("bundle = get_market_bundle(")
    spot = inspect.getsource(main.run_spot_scan)
    assert spot.index("spot_due_tfs_preflight(") < \
        spot.index("bundle = get_market_bundle(")


def test_ram_guard_clamps_stale_one_gib_thresholds_to_live_cap(monkeypatch):
    import main

    monkeypatch.setattr(main, "_memory_limit_mb", lambda: 715.2557)
    monkeypatch.setenv("RAM_GUARD_PRESSURE_MB", "700")
    monkeypatch.setenv("RAM_GUARD_TRIM_MB", "780")
    monkeypatch.setenv("RAM_GUARD_EMERGENCY_MB", "860")

    pressure = main._ram_guard_mb("RAM_GUARD_PRESSURE_MB", 700, 0.78)
    soft = main._ram_guard_mb("RAM_GUARD_TRIM_MB", 780, 0.84)
    emergency = main._ram_guard_mb("RAM_GUARD_EMERGENCY_MB", 860, 0.92)
    assert round(pressure, 1) == 557.9
    assert round(soft, 1) == 600.8
    assert round(emergency, 1) == 658.0
    assert pressure < soft < emergency < 715.2557
