"""Regression law: no public signal publication below score 8."""
from __future__ import annotations

from datetime import datetime, timezone

from analysis.models import SignalCandidate


def _candidate(score=8, signal_id="SCORE-FLOOR-1"):
    now = datetime(2026, 10, 19, tzinfo=timezone.utc).isoformat()
    return SignalCandidate(
        signal_id=signal_id, symbol="BNBUSDT", style="SWING",
        setup_code="PINVAL", setup_name="PINVAL", strategy_fa="test",
        direction="LONG", score=score, status="EDUCATIONAL",
        entry_zone_bottom=99.0, entry_zone_top=100.0, planned_entry=100.0,
        sl=95.0, tp1=105.0, tp2=110.0, rr_tp1=1.0, rr_tp2=2.0,
        bias="BULLISH", trigger_timeframe="1h", created_at=now,
        metadata={},
    )


def test_policy_fails_closed_for_missing_invalid_and_sub_eight_scores():
    from analysis.publication_policy import publication_decision

    assert publication_decision({"score": 8}, stage="alert").allowed is True
    assert publication_decision({"score": 10}, stage="confirmation").allowed is True
    for subject in ({}, {"score": None}, {"score": "nan"}, {"score": 7.999},
                    {"score": 7}, {"score": 6}, {"score": 0}):
        assert publication_decision(subject, stage="alert").allowed is False


def test_tehran_quiet_window_allows_watch_but_requires_ten_for_activation(monkeypatch):
    from analysis.publication_policy import (
        publication_decision, score10_window_active,
    )

    monkeypatch.setenv("VIVA_SCORE10_WINDOW_ENABLED", "1")
    monkeypatch.setenv("VIVA_SCORE10_WINDOW_TZ", "Asia/Tehran")
    # Tehran is UTC+03:30 on these dates: 18:30 UTC == 22:00 local,
    # 08:30 UTC == 12:00 local.
    before = datetime(2026, 10, 19, 18, 29, tzinfo=timezone.utc)
    start = datetime(2026, 10, 19, 18, 30, tzinfo=timezone.utc)
    morning = datetime(2026, 10, 20, 5, 0, tzinfo=timezone.utc)
    noon = datetime(2026, 10, 20, 8, 30, tzinfo=timezone.utc)
    assert score10_window_active(before) is False
    assert score10_window_active(start) is True
    assert score10_window_active(morning) is True
    assert score10_window_active(noon) is False

    # Score 8/9 may publish only the initial public WATCH.
    assert publication_decision({"score": 9}, stage="alert", now=start).allowed
    assert publication_decision({"score": 9}, stage="spot_watch", now=morning).allowed
    for stage in ("approach", "ready", "confirmation"):
        blocked = publication_decision({"score": 9}, stage=stage, now=start)
        assert blocked.allowed is False
        assert blocked.minimum == 10
        assert blocked.reason == "SCORE_BELOW_SCORE10_WINDOW"
    assert publication_decision({"score": 10}, stage="confirmation", now=start).allowed

    # Position-management traffic always gets through the time law.
    assert publication_decision({"score": 8}, stage="tp1", now=morning).allowed
    assert publication_decision({"score": 8}, stage="verdict", now=morning).allowed

    # A public score-8/9 watch does not activate merely because noon arrives.
    # Its durable watch-only marker requires a genuine score-10 upgrade.
    watched = {"score": 9, "metadata": {"score10_watch_only": True}}
    after_noon = publication_decision(watched, stage="ready", now=noon)
    assert after_noon.allowed is False
    assert after_noon.minimum == 10
    assert after_noon.reason == "SCORE10_WATCH_ONLY_BELOW_REQUIRED"
    watched["score"] = 10
    assert publication_decision(watched, stage="ready", now=noon).allowed

    # Pre-cutover private holders remain recoverable only after a real upgrade.
    held = {"score": 9, "metadata": {"score10_window_hold": True}}
    held_after_noon = publication_decision(held, stage="alert", now=noon)
    assert held_after_noon.allowed is False
    assert held_after_noon.reason == "PRIVATE_SCORE10_HOLD_HAS_NO_PUBLIC_CHAIN"
    held["score"] = 10
    assert publication_decision(held, stage="alert", now=noon).allowed

    # A never-public private holder must also expire silently. Once an initial
    # receipt exists, cancellation/TP/stop messages remain unrestricted.
    private = {"score": 9, "metadata": {"score10_window_hold": True}}
    assert not publication_decision(private, stage="verdict", now=noon).allowed
    private["metadata"]["education_message_id"] = 123
    assert publication_decision(private, stage="verdict", now=noon).allowed


