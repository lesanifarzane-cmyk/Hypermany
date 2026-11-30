"""Regression laws for the 2026-10-27 chart/routing repair."""
from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
import pytest


def _frame(tf="15min", n=8, start="2026-10-20T00:00:00Z"):
    ts = pd.date_range(start, periods=n, freq=tf)
    close = [100.0 + i * 0.1 for i in range(n)]
    return pd.DataFrame({
        "timestamp": ts,
        "open": [x - 0.03 for x in close],
        "high": [x + 0.08 for x in close],
        "low": [x - 0.08 for x in close],
        "close": close,
        "volume": [1000.0 + i for i in range(n)],
    })


def _candidate(signal_id="LAW-1", setup="PINVAL", tf="15m", status="CONFIRMED"):
    from analysis.models import SignalCandidate
    now = datetime.now(timezone.utc).isoformat()
    return SignalCandidate(
        signal_id=signal_id, symbol="LAWUSDT", style="DAYTRADE",
        setup_code=setup, setup_name=setup, strategy_fa=setup,
        direction="LONG", score=8, status=status,
        entry_zone_bottom=99.8, entry_zone_top=100.2,
        planned_entry=100.0, sl=98.0, tp1=103.0, tp2=106.0,
        rr_tp1=1.5, rr_tp2=3.0, bias="BULLISH",
        trigger_timeframe=tf,
        market={"asset_class": "CRYPTO", "universe_role": "CRYPTO",
                "native_crypto": True,
                "eligibility_schema": "OURBIT_NATIVE_ROLE_V1",
                "eligibility_proof": "INDEPENDENT_CRYPTO_WHITELIST"},
        metadata={
            "public_code": f"VIVA-{setup}-K000001",
            "target_ladder": {
                "entry": 100.0, "original_sl": 98.0,
                "targets": [102.0, 104.0, 106.0],
                "weights": [60.0, 20.0, 20.0],
                "final_reward_r": 3.0,
                "plan_schema": "CANONICAL_3X_60_20_20_MIN_2_5R_V2",
            },
        },
        created_at=now, confirmed_at=now,
    )


def test_stage_artifact_renders_once_and_restart_reuses_exact_file_id():
    from bot import stage_artifacts as A

    store = {}
    get = lambda key, default=None: store.get(key, default)
    set_ = lambda key, value: store.__setitem__(key, value)
    sid = "ONE-RENDER-20261027"
    frame = _frame()
    renders = []

    def render(frozen):
        renders.append(frozen.copy())
        return b"immutable-png"

    A.clear_memory_cache()
    png, fid, _ = A.render_once(
        sid, "confirmation", frame, render,
        chart_tf="15m", evidence={"owner": "native"}, kv_get=get, kv_set=set_)
    assert png == b"immutable-png" and fid == "" and len(renders) == 1

    # Same process: bytes are reused, not rendered again.
    png2, fid2, _ = A.render_once(
        sid, "confirmation", frame.copy(), render,
        chart_tf="15m", evidence={"owner": "native"}, kv_get=get, kv_set=set_)
    assert png2 == png and not fid2 and len(renders) == 1

    # Before Telegram owns a file_id, restart recovery renders from the exact
    # compressed frame receipt — never from the caller's changed tape.
    A.clear_memory_cache()
    changed = frame.copy()
    changed.loc[changed.index[-1], "close"] += 7.0
    png_restart, fid_restart, _ = A.render_once(
        sid, "confirmation", changed, render,
        chart_tf="15m", evidence={"owner": "native"}, kv_get=get, kv_set=set_)
    assert png_restart == png and fid_restart == "" and len(renders) == 2
    assert float(renders[-1]["close"].iloc[-1]) != float(changed["close"].iloc[-1])

    # Once uploaded, restart recovery uses Telegram's exact immutable bytes,
    # even if the caller happens to hold a later tape.
    A.bind_file_id(sid, "confirmation", "TG-FILE-EXACT",
                   kv_get=get, kv_set=set_)
    A.clear_memory_cache()
    png3, fid3, _ = A.render_once(
        sid, "confirmation", changed, render,
        chart_tf="15m", evidence={"owner": "native"}, kv_get=get, kv_set=set_)
    assert png3 is None and fid3 == "TG-FILE-EXACT" and len(renders) == 2


