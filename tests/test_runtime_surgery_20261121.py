"""Surgical regressions for the runtime/write/link audit of 2026-11-21."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd

from analysis.models import SignalCandidate


def _candidate(signal_id: str = "viva-surgery-1", *, setup: str = "ALBROX") -> SignalCandidate:
    now = datetime.now(timezone.utc)
    return SignalCandidate(
        signal_id=signal_id,
        symbol="SOLUSDT",
        style="DAYTRADE",
        setup_code=setup,
        setup_name="surgical probe",
        strategy_fa="surgical probe",
        direction="LONG",
        score=9,
        status="QUALITY_HOLD",
        entry_zone_bottom=99.0,
        entry_zone_top=100.0,
        planned_entry=100.5,
        sl=98.0,
        tp1=103.0,
        tp2=106.0,
        rr_tp1=1.5,
        rr_tp2=3.0,
        bias="BULLISH",
        trigger_timeframe="15m",
        metadata={"atr": 1.0},
        created_at=now.isoformat(timespec="seconds"),
        expires_at=(now + timedelta(hours=8)).isoformat(timespec="seconds"),
    )


def test_naming_adapter_passes_native_frame_per_candidate_and_skips_techclassic(monkeypatch):
    import analysis.pattern_naming as naming
    from analysis.quality_engine import _apply_pattern_naming

    frame = pd.DataFrame({"close": range(50)})
    calls = []

    def fake_name(candidate, native_frame, setup_code=""):
        calls.append((candidate.signal_id, native_frame, setup_code))
        return {"written": True, "slug": "TRENDLINE"}

    monkeypatch.setattr(naming, "name_candidate", fake_name)

    class Bundle:
        def get(self, timeframe):
            assert timeframe == "15m"
            return frame

    albrox = SimpleNamespace(signal_id="A", setup_code="ALBROX",
                             trigger_timeframe="15m", metadata={})
    tlbreak = SimpleNamespace(signal_id="T", setup_code="TLBREAK",
                              trigger_timeframe="15m", metadata={})
    techclassic = SimpleNamespace(signal_id="TC", setup_code="TECHCLASSIC",
                                  trigger_timeframe="15m", metadata={"untouched": True})

    _apply_pattern_naming(Bundle(), [albrox, techclassic, tlbreak])

    assert [(sid, setup) for sid, _frame, setup in calls] == [
        ("A", "ALBROX"), ("T", "TLBREAK")]
    assert all(native_frame is frame for _sid, native_frame, _setup in calls)
    assert albrox.metadata["pattern_naming"]["written"] is True
    assert tlbreak.metadata["pattern_naming"]["slug"] == "TRENDLINE"
    assert techclassic.metadata == {"untouched": True}


def test_tohom_live_watermarks_do_not_rewrite_candidate_on_routine_reject(monkeypatch):
    import analysis.tohom as tohom
    import main

    candidate = _candidate()
    candidate.metadata["tohom_last_sub_bar"] = "2026-01-01 00:00:00"
    frames = []
    start = pd.Timestamp("2026-11-21 00:00:00")
    for shift in (0, 1):
        ts = pd.date_range(start + pd.Timedelta(minutes=shift), periods=30, freq="1min")
        frames.append(pd.DataFrame({
            "timestamp": ts,
            "open": [100.0] * 30,
            "high": [101.0] * 30,
            "low": [99.0] * 30,
            "close": [100.5] * 30,
            "volume": [10.0] * 30,
        }))
    fetches = []

    def fake_klines(*_args, **_kwargs):
        fetches.append(1)
        return frames[min(len(fetches) - 1, len(frames) - 1)]

    def fake_evaluate(cand, closed, sub_tf=None):
        cand.metadata["tohom_last_sub_bar"] = str(closed["timestamp"].iloc[-1])[:19]
        cand.metadata["last_reject_code"] = "TOHOM_VOL"
        cand.metadata["tohom_last_reject"] = "TOHOM_VOL"
        return False, cand, "routine volume reject"

    monkeypatch.setattr(main, "get_klines", fake_klines)
    monkeypatch.setattr(tohom, "tohom_frame_tf", lambda _candidate: "1d")
    monkeypatch.setattr(tohom, "evaluate_tohom_confirmation", fake_evaluate)
    main._TOHOM_FETCH_BARS.clear()
    main._TOHOM_CLOSED_BARS.clear()

    ok, _, _ = main._r62_tohom_attempt(candidate, 0.0, {})
    assert ok is False
    assert candidate.metadata["tohom_last_sub_bar"] == "2026-01-01 00:00:00"
    assert "tohom_fetch_bar" not in candidate.metadata
    assert candidate.metadata["last_reject_code"] == "TOHOM_VOL"

    fingerprint = main._candidate_persist_fingerprint(candidate)
    # Simulate the next scheduling bucket with a genuinely newer closed bar.
    # The reject diagnosis is unchanged, so no durable candidate field changes.
    main._TOHOM_FETCH_BARS.clear()
    ok, _, _ = main._r62_tohom_attempt(candidate, 0.0, {})
    assert ok is False
    assert len(fetches) == 2
    assert main._candidate_persist_fingerprint(candidate) == fingerprint


def test_candidate_fingerprint_ignores_only_cas_version_and_transition_is_noop(monkeypatch):
    import main

    candidate = _candidate()
    baseline = main._candidate_persist_fingerprint(candidate)
    candidate.lifecycle_version = 99
    assert main._candidate_persist_fingerprint(candidate) == baseline

    writes = []
    monkeypatch.setattr(main, "update_candidate",
                        lambda _candidate: writes.append(_candidate.signal_id) or True)
    fingerprints = {candidate.signal_id: baseline}
    assert main._persist_candidate_transition(candidate, fingerprints) is False
    assert writes == []

    candidate.metadata["stage_a_sent"] = True
    assert main._persist_candidate_transition(candidate, fingerprints) is True
    assert writes == [candidate.signal_id]
    # Refreshing the pass-local baseline prevents the end-of-pass double write.
    candidate.lifecycle_version += 1
    assert main._persist_candidate_transition(candidate, fingerprints) is False
    assert writes == [candidate.signal_id]


def test_stage_package_keeps_photo_standalone_and_text_on_parent(monkeypatch):
    import bot.messages_v7 as messages
    import bot.stage_artifacts as artifacts
    import database.publication_state as publication_state

    candidate = _candidate("viva-chain-1")
    claim = SimpleNamespace(
        committed=False, acquired=True, state="RESERVED", outcome="ACQUIRED",
        photo_message_id=0, text_message_id=0,
    )
    replies = {}

    monkeypatch.setattr(messages, "_publication_score_gate", lambda *_a, **_k: True)
    monkeypatch.setattr(publication_state, "claim_publication", lambda *_a, **_k: claim)
    monkeypatch.setattr(publication_state, "mark_sending", lambda *_a, **_k: True)
    monkeypatch.setattr(publication_state, "mark_retryable", lambda *_a, **_k: True)
    monkeypatch.setattr(publication_state, "mark_uncertain", lambda *_a, **_k: True)
    monkeypatch.setattr(publication_state, "record_partial", lambda *_a, **_k: True)
    monkeypatch.setattr(publication_state, "commit_publication", lambda *_a, **_k: True)
    monkeypatch.setattr(artifacts, "get_delivery", lambda *_a, **_k: None)
    monkeypatch.setattr(artifacts, "record_delivery", lambda *_a, **_k: True)

    def photo(_file_id, _chat, **kwargs):
        replies["photo"] = kwargs.get("reply_to_message_id")
        return 101

    def text(_text, _chat, **kwargs):
        replies["text"] = kwargs.get("reply_to_message_id")
        return 102

    monkeypatch.setattr(messages, "_send_photo_file_id", photo)
    monkeypatch.setattr(messages, "send_message", text)

    assert messages._post_stage_chart_then_text(
        candidate, "ready", "execution", None, "ready text", "-1001",
        reply_to=77, file_id="FILE-READY") == (101, 102)
    assert replies == {"photo": None, "text": 77}


def test_stage_package_rolls_back_known_photo_when_receipt_write_raises(monkeypatch):
    import bot.messages_v7 as messages
    import bot.stage_artifacts as artifacts
    import database.publication_state as publication_state

    candidate = _candidate("viva-receipt-deadlock")
    claim = SimpleNamespace(
        committed=False, acquired=True, state="RESERVED", outcome="ACQUIRED",
        photo_message_id=0, text_message_id=0,
    )
    deleted, retryable = [], []

    monkeypatch.setattr(messages, "_publication_score_gate", lambda *_a, **_k: True)
    monkeypatch.setattr(publication_state, "claim_publication", lambda *_a, **_k: claim)
    monkeypatch.setattr(publication_state, "mark_sending", lambda *_a, **_k: True)
    monkeypatch.setattr(publication_state, "mark_uncertain", lambda *_a, **_k: True)
    monkeypatch.setattr(publication_state, "mark_retryable",
                        lambda _claim, reason: retryable.append(reason) or True)
    monkeypatch.setattr(publication_state, "record_partial",
                        lambda *_a, **_k: (_ for _ in ()).throw(
                            RuntimeError("deadlock detected")))
    monkeypatch.setattr(artifacts, "get_delivery", lambda *_a, **_k: None)
    monkeypatch.setattr(messages, "_send_photo_file_id", lambda *_a, **_k: 201)
    monkeypatch.setattr(messages, "send_message",
                        lambda *_a, **_k: (_ for _ in ()).throw(
                            AssertionError("text must not send without photo receipt")))
    monkeypatch.setattr(messages, "delete_messages_outcome",
                        lambda chat, ids: deleted.append((chat, ids))
                        or {"ok": True, "status": "DELETED"})

    assert messages._post_stage_chart_then_text(
        candidate, "confirmation", "execution", None, "confirmed", "-1001",
        file_id="FILE-CONFIRM") == (0, 0)
    assert deleted == [("-1001", [201])]
    assert retryable and "photo receipt could not be persisted" in retryable[0]


def test_stage_package_does_not_delete_receipts_adopted_by_handover(monkeypatch):
    import bot.messages_v7 as messages
    import bot.stage_artifacts as artifacts
    import database.publication_state as publication_state

    candidate = _candidate("viva-handover-package")
    owner = SimpleNamespace(
        committed=False, acquired=True, state="RESERVED", outcome="ACQUIRED",
        photo_message_id=0, text_message_id=0,
    )
    adopted = SimpleNamespace(
        committed=True, acquired=False, state="COMMITTED", outcome="COMMITTED",
        photo_message_id=301, text_message_id=302,
    )
    claims = iter((owner, adopted))
    deleted = []

    monkeypatch.setattr(messages, "_publication_score_gate", lambda *_a, **_k: True)
    monkeypatch.setattr(publication_state, "claim_publication",
                        lambda *_a, **_k: next(claims))
    monkeypatch.setattr(publication_state, "mark_sending", lambda *_a, **_k: True)
    monkeypatch.setattr(publication_state, "mark_retryable", lambda *_a, **_k: True)
    monkeypatch.setattr(publication_state, "mark_uncertain", lambda *_a, **_k: True)
    monkeypatch.setattr(publication_state, "record_partial", lambda *_a, **_k: True)
    monkeypatch.setattr(publication_state, "commit_publication", lambda *_a, **_k: False)
    monkeypatch.setattr(artifacts, "get_delivery", lambda *_a, **_k: None)
    monkeypatch.setattr(artifacts, "record_delivery", lambda *_a, **_k: True)
    monkeypatch.setattr(messages, "_send_photo_file_id", lambda *_a, **_k: 301)
    monkeypatch.setattr(messages, "send_message", lambda *_a, **_k: 302)
    monkeypatch.setattr(messages, "delete_messages_outcome",
                        lambda *_a, **_k: deleted.append(True) or {"ok": True})

    assert messages._post_stage_chart_then_text(
        candidate, "confirmation", "journal", None, "confirmed", "-1002",
        file_id="FILE-CONFIRM") == (301, 302)
    assert deleted == []


def test_lifecycle_parent_contract_and_final_always_returns_to_confirmed(monkeypatch):
    import bot.messages_v7 as messages

    receipts = {"CONFIRMED": 500, "TP1": 601, "TP2": 602,
                "TP3": 603, "STOP": 700, "TRAIL_STOP": 701}
    looked_up = []

    def exact(_signal_id, event_key, fallback=0):
        looked_up.append(event_key)
        return receipts.get(event_key, fallback)

    monkeypatch.setattr(messages, "_exact_event_message_id", exact)
    event = {"signal_id": "viva-chain-2", "pro_message_id": 499,
             "result": "WIN", "hit_index": 3}

    assert messages._ladder_reply_id(event, "TP1") == 500
    assert messages._ladder_reply_id(event, "TP2") == 601
    assert messages._ladder_reply_id(event, "TP3") == 602
    assert messages._ladder_reply_id(event, "STOP") == 500
    assert messages._final_lifecycle_anchor(event) == 500
    event.update(result="LOSS", hit_index=0)
    assert messages._final_lifecycle_anchor(event) == 500
    assert looked_up[-2:] == ["CONFIRMED", "CONFIRMED"]
