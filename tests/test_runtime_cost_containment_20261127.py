"""Regression and cost-model proof for Railway runtime containment."""
from __future__ import annotations

import inspect
from datetime import datetime, timedelta, timezone

from analysis.models import SignalCandidate


def _candidate(signal_id: str, *, status: str = "QUALITY_HOLD",
               created_at: str | None = None, expires_at: str = "",
               metadata: dict | None = None) -> SignalCandidate:
    now = datetime.now(timezone.utc)
    return SignalCandidate(
        signal_id=signal_id,
        symbol=f"S{signal_id[-4:]}USDT",
        style="DAYTRADE",
        setup_code="ALBROX",
        setup_name="cost containment",
        strategy_fa="cost containment",
        direction="LONG",
        score=9,
        status=status,
        entry_zone_bottom=99.0,
        entry_zone_top=100.0,
        planned_entry=100.0,
        sl=98.0,
        tp1=103.0,
        tp2=106.0,
        rr_tp1=1.5,
        rr_tp2=3.0,
        bias="BULLISH",
        trigger_timeframe="15m",
        mandatory_gates={"geometry": True},
        market={"asset_class": "CRYPTO", "universe_role": "CRYPTO",
                "native_crypto": True,
                "eligibility_schema": "OURBIT_NATIVE_ROLE_V1",
                "eligibility_proof": "INDEPENDENT_CRYPTO_WHITELIST"},
        metadata=dict(metadata or {"atr": 1.0}),
        created_at=created_at or now.isoformat(timespec="seconds"),
        expires_at=expires_at,
    )


def test_candidate_iterator_filters_private_payloads_before_object_expansion(monkeypatch):
    from database import candidate_store as store

    qh = [_candidate(f"qh-{index:04d}").to_json() for index in range(8)]
    public = [
        _candidate(f"pub-{index:04d}", status="APPROACHING",
                   expires_at="2099-01-01T00:00:00+00:00").to_json()
        for index in range(3)
    ]
    monkeypatch.setattr(store, "_active_payload_snapshot", lambda: qh + public)

    decoded = []
    original = SignalCandidate.from_json

    def counted(payload):
        candidate = original(payload)
        decoded.append(candidate.signal_id)
        return candidate

    monkeypatch.setattr(SignalCandidate, "from_json", staticmethod(counted))
    batches = list(store.iter_active_candidate_batches(
        2, exclude_statuses={"QUALITY_HOLD"}))

    assert [len(batch) for batch in batches] == [2, 1]
    assert decoded == ["pub-0000", "pub-0001", "pub-0002"]


def test_marker_filter_expands_only_private_techclassic_golden_lane(monkeypatch):
    from analysis.setup_timeframes import (
        TECHCLASSIC_PRIVATE_MARKER, mark_techclassic_private_15m,
    )
    from database import candidate_store as store

    legacy = [_candidate(f"legacy-{index:04d}").to_json() for index in range(5)]
    private = _candidate("golden-0001")
    private.setup_code = "TECHCLASSIC"
    private.trigger_timeframe = "15m"
    assert mark_techclassic_private_15m(private) is True
    monkeypatch.setattr(
        store, "_active_payload_snapshot",
        lambda: legacy + [private.to_json()])

    batches = list(store.iter_active_candidate_batches(
        8, include_statuses={"QUALITY_HOLD"},
        include_metadata_markers={TECHCLASSIC_PRIVATE_MARKER}))
    assert [[item.signal_id for item in batch] for batch in batches] == [
        ["golden-0001"]]

    legacy_batches = list(store.iter_active_candidate_batches(
        8, include_statuses={"QUALITY_HOLD"},
        exclude_metadata_markers={TECHCLASSIC_PRIVATE_MARKER}))
    assert sum(len(batch) for batch in legacy_batches) == 5


def test_private_golden_hold_stays_fast_without_expanding_legacy_book(monkeypatch):
    import main
    from analysis.setup_timeframes import mark_techclassic_private_15m
    from database import candidate_store as store

    private = _candidate("golden-fast")
    private.setup_code = "TECHCLASSIC"
    private.trigger_timeframe = "15m"
    assert mark_techclassic_private_15m(private) is True
    legacy = [_candidate(f"legacy-{index:04d}").to_json() for index in range(4)]
    public = _candidate(
        "public-fast", status="APPROACHING",
        expires_at="2099-01-01T00:00:00+00:00").to_json()
    monkeypatch.setattr(
        store, "_active_payload_snapshot",
        lambda: legacy + [private.to_json(), public])
    monkeypatch.setattr(main, "_quality_hold_candle_sweep_due", lambda: False)
    monkeypatch.setattr(main, "_take_quality_hold_dirty_ids", lambda: set())
    monkeypatch.setattr(main, "_release_if_memory_pressure", lambda _lane: False)

    seen = []
    monkeypatch.setattr(
        main, "monitor_candidates",
        lambda batch, *, shared_frames: (
            seen.extend(item.signal_id for item in batch)
            or {"active": len(batch), "approaching": 0,
                "confirmed": 0, "cancelled": 0}))

    main._monitor_candidates_batched()
    main._monitor_candidates_batched()
    assert seen.count("golden-fast") == 2
    assert seen.count("public-fast") == 2
    assert not any(signal_id.startswith("legacy-") for signal_id in seen)