def test_cross_stage_legacy_file_identity_is_refused_and_quarantined():
    from bot import stage_artifacts as A

    store = {}
    get = lambda key, default=None: store.get(key, default)
    set_ = lambda key, value: store.__setitem__(key, value)
    sid = "NO-CROSS-STAGE-ADOPTION"

    with pytest.raises(A.ArtifactConflict, match="cross-stage legacy import"):
        A.register_existing_file_id(
            sid, "confirmation", "TG-READY-FILE", source_stage="ready",
            kv_get=get, kv_set=set_)
    assert A.artifact_key(sid, "confirmation") not in store

    # Same-stage legacy recovery remains explicit and auditable.
    record = A.register_existing_file_id(
        sid, "confirmation", "TG-CONFIRMATION-FILE",
        source_stage="confirmation", provenance="same-stage migration",
        kv_get=get, kv_set=set_)
    assert record["source_stage"] == "confirmation"
    assert record["file_id"] == "TG-CONFIRMATION-FILE"

    # The one historical bad provenance may remain in storage for audit, but
    # render_once must fail closed instead of reusing it for another delivery.
    bad_sid = "QUARANTINE-OLD-READY-AS-CONFIRMATION"
    store[A.artifact_key(bad_sid, "confirmation")] = {
        "signal_id": bad_sid,
        "stage": "confirmation",
        "file_id": "TG-READY-FILE",
        "provenance": "STRANDED_PRE_ARTIFACT_READY_SNAPSHOT",
    }
    with pytest.raises(A.ArtifactConflict, match="cross-stage artifact refused"):
        A.render_once(
            bad_sid, "confirmation", _frame(),
            lambda frozen: b"must-not-render", chart_tf="15m",
            evidence={}, kv_get=get, kv_set=set_)
    with pytest.raises(A.ArtifactConflict, match="cross-stage artifact refused"):
        A.record_delivery(
            bad_sid, "confirmation", "new-destination", "-1009",
            photo_message_id=91, text_message_id=92,
            kv_get=get, kv_set=set_)


def test_each_lifecycle_stage_renders_its_live_tape_once_including_hits():
    from bot import stage_artifacts as A

    store = {}
    get = lambda key, default=None: store.get(key, default)
    set_ = lambda key, value: store.__setitem__(key, value)
    sid = "SEVEN-HOUR-STAGE-LAW-20261027"
    geometry = {
        "entry": 77.7573,
        "sl": 79.06315714285715,
        "targets": [76.88672857142856, 76.01615714285714, 75.1455857142857],
        "pattern": "TLBREAK",
    }
    # READY -> confirmation advances by fourteen 30-minute candles (seven
    # hours).  Every hit then advances again, while setup geometry stays fixed.
    stages = [
        ("alert", 8, 0),
        ("ready", 9, 0),
        ("confirmation", 23, 0),
        ("tp1", 24, 1),
        ("tp2", 25, 2),
    ]
    rendered = []
    pngs = {}

    A.clear_memory_cache()
    for stage, bars, hit_index in stages:
        frame = _frame("30min", bars, "2026-10-26T16:00:00Z")
        expected_last = pd.Timestamp(frame["timestamp"].iloc[-1])

        def renderer(frozen, owner=stage):
            actual_last = pd.Timestamp(frozen["timestamp"].iloc[-1])
            rendered.append((owner, actual_last, dict(geometry)))
            return f"{owner}|{actual_last.isoformat()}".encode()

        png, file_id, record = A.render_once(
            sid, stage, frame, renderer, chart_tf="30m",
            evidence={**geometry, "stage": stage, "hit_index": hit_index},
            kv_get=get, kv_set=set_)
        assert file_id == ""
        assert record["frame_last_ts"] == expected_last.isoformat()
        pngs[stage] = png
        A.bind_file_id(sid, stage, f"TG-{stage.upper()}",
                       kv_get=get, kv_set=set_)

    assert [stage for stage, _, _ in rendered] == [s[0] for s in stages]
    assert [stamp for _, stamp, _ in rendered] == [
        pd.Timestamp(_frame("30min", bars, "2026-10-26T16:00:00Z")["timestamp"].iloc[-1])
        for _, bars, _ in stages
    ]
    assert all(seen_geometry == geometry for _, _, seen_geometry in rendered)
    assert len(set(pngs.values())) == len(stages)
    assert get(A.artifact_key(sid, "ready"))["file_id"] == "TG-READY"
    assert get(A.artifact_key(sid, "confirmation"))["file_id"] == "TG-CONFIRMATION"

    # A later destination/retry sees newer candles but must reuse that stage's
    # own Telegram identity and must never invoke a renderer again.
    newest = _frame("30min", 30, "2026-10-26T16:00:00Z")
    for stage, _, hit_index in stages:
        png, file_id, _ = A.render_once(
            sid, stage, newest,
            lambda _f: (_ for _ in ()).throw(AssertionError("must not rerender")),
            chart_tf="30m",
            evidence={**geometry, "stage": stage, "hit_index": hit_index},
            kv_get=get, kv_set=set_)
        assert png is None
        assert file_id == f"TG-{stage.upper()}"
    assert len(rendered) == len(stages)


