"""Regression law: only score 9/10 may cross a public signal boundary."""
from __future__ import annotations

from datetime import datetime, timezone

from analysis.models import SignalCandidate


def _candidate(score=9, signal_id="SCORE-FLOOR-1"):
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


def test_policy_fails_closed_for_missing_invalid_and_every_sub_nine_score():
    from analysis.publication_policy import publication_decision

    assert publication_decision({"score": 9}, stage="alert").allowed is True
    assert publication_decision({"score": 10}, stage="confirmation").allowed is True
    for subject in ({}, {"score": None}, {"score": "nan"}, {"score": 8.999},
                    {"score": 8}, {"score": 7}, {"score": 6}, {"score": 0}):
        decision = publication_decision(subject, stage="alert")
        assert decision.allowed is False
        assert decision.minimum == 9


def test_techclassic_15m_is_private_until_post_confirmation_golden(monkeypatch):
    from analysis.publication_policy import publication_decision
    from analysis.setup_timeframes import mark_techclassic_private_15m

    candidate = _candidate(score=9, signal_id="TC15-PRIVATE-GOLDEN")
    candidate.setup_code = "TECHCLASSIC"
    candidate.setup_name = "TECHCLASSIC"
    candidate.trigger_timeframe = "15m"
    candidate.status = "QUALITY_HOLD"
    assert mark_techclassic_private_15m(candidate) is True

    assert publication_decision(
        candidate, stage="private_admission").allowed is True
    alert = publication_decision(candidate, stage="alert")
    assert alert.allowed is False
    assert alert.reason == "TECHCLASSIC_15M_PRIVATE_NOT_GOLDEN"
    assert publication_decision(candidate, stage="confirmation").allowed is False

    candidate.metadata["signal_tier"] = "GOLDEN"
    assert publication_decision(candidate, stage="confirmation").allowed is True
    # Before the atomic confirmation owns a receipt, no update/cancel card can
    # become the private chain's accidental first public message.
    assert publication_decision(candidate, stage="update").allowed is False
    candidate.metadata["confirmation_chart_message_id"] = 501
    assert publication_decision(candidate, stage="update").allowed is True

    # One restart-only switch restores the old ordinary 15m publication path.
    monkeypatch.setenv("VIVA_TECHCLASSIC_15M_GOLDEN_ONLY", "0")
    candidate.metadata.pop("confirmation_chart_message_id", None)
    candidate.metadata.pop("signal_tier", None)
    assert publication_decision(candidate, stage="alert").allowed is True


def test_existing_public_techclassic_15m_chain_is_grandfathered_but_no_new_alert():
    from analysis.publication_policy import publication_decision

    candidate = _candidate(score=9, signal_id="TC15-GRANDFATHER")
    candidate.setup_code = "TECHCLASSIC"
    candidate.trigger_timeframe = "15m"
    candidate.metadata["public_code"] = "VIVA-TECE-T000001"
    assert publication_decision(candidate, stage="alert").allowed is False
    assert publication_decision(candidate, stage="confirmation").allowed is True
    assert publication_decision(candidate, stage="verdict").allowed is True


def test_tehran_clock_is_diagnostic_and_score_nine_is_valid_at_all_times(monkeypatch):
    from analysis.publication_policy import (
        publication_decision, score10_window_active,
    )

    monkeypatch.setenv("VIVA_SCORE10_WINDOW_ENABLED", "1")
    monkeypatch.setenv("VIVA_SCORE10_WINDOW_TZ", "Asia/Tehran")
    # Tehran is UTC+03:30 on these dates: 18:30 UTC == 22:00 local,
    # 08:30 UTC == 12:00 local. The clock remains observable, but may not
    # convert the permanent 9/10 publication law into a score-10-only window.
    before = datetime(2026, 10, 19, 18, 29, tzinfo=timezone.utc)
    start = datetime(2026, 10, 19, 18, 30, tzinfo=timezone.utc)
    morning = datetime(2026, 10, 20, 5, 0, tzinfo=timezone.utc)
    noon = datetime(2026, 10, 20, 8, 30, tzinfo=timezone.utc)
    assert score10_window_active(before) is False
    assert score10_window_active(start) is True
    assert score10_window_active(morning) is True
    assert score10_window_active(noon) is False

    for instant in (before, start, morning, noon):
        for stage in ("alert", "spot_watch", "approach", "ready",
                      "confirmation", "tp1", "verdict"):
            allowed = publication_decision({"score": 9}, stage=stage, now=instant)
            assert allowed.allowed is True
            assert allowed.minimum == 9
            blocked = publication_decision({"score": 8}, stage=stage, now=instant)
            assert blocked.allowed is False
            assert blocked.minimum == 9

    # Durable markers from the retired score-10 window cannot keep a genuine
    # score-9 row private after cut-over.
    watched = {"score": 9, "metadata": {"score10_watch_only": True}}
    assert publication_decision(watched, stage="ready", now=start).allowed
    held = {"score": 9, "metadata": {"score10_window_hold": True}}
    assert publication_decision(held, stage="alert", now=noon).allowed
    assert publication_decision(held, stage="confirmation", now=start).allowed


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
    assert settings.educational_min_score == 9
    assert settings.execution_min_score == 9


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
    assert spot.build_spot_alert_candidate(item).score == 9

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