def test_fifteen_minute_cost_model_expands_private_book_once_not_every_tick(monkeypatch):
    """90 ten-second ticks: QH once, public chains on all 90 ticks."""
    import main
    from database import candidate_store as store

    private_count, public_count, ticks = 562, 73, 90
    payloads = [
        _candidate(f"qh-{index:04d}").to_json()
        for index in range(private_count)
    ] + [
        _candidate(f"pub-{index:04d}", status="APPROACHING",
                   expires_at="2099-01-01T00:00:00+00:00").to_json()
        for index in range(public_count)
    ]
    monkeypatch.setattr(store, "_active_payload_snapshot", lambda: payloads)
    monkeypatch.setattr(main, "_take_quality_hold_dirty_ids", lambda: set())
    monkeypatch.setattr(main, "_release_if_memory_pressure", lambda _lane: False)

    sweep_calls = {"n": 0}

    def sweep_due():
        sweep_calls["n"] += 1
        return sweep_calls["n"] == 1

    monkeypatch.setattr(main, "_quality_hold_candle_sweep_due", sweep_due)
    expanded = {"n": 0, "private": 0, "public": 0}

    def monitor(batch, *, shared_frames):
        expanded["n"] += len(batch)
        expanded["private"] += sum(c.status == "QUALITY_HOLD" for c in batch)
        expanded["public"] += sum(c.status != "QUALITY_HOLD" for c in batch)
        return {"active": len(batch), "approaching": 0,
                "confirmed": 0, "cancelled": 0}

    monkeypatch.setattr(main, "monitor_candidates", monitor)
    for _ in range(ticks):
        main._monitor_candidates_batched()

    legacy_expansions = ticks * (private_count + public_count)
    expected = private_count + ticks * public_count
    assert expanded == {
        "n": expected,
        "private": private_count,
        "public": ticks * public_count,
    }
    assert expected / legacy_expansions < 0.13  # >87% fewer candidate expansions


def test_scheduled_cycle_cannot_run_the_candidate_book_again(monkeypatch):
    import main
    from database import bot_kv

    def forbidden():
        raise AssertionError("scheduled lane must not own candidate monitoring")

    monkeypatch.setattr(main, "_monitor_candidates_batched", forbidden)
    monkeypatch.setattr(main, "monitor_confirmed_results", lambda: 2)
    monkeypatch.setattr(main, "_spot_urgent_recheck", lambda: 1)
    writes = []
    monkeypatch.setattr(bot_kv, "set_json",
                        lambda key, value: writes.append((key, value)) or True)
    monkeypatch.setattr(main, "_LATEST_CANDIDATE_MONITOR_STATS", {
        "active": 73, "approaching": 1, "confirmed": 0, "cancelled": 0,
    })

    result = main.run_monitor_cycle()

    assert result["trade_events"] == 2
    assert result["spot_published"] == 1
    assert result["candidate_snapshot"]["active"] == 73
    assert writes and writes[0][0] == "monitor_summary"
    assert "_monitor_candidates_batched()" not in inspect.getsource(
        main.run_monitor_cycle)


def test_terminal_publication_is_retired_before_market_work(monkeypatch):
    import main

    candidate = _candidate(
        "terminal-0001", status="APPROACHING",
        expires_at="2099-01-01T00:00:00+00:00",
        metadata={
            "technical_confirmation_complete": True,
            "confirmation_sent": False,
            "publication_pending": True,
            "publication_terminal": True,
            "publication_terminal_state": "QUARANTINED",
        },
    )
    writes, releases, market = [], [], []
    monkeypatch.setattr(main, "update_candidate",
                        lambda item: writes.append(item.status) or True)
    monkeypatch.setattr(main, "release_symbol_lock",
                        lambda symbol, signal_id: releases.append((symbol, signal_id)))
    monkeypatch.setattr(main, "_candidate_market_frames",
                        lambda *_a, **_k: market.append("frames") or {})
    monkeypatch.setattr(main, "_live_price_map",
                        lambda: market.append("prices") or {})

    stats = main.monitor_candidates([candidate])

    assert candidate.status == "PUBLICATION_FAILED"
    assert candidate.metadata["manual_publication_reconciliation_required"] is True
    assert writes == ["PUBLICATION_FAILED"]
    assert releases == [(candidate.symbol, candidate.signal_id)]
    assert stats["publish_terminal_retired"] == 1
    assert market == []


def test_legacy_quality_hold_expiry_uses_created_at_and_retires_silently(monkeypatch):
    import main

    created = datetime.now(timezone.utc) - timedelta(hours=50)
    candidate = _candidate(
        "expired-0001", created_at=created.isoformat(timespec="seconds"),
        expires_at="")
    writes, market, cancelled_messages = [], [], []
    monkeypatch.setattr(main, "update_candidate",
                        lambda item: writes.append(item.status) or True)
    monkeypatch.setattr(main, "cancel_staged_confirmation", lambda *_a: True)
    monkeypatch.setattr(main, "release_symbol_lock", lambda *_a: True)
    monkeypatch.setattr(main, "send_candidate_cancelled",
                        lambda *_a, **_k: cancelled_messages.append(1))
    monkeypatch.setattr(main, "_candidate_market_frames",
                        lambda *_a, **_k: market.append(1) or {})
    monkeypatch.setattr(main, "_live_price_map",
                        lambda: market.append(1) or {})

    stats = main.monitor_candidates([candidate])

    # DAYTRADE/15m receives the canonical 36-hour deadline from creation,
    # which is already in the past; repair does not grant another 36 hours.
    expiry = datetime.fromisoformat(candidate.expires_at)
    stored_created = datetime.fromisoformat(candidate.created_at)
    assert expiry == stored_created + timedelta(hours=36)
    assert candidate.status == "EXPIRED"
    assert writes == ["EXPIRED"]
    assert stats["cancelled"] == 1
    assert cancelled_messages == []  # private row had no Telegram chain
    assert market == []