def test_initial_alert_first_publication_keeps_full_live_frame(monkeypatch):
    import bot.messages_v7 as M
    from bot import stage_artifacts as A

    cand = _candidate("ALERT-LIVE-TAPE", setup="TLBREAK", tf="15m",
                      status="APPROACHING")
    cand.metadata.update({
        "source_candle_open_utc": "2026-10-20T00:30:00Z",
        "chart_view_tf": "15m",
    })
    live_frame = _frame("15min", 10, "2026-10-20T00:00:00Z")
    captured = []

    def render_once(sid, stage, frame, renderer, **kwargs):
        captured.append(frame.copy())
        return renderer(frame), "", {}

    monkeypatch.setattr(A, "render_once", render_once)
    monkeypatch.setattr(M, "generate_chart", lambda frame, candidate, **kwargs: b"ALERT-LIVE")

    chart, file_id = M._stage_chart(cand, "alert", live_frame)
    assert chart == b"ALERT-LIVE" and file_id == ""
    assert len(captured) == 1 and len(captured[0]) == len(live_frame)
    assert pd.Timestamp(captured[0]["timestamp"].iloc[-1]) == pd.Timestamp(
        live_frame["timestamp"].iloc[-1])


def test_stage_delivery_receipt_is_idempotent_and_conflict_safe():
    from bot import stage_artifacts as A

    store = {}
    get = lambda key, default=None: store.get(key, default)
    set_ = lambda key, value: store.__setitem__(key, value)
    first = A.record_delivery(
        "D-1", "tp1", "results", "-1007",
        photo_message_id=11, text_message_id=12, kv_get=get, kv_set=set_)
    again = A.record_delivery(
        "D-1", "tp1", "results", "-1007",
        photo_message_id=11, text_message_id=12, kv_get=get, kv_set=set_)
    assert first == again
    with pytest.raises(A.ArtifactConflict):
        A.record_delivery(
            "D-1", "tp1", "results", "-1007",
            photo_message_id=91, text_message_id=92, kv_get=get, kv_set=set_)


