"""Regression guards for bounded confirmation-publication retries."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace


def _candidate(metadata=None):
    return SimpleNamespace(
        signal_id="viva-backoff-1",
        symbol="SOLUSDT",
        setup_code="PINVAL",
        trigger_timeframe="2h",
        status="APPROACHING",
        expires_at="2099-01-01T00:00:00+00:00",
        approaching_sent=True,
        metadata=dict(metadata or {}),
    )


def test_confirmation_publication_retry_is_exponential_and_bounded(monkeypatch):
    import main

    monkeypatch.setattr(main, "_CONFIRM_PUBLISH_BACKOFF_BASE_SECONDS", 60)
    monkeypatch.setattr(main, "_CONFIRM_PUBLISH_BACKOFF_MAX_SECONDS", 1800)
    candidate = _candidate()

    delays = [main._defer_confirmation_publication(candidate, "no native frame")
              for _ in range(8)]

    assert delays == [60, 120, 240, 480, 960, 1800, 1800, 1800]
    assert candidate.metadata["publication_retry_attempts"] == 8
    assert candidate.metadata["publication_last_error"] == "no native frame"
    assert main._publication_retry_due(candidate) is False

    candidate.metadata["publication_retry_after"] = (
        datetime.now(timezone.utc) - timedelta(seconds=1)
    ).isoformat()
    assert main._publication_retry_due(candidate) is True

    main._clear_confirmation_publication_retry(candidate)
    assert main._publication_retry_due(candidate) is True
    assert not any(key.startswith("publication_retry_")
                   for key in candidate.metadata)
    assert "publication_last_attempt_at" not in candidate.metadata
    assert "publication_last_error" not in candidate.metadata


def test_backed_off_confirmation_skips_market_and_telegram_work(monkeypatch):
    import main

    candidate = _candidate({
        "technical_confirmation_complete": True,
        "confirmation_sent": False,
        "publication_pending": True,
        "publication_retry_after": (
            datetime.now(timezone.utc) + timedelta(minutes=20)
        ).isoformat(),
    })

    monkeypatch.setattr(main, "get_active_candidates", lambda: [candidate])
    monkeypatch.setattr(main, "is_expired", lambda _candidate: False)

    touched = []
    monkeypatch.setattr(
        main, "_candidate_market_frames",
        lambda _candidates: touched.append("frames") or {})
    monkeypatch.setattr(
        main, "_live_price_map",
        lambda: touched.append("prices") or {})

    stats = main.monitor_candidates()

    assert stats["active"] == 1
    assert stats["publish_backoff"] == 1
    assert touched == []


def test_terminal_publication_is_operator_owned_and_never_hot_replayed(monkeypatch):
    import main

    candidate = _candidate({
        "technical_confirmation_complete": True,
        "confirmation_sent": False,
        "publication_pending": True,
        "publication_terminal": True,
        "publication_terminal_state": "QUARANTINED",
    })
    monkeypatch.setattr(main, "get_active_candidates", lambda: [candidate])
    monkeypatch.setattr(main, "is_expired", lambda _candidate: False)

    touched = []
    monkeypatch.setattr(
        main, "_candidate_market_frames",
        lambda _candidates: touched.append("frames") or {})
    monkeypatch.setattr(
        main, "_live_price_map",
        lambda: touched.append("prices") or {})

    stats = main.monitor_candidates()

    assert stats["publish_terminal"] == 1
    assert touched == []


def test_unknown_telegram_outcome_stamps_candidate_terminal(monkeypatch):
    import bot.messages_v7 as messages
    import database.publication_state as publication_state
    import bot.stage_artifacts as artifacts

    candidate = _candidate()
    claim = SimpleNamespace(
        committed=False, acquired=True, state="RESERVED", outcome="ACQUIRED",
        photo_message_id=0, text_message_id=0,
    )
    uncertain = []

    monkeypatch.setattr(messages, "_publication_score_gate", lambda *_a, **_k: True)
    monkeypatch.setattr(messages, "_stage_file_id", lambda *_a, **_k: "file-1")
    monkeypatch.setattr(messages, "_send_photo_file_id", lambda *_a, **_k: 0)
    monkeypatch.setattr(publication_state, "claim_publication", lambda *_a, **_k: claim)
    monkeypatch.setattr(publication_state, "mark_sending", lambda *_a, **_k: True)
    monkeypatch.setattr(
        publication_state, "mark_uncertain",
        lambda _claim, reason, **_kw: uncertain.append(reason) or True)
    monkeypatch.setattr(publication_state, "mark_retryable", lambda *_a, **_k: True)
    monkeypatch.setattr(publication_state, "record_partial", lambda *_a, **_k: True)
    monkeypatch.setattr(publication_state, "commit_publication", lambda *_a, **_k: True)
    monkeypatch.setattr(artifacts, "get_delivery", lambda *_a, **_k: None)

    assert messages._post_stage_chart_then_text(
        candidate, "confirmation", "announce", None, "text", "-1001",
        file_id="file-1") == (0, 0)

    assert uncertain == ["photo send returned no receipt"]
    assert candidate.metadata["publication_terminal"] is True
    assert candidate.metadata["publication_terminal_state"] == "UNCERTAIN"
    assert candidate.metadata["publication_terminal_stage"] == "confirmation"
    assert candidate.metadata["publication_terminal_role"] == "announce"
