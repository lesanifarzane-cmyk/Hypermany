"""DOT TP1 regression: one event quote owns candle, tags, ledger and clock."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from analysis.models import SignalCandidate


_EVENT_AT = "2026-11-30 23:04:33"       # 12-01 02:34:33 Asia/Tehran
_EVENT_PRICE = 0.6602


def _candidate(setup="TECHCLASSIC", *, market="CRYPTO") -> SignalCandidate:
    return SignalCandidate(
        signal_id=f"ATOMIC-{setup}", symbol="DOTUSDT", style="SWING",
        setup_code=setup, setup_name=setup, strategy_fa=setup,
        direction="LONG", score=10, status="CONFIRMED",
        entry_zone_bottom=0.6380, entry_zone_top=0.6390,
        planned_entry=0.6387, sl=0.6131, tp1=0.66001, tp2=0.7026,
        rr_tp1=0.83, rr_tp2=2.5, bias="NEUTRAL",
        trigger_timeframe="1h", confirmed_at="2026-11-30T10:15:15Z",
        metadata={
            "chart_view_tf": "2h",
            "market": market,
            "target_ladder": {
                "targets": [0.66001, 0.6813, 0.7026],
                "weights": [60.0, 20.0, 20.0],
                "hit_index": 1,
            },
        },
    )


def _stale_frame() -> pd.DataFrame:
    # 20:00 is the latest bucket fully closed by the 23:04 event. Its stale
    # close is the exact 0.6449 that escaped into the production DOT chart.
    return pd.DataFrame({
        "timestamp": pd.to_datetime([
            "2026-11-30 16:00:00", "2026-11-30 18:00:00",
            "2026-11-30 20:00:00", "2026-11-30 22:00:00",
        ]),
        "open": [0.6300, 0.6350, 0.6400, 0.6450],
        "high": [0.6380, 0.6430, 0.6480, 0.6500],
        "low": [0.6280, 0.6330, 0.6380, 0.6420],
        "close": [0.6350, 0.6400, 0.6449, 0.6452],
        "volume": [100.0, 110.0, 120.0, 30.0],
    })


def _event() -> dict:
    return {
        "event": "TP1", "event_at": _EVENT_AT,
        "live_price": _EVENT_PRICE,
        "price_source": "OURBIT_REALTIME_TICKER",
    }


def test_event_quote_replaces_stale_forming_bucket_with_exact_atomic_candle():
    import bot.messages_v7 as messages

    candidate = _candidate()
    out = messages._materialize_lifecycle_event_snapshot(
        candidate, _stale_frame(), _event())
    assert out is not None
    assert float(out["close"].iloc[-1]) == pytest.approx(_EVENT_PRICE)
    assert float(out["open"].iloc[-1]) == pytest.approx(0.6449)
    assert float(out["high"].iloc[-1]) == pytest.approx(_EVENT_PRICE)
    assert float(out["low"].iloc[-1]) == pytest.approx(0.6449)
    assert float(out["volume"].iloc[-1]) == 0.0
    assert pd.Timestamp(out["timestamp"].iloc[-1]) == pd.Timestamp(_EVENT_AT)
    # The 22:00 forming row is forbidden: on a delayed outbox retry it may
    # contain market data that occurred after the 23:04 event.
    assert pd.Timestamp("2026-11-30 22:00:00") not in set(
        pd.to_datetime(out["timestamp"].iloc[:-1]))
    assert candidate.metadata["chart_snapshot_price"] == pytest.approx(_EVENT_PRICE)
    assert candidate.metadata["chart_snapshot_at"] == "2026-11-30T23:04:33+00:00"
    assert candidate.metadata["chart_snapshot_source"] == "OURBIT_REALTIME_TICKER"


@pytest.mark.parametrize(
    ("setup", "market"),
    [("TECHCLASSIC", "CRYPTO"), ("TLBREAK", "CRYPTO"),
     ("PINVAL", "CRYPTO"), ("ALBROX", "CRYPTO"),
     ("SPOTBREAK", "SPOT")],
)
def test_same_atomic_snapshot_contract_applies_to_every_setup_and_spot(
        monkeypatch, setup, market):
    import bot.messages_v7 as messages
    import data.fetcher as fetcher

    calls = []

    def get_klines(*args, **kwargs):
        calls.append(kwargs.get("use_cache"))
        return _stale_frame()

    monkeypatch.setattr(fetcher, "get_klines", get_klines)
    candidate = _candidate(setup, market=market)
    candidate.trigger_timeframe = "2h"
    out = messages._lifecycle_chart_frame(
        candidate, [], allow_higher_tf=False, event=_event())
    assert out is not None
    assert calls[0] is False                         # one fresh event fetch
    assert float(out["close"].iloc[-1]) == pytest.approx(_EVENT_PRICE)
    assert candidate.metadata["chart_snapshot_schema"] == "ATOMIC_EVENT_QUOTE_V2"


def test_spot_stage_helper_materializes_one_atomic_quote_for_all_domino_nodes():
    import main

    candidate = _candidate("SPOTBREAK", market="SPOT")
    candidate.trigger_timeframe = "2h"
    frame = main._spot_atomic_chart_frame(
        candidate, _stale_frame(), price=_EVENT_PRICE,
        observed_at="2026-11-30T23:04:33Z", event="SPOT_CONFIRM",
        source="SPOT_CONFIRMATION_SNAPSHOT",
    )
    assert frame is not None
    assert float(frame["close"].iloc[-1]) == pytest.approx(_EVENT_PRICE)
    assert pd.Timestamp(frame["timestamp"].iloc[-1]) == pd.Timestamp(_EVENT_AT)
    assert candidate.metadata["chart_snapshot_at"] == "2026-11-30T23:04:33+00:00"
    assert candidate.metadata["chart_snapshot_source"] == "SPOT_CONFIRMATION_SNAPSHOT"


def test_stage_receipt_persists_event_price_time_source_and_policy():
    from bot import stage_artifacts as artifacts

    store = {}
    get = lambda key, default=None: store.get(key, default)
    set_ = lambda key, value: store.__setitem__(key, value)
    candidate = _candidate()
    frozen = __import__("bot.messages_v7", fromlist=[
        "_materialize_lifecycle_event_snapshot"
    ])._materialize_lifecycle_event_snapshot(candidate, _stale_frame(), _event())
    snapshot = {
        "schema": "ATOMIC_EVENT_QUOTE_V2",
        "live_price": _EVENT_PRICE,
        "observed_at": "2026-11-30T23:04:33+00:00",
        "source": "OURBIT_REALTIME_TICKER",
    }
    _png, _fid, record = artifacts.render_once(
        candidate.signal_id, "tp1", frozen, lambda _f: b"atomic-png",
        chart_tf="2h", evidence={"event": "TP1", "price": _EVENT_PRICE},
        publication_snapshot=snapshot,
        frame_policy="ATOMIC_EVENT_QUOTE_PERSISTED_V2",
        kv_get=get, kv_set=set_,
    )
    assert record["frame_last_close"] == pytest.approx(_EVENT_PRICE)
    assert record["frame_last_ts"].startswith("2026-11-30T23:04:33")
    assert record["frame_policy"] == "ATOMIC_EVENT_QUOTE_PERSISTED_V2"
    assert record["publication_snapshot"] == {
        **snapshot,
        "frame_last_ts": record["frame_last_ts"],
        "chart_tf": "2h",
    }


def test_render_failure_is_durable_and_retry_clears_current_error():
    from bot import stage_artifacts as artifacts

    store = {}
    get = lambda key, default=None: store.get(key, default)
    set_ = lambda key, value: store.__setitem__(key, value)
    sid = "ATOMIC-DURABLE-RENDER-ERROR"

    png, file_id, failed = artifacts.render_once(
        sid, "confirmation", _stale_frame(), lambda _f: b"",
        chart_tf="2h", evidence={"event": "CONFIRM"},
        kv_get=get, kv_set=set_,
    )
    assert png is None and file_id == ""
    assert failed["status"] == "RESERVED"
    assert failed["last_error"] == "EMPTY_RENDER_OUTPUT"
    assert failed["last_error_kind"] == "EMPTY_RENDER_OUTPUT"
    assert failed["render_failure_count"] == 1
    assert failed.get("last_error_at")

    png2, file_id2, rendered = artifacts.render_once(
        sid, "confirmation", _stale_frame(), lambda _f: b"recovered-png",
        chart_tf="2h", evidence={"event": "CONFIRM"},
        kv_get=get, kv_set=set_,
    )
    assert png2 == b"recovered-png" and file_id2 == ""
    assert rendered["status"] == "RENDERED"
    assert "last_error" not in rendered and "last_error_kind" not in rendered
    assert rendered["previous_render_error"] == "EMPTY_RENDER_OUTPUT"


def test_render_exception_is_durable_before_it_is_reraised():
    from bot import stage_artifacts as artifacts

    store = {}
    get = lambda key, default=None: store.get(key, default)
    set_ = lambda key, value: store.__setitem__(key, value)

    def explode(_frame):
        raise ValueError("painter exploded")

    with pytest.raises(ValueError, match="painter exploded"):
        artifacts.render_once(
            "ATOMIC-DURABLE-EXCEPTION", "confirmation", _stale_frame(), explode,
            chart_tf="2h", evidence={}, kv_get=get, kv_set=set_,
        )
    record = artifacts.get_artifact(
        "ATOMIC-DURABLE-EXCEPTION", "confirmation", kv_get=get)
    assert record["status"] == "RESERVED"
    assert record["last_error_kind"] == "ValueError"
    assert record["last_error"] == "ValueError: painter exploded"
    assert record["render_failure_count"] == 1


def test_stage_receipt_fails_closed_if_candle_and_event_prices_diverge():
    from bot import stage_artifacts as artifacts

    store = {}
    with pytest.raises(artifacts.ArtifactConflict, match="atomic snapshot price mismatch"):
        artifacts.render_once(
            "ATOMIC-MISMATCH", "tp1", _stale_frame(), lambda _f: b"bad",
            chart_tf="2h", evidence={},
            publication_snapshot={
                "schema": "ATOMIC_EVENT_QUOTE_V2",
                "live_price": _EVENT_PRICE,
                "observed_at": "2026-11-30T23:04:33+00:00",
                "source": "OURBIT_REALTIME_TICKER",
            },
            kv_get=lambda key, default=None: store.get(key, default),
            kv_set=lambda key, value: store.__setitem__(key, value),
        )


def test_undelivered_pre_atomic_artifact_migrates_once_to_atomic_quote():
    from bot import stage_artifacts as artifacts

    store = {}
    get = lambda key, default=None: store.get(key, default)
    set_ = lambda key, value: store.__setitem__(key, value)
    sid = "ATOMIC-MIGRATION-UNDLVD"
    # Simulate the production Spot rows rendered/reserved before the atomic
    # snapshot release. They own no Telegram file or delivery receipt.
    artifacts.render_once(
        sid, "spot_initial", _stale_frame(), lambda _f: b"legacy-png",
        chart_tf="2h", evidence={"legacy": True},
        kv_get=get, kv_set=set_,
    )
    legacy = artifacts.get_artifact(sid, "spot_initial", kv_get=get)
    assert legacy["publication_snapshot"]["schema"] == \
        "CLOSED_STAGE_FRAME_PRICE_V1"
    assert not legacy.get("file_id") and not legacy.get("deliveries")

    candidate = _candidate("SPOTBREAK", market="SPOT")
    frozen = __import__("bot.messages_v7", fromlist=[
        "_materialize_lifecycle_event_snapshot"
    ])._materialize_lifecycle_event_snapshot(candidate, _stale_frame(), _event())
    snapshot = {
        "schema": "ATOMIC_EVENT_QUOTE_V2",
        "live_price": _EVENT_PRICE,
        "observed_at": "2026-11-30T23:04:33+00:00",
        "source": "OURBIT_REALTIME_TICKER",
    }
    png, file_id, upgraded = artifacts.render_once(
        sid, "spot_initial", frozen, lambda _f: b"atomic-png",
        chart_tf="2h", evidence={"event": "INITIAL"},
        publication_snapshot=snapshot,
        frame_policy="ATOMIC_EVENT_QUOTE_PERSISTED_V2",
        kv_get=get, kv_set=set_,
    )

    assert png == b"atomic-png" and file_id == ""
    assert upgraded["frame_last_close"] == pytest.approx(_EVENT_PRICE)
    assert upgraded["publication_snapshot"]["schema"] == \
        "ATOMIC_EVENT_QUOTE_V2"
    assert upgraded["recovery_reason"] == "UNDELIVERED_PRE_ATOMIC_ARTIFACT"
    assert upgraded["pre_atomic_recovery"]["png_sha256"] == legacy["sha256"]


def test_published_pre_atomic_artifact_is_never_migrated():
    from bot import stage_artifacts as artifacts

    store = {}
    get = lambda key, default=None: store.get(key, default)
    set_ = lambda key, value: store.__setitem__(key, value)
    sid = "ATOMIC-MIGRATION-PUBLISHED"
    artifacts.render_once(
        sid, "spot_initial", _stale_frame(), lambda _f: b"published-legacy",
        chart_tf="2h", evidence={"legacy": True}, kv_get=get, kv_set=set_)
    artifacts.bind_file_id(
        sid, "spot_initial", "telegram-file-id", kv_get=get, kv_set=set_)
    candidate = _candidate("SPOTBREAK", market="SPOT")
    frozen = __import__("bot.messages_v7", fromlist=[
        "_materialize_lifecycle_event_snapshot"
    ])._materialize_lifecycle_event_snapshot(candidate, _stale_frame(), _event())
    with pytest.raises(
            artifacts.ArtifactConflict,
            match="(?:immutable evidence|atomic snapshot receipt) mismatch"):
        artifacts.render_once(
            sid, "spot_initial", frozen, lambda _f: b"must-not-render",
            chart_tf="2h", evidence={"event": "INITIAL"},
            publication_snapshot={
                "schema": "ATOMIC_EVENT_QUOTE_V2",
                "live_price": _EVENT_PRICE,
                "observed_at": "2026-11-30T23:04:33+00:00",
                "source": "OURBIT_REALTIME_TICKER",
            },
            frame_policy="ATOMIC_EVENT_QUOTE_PERSISTED_V2",
            kv_get=get, kv_set=set_,
        )
    unchanged = artifacts.get_artifact(sid, "spot_initial", kv_get=get)
    assert unchanged["file_id"] == "telegram-file-id"
    assert unchanged["publication_snapshot"]["schema"] == \
        "CLOSED_STAGE_FRAME_PRICE_V1"
    assert "pre_atomic_recovery" not in unchanged


def test_uploaded_file_id_cannot_bypass_atomic_receipt_validation():
    from bot import stage_artifacts as artifacts

    store = {}
    get = lambda key, default=None: store.get(key, default)
    set_ = lambda key, value: store.__setitem__(key, value)
    candidate = _candidate()
    frozen = __import__("bot.messages_v7", fromlist=[
        "_materialize_lifecycle_event_snapshot"
    ])._materialize_lifecycle_event_snapshot(candidate, _stale_frame(), _event())
    evidence = {"event": "TP1", "price": _EVENT_PRICE}
    snapshot = {
        "schema": "ATOMIC_EVENT_QUOTE_V2",
        "live_price": _EVENT_PRICE,
        "observed_at": "2026-11-30T23:04:33+00:00",
        "source": "OURBIT_REALTIME_TICKER",
    }
    artifacts.render_once(
        "ATOMIC-UPLOADED", "tp1", frozen, lambda _f: b"atomic-uploaded",
        chart_tf="2h", evidence=evidence, publication_snapshot=snapshot,
        frame_policy="ATOMIC_EVENT_QUOTE_PERSISTED_V2",
        kv_get=get, kv_set=set_,
    )
    artifacts.bind_file_id(
        "ATOMIC-UPLOADED", "tp1", "telegram-file-id",
        kv_get=get, kv_set=set_,
    )
    mismatched = dict(snapshot, live_price=0.6611)
    with pytest.raises(artifacts.ArtifactConflict,
                       match="atomic snapshot receipt mismatch"):
        artifacts.render_once(
            "ATOMIC-UPLOADED", "tp1", frozen, lambda _f: b"must-not-render",
            chart_tf="2h", evidence=evidence,
            publication_snapshot=mismatched,
            frame_policy="ATOMIC_EVENT_QUOTE_PERSISTED_V2",
            kv_get=get, kv_set=set_,
        )


def test_results_file_id_reuse_fails_closed_on_price_or_clock_mismatch(monkeypatch):
    import bot.messages_v7 as messages

    monkeypatch.setattr(messages, "_stage_record", lambda *_a, **_k: {
        "signal_id": "ATOMIC-RESULTS", "stage": "tp1",
        "file_id": "telegram-file-id",
        "publication_snapshot": {
            "schema": "ATOMIC_EVENT_QUOTE_V2",
            "live_price": _EVENT_PRICE,
            "observed_at": "2026-11-30T23:04:33+00:00",
            "source": "OURBIT_REALTIME_TICKER",
        },
    })
    assert messages._stage_file_id(
        "ATOMIC-RESULTS", "tp1", _event()) == "telegram-file-id"
    wrong_price = dict(_event(), live_price=0.6611)
    wrong_clock = dict(_event(), event_at="2026-11-30 23:04:34")
    assert messages._stage_file_id("ATOMIC-RESULTS", "tp1", wrong_price) == ""
    assert messages._stage_file_id("ATOMIC-RESULTS", "tp1", wrong_clock) == ""


def test_renderers_and_lifecycle_senders_are_wired_to_event_clock_and_quote():
    root = Path(__file__).parents[1]
    setup_renderer = (root / "bot" / "messages_v7.py").read_text(encoding="utf-8")
    spot_renderer = (root / "analysis" / "spot_pattern_engine.py").read_text(
        encoding="utf-8")
    spot_watch = (root / "analysis" / "line_watch.py").read_text(encoding="utf-8")
    main = (root / "main.py").read_text(encoding="utf-8")
    assert setup_renderer.count("event=event") >= 2
    assert setup_renderer.count("live_snapshot=True") >= 2
    assert '"chart_snapshot_at"' in setup_renderer
    assert '"chart_snapshot_at"' in spot_renderer
    assert "_materialize_lifecycle_event_snapshot(" in spot_watch
    assert "_spot_atomic_chart_frame(" in main
    assert main.count("live_snapshot=True") >= 4
    hit_lane = main[main.index("def _spot_hit_pass("):
                    main.index("def _spot_journey_book(")]
    assert "_stage_chart(" not in hit_lane
    assert "chart=None, file_id=\"\"" in hit_lane
    assert "ATOMIC_EVENT_QUOTE_PERSISTED_V2" in setup_renderer


def test_realtime_event_records_venue_quote_provenance_in_source():
    realtime = (Path(__file__).parents[1] / "database" /
                "realtime_monitor.py").read_text(encoding="utf-8")
    main = (Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8")
    assert '"price_source":str(price_source or "REALTIME_VENUE_TICKER")' in realtime
    assert 'price_source = "OURBIT_REALTIME_TICKER"' in main
    assert "monitor_realtime_prices(\n                prices, price_source=" in main