def test_techclassic_confirmation_routes_only_long_and_reuses_one_file(monkeypatch):
    import bot.messages_v7 as M

    cand = _candidate("TC-LONG-ONLY", setup="TECHCLASSIC", tf="4h")
    sent = []
    journal = []
    mids = iter(range(100, 120))

    monkeypatch.setattr(M, "CHAT_ID_EXECUTION", "main")
    monkeypatch.setattr(M, "CHAT_ID_ADMIN", "admin")
    monkeypatch.setattr(M, "CHAT_ID_VIVA_SIGNALS", "journal")
    monkeypatch.setattr(M, "CHAT_ID_SWING_SHORT", "short")
    monkeypatch.setattr(M, "CHAT_ID_SWING_MID", "mid")
    monkeypatch.setattr(M, "CHAT_ID_SWING_LONG", "long")
    monkeypatch.setattr(M, "_stage_file_id",
                        lambda sid, stage: "ONE-CONFIRM-FILE" if stage == "confirmation" else "")
    monkeypatch.setattr(M, "generate_chart",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not rerender")))
    monkeypatch.setattr(M, "_confirmed_chart_caption", lambda c: "confirmed")
    monkeypatch.setattr(M, "_tf_channel_text", lambda c, r: "announce")
    monkeypatch.setattr(M, "_setup_chain_get", lambda c: {})
    monkeypatch.setattr(M, "_setup_chain_set", lambda *a, **k: None)
    monkeypatch.setattr(M, "_chain_by_code_get", lambda code: {})
    monkeypatch.setattr(M, "_setup_chain_set_by_code", lambda *a, **k: None)
    monkeypatch.setattr(M, "_telegram_message_link", lambda *a, **k: "")

    def post(owner, stage, role, chart, text, chat, **kwargs):
        sent.append((stage, role, str(chat), chart, kwargs.get("file_id")))
        return next(mids), next(mids)

    def mirror(code, kind, text, chart=None, **kwargs):
        journal.append((kind, chart, kwargs.get("file_id"), kwargs.get("stage")))
        return 777

    monkeypatch.setattr(M, "_post_stage_chart_then_text", post)
    monkeypatch.setattr(M, "_sig_mirror", mirror)

    assert M.send_confirmed(cand, None) is True
    assert [(role, chat) for _, role, chat, _, _ in sent] == [
        ("execution", "main"), ("announce", "long")]
    assert all(chart is None and fid == "ONE-CONFIRM-FILE"
               for _, _, _, chart, fid in sent)
    assert journal == [("confirmed", None, "ONE-CONFIRM-FILE", "confirmation")]
    assert not any(chat in {"short", "mid"} for _, _, chat, _, _ in sent)


def test_nonfinal_lifecycle_is_native_tf_final_is_only_exception(monkeypatch):
    import bot.messages_v7 as M
    import data.fetcher as F

    cand = _candidate("NATIVE-TF", setup="ALBROX", tf="15m")
    calls = []

    def fetch(symbol, tf, *args, **kwargs):
        calls.append(tf)
        return _frame("15min" if tf == "15m" else "1h")

    monkeypatch.setattr(F, "get_klines", fetch)
    monkeypatch.setattr(M, "_lifecycle_view_plan",
                        lambda candidate, now=None, frame=None: (
                            "1h", 12, "نمای نهایی برای حفظ ابزار"))

    native = M._lifecycle_chart_frame(cand, [98, 100, 106], allow_higher_tf=False)
    assert native is not None and calls == ["15m"]
    assert cand.metadata["chart_view_tf"] == "15m"

    calls.clear()
    final = M._lifecycle_chart_frame(cand, [98, 100, 106], allow_higher_tf=True)
    assert final is not None and calls == ["15m", "1h"]
    assert cand.metadata["chart_view_tf"] == "1h"


@pytest.fixture
def lifecycle_db(tmp_path, monkeypatch):
    # These tests model a later scheduler pass synchronously. Production uses
    # bounded backoff; zero keeps the fixture deterministic without sleeping.
    monkeypatch.setenv("OUTBOX_RETRY_BASE_SECONDS", "0")
    monkeypatch.setenv("OUTBOX_RETRY_MAX_ATTEMPTS", "32")
    from database import db
    old = (db.USE_POSTGRES, db.DB_PATH)
    db.USE_POSTGRES = False
    db.DB_PATH = str(tmp_path / "lifecycle.db")
    db.init_db()
    from bot.publication_outbox import clear_for_tests
    clear_for_tests()
    try:
        yield
    finally:
        db.USE_POSTGRES, db.DB_PATH = old


def _tp_event(signal_id="OUTBOX-TP"):
    return {
        "event": "TP1", "signal_id": signal_id, "event_at": "2026-10-27T00:00:00Z",
        "symbol": "LAWUSDT", "public_code": "VIVA-PINVAL-K000099",
        "trigger_timeframe": "15m", "style": "DAYTRADE", "direction": "LONG",
        "entry": 100.0, "original_sl": 98.0, "sl": 100.0,
        "targets": [103.0, 106.0, 109.0], "hit_index": 1,
    }


def test_outbox_retries_partial_destination_without_duplicate_main(
        monkeypatch, lifecycle_db):
    import main
    from bot.publication_outbox import pending

    counts = {"main_posts": 0, "results_attempts": 0}
    owner = {"mid": 0}

    def main_sender(event):
        if not owner["mid"]:
            counts["main_posts"] += 1
            owner["mid"] = 101
        return owner["mid"]

    def results_sender(event):
        counts["results_attempts"] += 1
        return 0 if counts["results_attempts"] == 1 else 202

    monkeypatch.setattr(main, "send_ladder_event", main_sender)
    monkeypatch.setattr(main, "send_tp1_event", results_sender)
    monkeypatch.setattr(main, "record_telegram_event", lambda *a, **k: 101)
    monkeypatch.setattr(main, "set_last_tp_message_id", lambda *a, **k: None)
    monkeypatch.setattr(main, "set_first_tp_message_id", lambda *a, **k: None)
    monkeypatch.setattr(main, "attach_results_link", lambda *a, **k: True)
    monkeypatch.setattr(main, "_release_terminal_spot_event", lambda *a, **k: None)

    event = _tp_event()
    assert main._publish_trade_events([event]) == 0
    assert len(pending()) == 1

    # Simulates a later periodic cycle after process/network recovery.
    assert main._publish_trade_events([]) == 1
    assert pending() == []
    assert counts == {"main_posts": 1, "results_attempts": 2}


def test_stop_must_finish_before_closed_is_published(monkeypatch, lifecycle_db):
    import main
    from bot.publication_outbox import pending

    calls = []
    stop_attempt = {"n": 0}
    stop = {**_tp_event("ORDER-1"), "event": "STOP", "hit_index": 0}
    closed = {**_tp_event("ORDER-1"), "event": "CLOSED", "result": "LOSS",
              "pnl": -2.0, "profit_usd": -10.0, "margin_roi_pct": -10.0}

    def stop_sender(event):
        stop_attempt["n"] += 1
        calls.append(f"stop-{stop_attempt['n']}")
        return 0 if stop_attempt["n"] == 1 else 301

    monkeypatch.setattr(main, "send_ladder_event", stop_sender)
    monkeypatch.setattr(main, "send_stop_event_to_results",
                        lambda event, mid: calls.append("stop-results") or 302)
    monkeypatch.setattr(main, "send_trade_close_event",
                        lambda event: calls.append("closed-main") or 401)
    monkeypatch.setattr(main, "send_trade_result",
                        lambda event: calls.append("closed-results") or 402)
    monkeypatch.setattr(main, "record_telegram_event", lambda *a, **k: 301)
    monkeypatch.setattr(main, "attach_results_link", lambda *a, **k: True)
    monkeypatch.setattr(main, "_release_terminal_spot_event", lambda *a, **k: None)

    assert main._publish_trade_events([closed, stop]) == 0
    assert calls == ["stop-1"]
    assert len(pending()) == 2

    assert main._publish_trade_events([]) == 2
    assert calls == ["stop-1", "stop-2", "stop-results",
                     "closed-main", "closed-results"]
    assert pending() == []


def test_transactional_outbox_rolls_back_with_market_transaction(lifecycle_db):
    from database import db
    from bot.publication_outbox import enqueue_with_cursor, pending

    event = _tp_event("TX-ROLLBACK")
    with pytest.raises(RuntimeError):
        with db.db_cursor() as cursor:
            enqueue_with_cursor(cursor, [event])
            raise RuntimeError("market update failed")
    assert pending() == []

    with db.db_cursor() as cursor:
        enqueue_with_cursor(cursor, [event])
    assert [row["signal_id"] for row in pending()] == ["TX-ROLLBACK"]


def test_outbox_backoff_and_quarantine_preserve_payload(monkeypatch, lifecycle_db):
    from database import db
    from bot.publication_outbox import enqueue, fail, pending

    monkeypatch.setenv("OUTBOX_RETRY_BASE_SECONDS", "30")
    monkeypatch.setenv("OUTBOX_RETRY_MAX_SECONDS", "3600")
    monkeypatch.setenv("OUTBOX_RETRY_MAX_ATTEMPTS", "3")
    event = _tp_event("BACKOFF-QUARANTINE")
    assert [row["signal_id"] for row in enqueue([event])] == ["BACKOFF-QUARANTINE"]

    fail(event, "temporary")
    assert pending() == []
    deferred = pending(include_deferred=True)
    assert len(deferred) == 1
    assert deferred[0]["_outbox"]["retry_due"] is False
    assert deferred[0]["_outbox"]["next_retry_at"]

    fail(event, "still broken")
    fail(event, "terminal package incomplete")
    assert pending(include_deferred=True) == []
    with db.db_cursor() as cursor:
        cursor.execute(
            "SELECT status,attempts,payload_json FROM publication_outbox WHERE event_id=?",
            ("BACKOFF-QUARANTINE:TP1",),
        )
        status, attempts, payload = cursor.fetchone()
    assert status == "QUARANTINED"
    assert attempts == 3
    assert "BACKOFF-QUARANTINE" in payload


def test_seven_hour_delayed_confirmation_uses_live_tape_not_ready_file(monkeypatch):
    import bot.messages_v7 as M
    from bot import stage_artifacts as A

    cand = _candidate("HYPE-SEVEN-HOUR", setup="TLBREAK", tf="30m")
    cand.symbol = "HYPEUSDT"
    cand.direction = "SHORT"
    cand.planned_entry = 77.7573
    cand.sl = 79.06315714285715
    _risk = cand.sl - cand.planned_entry
    targets = [cand.planned_entry - 2.5 * _risk / 3.0,
               cand.planned_entry - 2.5 * _risk * 2.0 / 3.0,
               cand.planned_entry - 2.5 * _risk]
    cand.tp1 = targets[0]
    cand.tp2 = targets[-1]
    cand.confirmed_at = "2026-10-26T21:15:13+00:00"
    cand.metadata.update({
        "technical_confirmation_complete": True,
        "stage_b_sent": True,
        "stage_b_at": "2026-10-26T20:45:48+00:00",
        "stage_b_file_id": "READY-FROZEN-FILE",
        "source_candle_open_utc": "2026-10-26T20:00:00+00:00",
        "fast_break_bar": "2026-10-26 20:45:00",
        "chart_view_tf": "30m",
        "target_ladder": {"targets": targets, "weights": [60, 20, 20],
                          "hit_index": 0},
        "confirmed_snapshot": {
            "entry": cand.planned_entry, "sl": cand.sl,
            "tp1": cand.tp1, "tp2": cand.tp2,
            "targets": targets, "weights": [60, 20, 20],
            "direction": "SHORT", "setup_code": "TLBREAK",
            "trigger_timeframe": "30m",
        },
    })
    geometry_before = (cand.planned_entry, cand.sl, cand.tp1, cand.tp2,
                       tuple(cand.metadata["target_ladder"]["targets"]))

    # 20:45 READY publication -> 03:37 confirmation publication.  The live
    # 30m tape available to the latter ends at 03:30, fourteen candles later.
    live_frame = _frame("30min", 20, "2026-10-26T18:00:00Z")
    assert pd.Timestamp(live_frame["timestamp"].iloc[-1]) == pd.Timestamp(
        "2026-10-27T03:30:00Z")
    rendered = []

    def render_once(sid, stage, frame, renderer, **kwargs):
        rendered.append((sid, stage, frame.copy(), kwargs))
        return renderer(frame), "", {"frame_last_ts": str(frame["timestamp"].iloc[-1])}

    monkeypatch.setattr(A, "render_once", render_once)
    monkeypatch.setattr(
        M, "generate_chart",
        lambda frame, candidate, **kwargs: b"FRESH-LIVE-CONFIRMATION-PNG")

    # This compatibility monkeypatch makes the old implementation fail the
    # test by returning READY's identity.  The repaired implementation has no
    # cross-stage adoption hook and therefore never calls it.
    monkeypatch.setattr(
        M, "_adopt_stranded_confirmation_snapshot",
        lambda candidate: "READY-FROZEN-FILE", raising=False)

    stage_identity = {"file_id": ""}
    execution = []
    journal = []
    announce = []

    def stage_file_id(sid, stage):
        return stage_identity["file_id"] if stage == "confirmation" else ""

    def post(owner, stage, role, chart, text, chat, **kwargs):
        execution.append((stage, role, chart, kwargs.get("file_id")))
        if chart:
            stage_identity["file_id"] = "TG-LIVE-CONFIRMATION-FILE"
        return 101, 102

    def mirror(code, kind, text, chart=None, **kwargs):
        journal.append((kind, chart, kwargs.get("file_id"), kwargs.get("stage")))
        return 201

    def publish_announce(candidate, chart, *, file_id=""):
        announce.append((chart, file_id))
        return 301

    monkeypatch.setattr(M, "CHAT_ID_EXECUTION", "execution")
    monkeypatch.setattr(M, "CHAT_ID_ADMIN", "admin")
    monkeypatch.setattr(M, "CHAT_ID_EDUCATION", "education")
    monkeypatch.setattr(M, "CHAT_ID_VIVA_SIGNALS", "journal")
    monkeypatch.setattr(M, "_stage_file_id", stage_file_id)
    monkeypatch.setattr(M, "_post_stage_chart_then_text", post)
    monkeypatch.setattr(M, "_sig_mirror", mirror)
    monkeypatch.setattr(M, "_setup_announce_channel", lambda setup: "tlbreak")
    monkeypatch.setattr(M, "tf_channel_publish_confirmed", publish_announce)
    monkeypatch.setattr(M, "_confirmed_chart_caption", lambda c: "confirmed")
    monkeypatch.setattr(M, "_setup_chain_get", lambda c: {})
    monkeypatch.setattr(M, "_setup_chain_set", lambda *a, **k: None)
    monkeypatch.setattr(M, "_telegram_message_link", lambda *a, **k: "")

    assert M.send_confirmed(cand, live_frame) is True
    assert len(rendered) == 1
    frozen = rendered[0][2]
    assert len(frozen) == len(live_frame)
    assert pd.Timestamp(frozen["timestamp"].iloc[-1]) == pd.Timestamp(
        "2026-10-27T03:30:00Z")
    assert execution == [
        ("confirmation", "execution", b"FRESH-LIVE-CONFIRMATION-PNG", "")]
    assert journal == [
        ("confirmed", None, "TG-LIVE-CONFIRMATION-FILE", "confirmation")]
    assert announce == [(None, "TG-LIVE-CONFIRMATION-FILE")]
    assert "READY-FROZEN-FILE" not in repr((execution, journal, announce))
    geometry_after = (cand.planned_entry, cand.sl, cand.tp1, cand.tp2,
                      tuple(cand.metadata["target_ladder"]["targets"]))
    assert geometry_after == geometry_before


def test_confirmed_publication_transaction_survives_candidate_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("CANDIDATE_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CANDIDATE_DB_PATH", str(tmp_path / "candidates.db"))
    import database.candidate_store as C

    C._reset_active_cache()
    C.init_candidate_store()
    cand = _candidate("HYPE-RECOVERY", status="CONFIRMED")
    cand.metadata.update({"technical_confirmation_complete": True,
                          "confirmation_sent": False})
    C.add_candidate(cand)
    C._reset_active_cache()  # process restart / cold cache

    recovered = {c.signal_id for c in C.get_active_candidates()}
    assert "HYPE-RECOVERY" in recovered
    exact = C.get_candidate("HYPE-RECOVERY")
    assert exact is not None and exact.metadata["technical_confirmation_complete"] is True

    cand.metadata["confirmation_sent"] = True
    C.update_candidate(cand, status="CONFIRMED")
    assert "HYPE-RECOVERY" not in {c.signal_id for c in C.get_active_candidates()}