def test_unposted_but_staged_confirmation_remains_recoverable():
    from database.candidate_store import _candidate_needs_publication

    orphan = _candidate(score=10, signal_id="STAGED-UNPOSTED-RECOVERY")
    orphan.status = "UNPOSTED"
    orphan.metadata.update({
        "technical_confirmation_complete": True,
        "persistence_staged": True,
        "publication_pending": True,
    })
    assert _candidate_needs_publication(orphan) is True
    orphan.metadata["confirmation_sent"] = True
    assert _candidate_needs_publication(orphan) is False
    orphan.metadata["confirmation_sent"] = False
    orphan.status = "CANCELLED"
    assert _candidate_needs_publication(orphan) is False


def test_environment_cannot_lower_either_publication_floor(monkeypatch):
    from config import Settings

    monkeypatch.setenv("EDUCATIONAL_MIN_SCORE", "1")
    monkeypatch.setenv("EXECUTION_MIN_SCORE", "2")
    settings = Settings.from_env()
    assert settings.educational_min_score == 8
    assert settings.execution_min_score == 8


def test_initial_and_confirmation_boundaries_have_no_side_effect_below_floor(monkeypatch):
    import bot.messages_v7 as messages
    import analysis.publication_freshness as freshness

    monkeypatch.setattr(messages, "_stamp_source_candle", lambda *a, **k: None)
    monkeypatch.setattr(freshness, "initial_publication_freshness",
                        lambda *a, **k: (True, {}))
    calls = []
    monkeypatch.setattr(messages, "send_signal_separator",
                        lambda *a, **k: calls.append("separator") or 1)
    monkeypatch.setattr(messages, "send_message",
                        lambda *a, **k: calls.append("message") or 2)
    monkeypatch.setattr(messages, "_stage_chart",
                        lambda *a, **k: calls.append("chart") or (b"png", ""))

    low = _candidate(score=7)
    assert messages.send_educational_setup(low, None) is False
    assert messages.send_confirmed(low, None) is False
    assert calls == []


def test_low_level_stage_delivery_rejects_low_score_before_receipt_lookup(monkeypatch):
    import bot.messages_v7 as messages
    import bot.stage_artifacts as artifacts

    touched = []
    monkeypatch.setattr(artifacts, "get_delivery",
                        lambda *a, **k: touched.append("lookup") or {})
    assert messages._post_stage_chart_then_text(
        _candidate(score=6), "alert", "education", b"png", "text", "-100") == (0, 0)
    assert touched == []


def test_spot_watch_builder_is_scored_and_boundary_rechecks_it(monkeypatch):
    import analysis.spot_engine as spot
    import bot.messages_v7 as messages

    item = {
        "symbol": "ADAUSDT", "tf": "4h", "stage": "TOUCH",
        "close": 1.0, "edge": 1.01, "atr": 0.02,
        "pattern": "TRENDLINE", "pattern_commands": [],
    }
    assert spot.build_spot_alert_candidate(item).score == 8

    low = _candidate(score=0, signal_id="SPOT-LOW")
    monkeypatch.setattr(spot, "build_spot_alert_candidate", lambda item: low)
    monkeypatch.setattr(messages, "CHAT_ID_SPOT", "-100")
    calls = []
    monkeypatch.setattr(messages, "send_message",
                        lambda *a, **k: calls.append("message") or 1)
    monkeypatch.setattr(messages, "send_photo",
                        lambda *a, **k: calls.append("photo") or 1)
    assert messages.send_spot_alert(item, chart=b"png") is False
    assert calls == []
