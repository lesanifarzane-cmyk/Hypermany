"""Hourly setup cadence: atomic five-slot books plus score-10 bypass."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from analysis.publication_cadence import (
    NORMAL_PUBLICATIONS_PER_HOUR,
    cadence_snapshot,
    commit_publication,
    release_publication,
    reserve_publication,
)


@pytest.fixture(autouse=True)
def _isolated_kv(tmp_path, monkeypatch):
    monkeypatch.setenv("CANDIDATE_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CANDIDATE_DB_PATH", str(tmp_path / "cadence.sqlite"))
    from database import bot_kv
    bot_kv._reset_cache()
    # Create/commit the table before the thread race so the test measures the
    # row lock, not concurrent first-use schema creation.
    assert bot_kv.set_json("cadence-test-ready", {"ok": True}) is True
    yield
    bot_kv._reset_cache()


def _subject(signal_id: str, setup: str = "PINVAL", score=9):
    return {
        "signal_id": signal_id,
        "setup_code": setup,
        "score": score,
        "metadata": {},
    }


def _at(hour: int, minute: int = 5):
    return datetime(2026, 10, 19, hour, minute, tzinfo=timezone.utc)


def test_atomic_race_grants_exactly_five_normal_slots():
    now = _at(7)

    def attempt(index):
        subject = _subject(f"race-{index}")
        return subject, reserve_publication(subject, "alert", now=now)

    with ThreadPoolExecutor(max_workers=16) as pool:
        outcomes = list(pool.map(attempt, range(40)))

    winners = [(subject, reservation) for subject, reservation in outcomes
               if reservation.allowed]
    assert len(winners) == NORMAL_PUBLICATIONS_PER_HOUR == 5
    assert all(r.reason == "RESERVED" for _, r in winners)
    assert all(not r.bypassed for _, r in winners)

    for subject, reservation in winners:
        assert commit_publication(subject, reservation) is True
    snapshot = cadence_snapshot("PINVAL", "alert", now=now)
    assert snapshot["used"] == 5
    assert len(snapshot["committed"]) == 5
    assert snapshot["pending"] == {}


def test_counter_resets_on_the_next_utc_clock_hour():
    first = _at(8, 59)
    for index in range(5):
        subject = _subject(f"h1-{index}")
        reservation = reserve_publication(subject, "alert", now=first)
        assert reservation.allowed is True
        assert commit_publication(subject, reservation) is True

    assert reserve_publication(_subject("h1-sixth"), "alert", now=first).reason \
        == "HOURLY_NORMAL_CAP"

    second = first + timedelta(minutes=1)
    next_hour = reserve_publication(_subject("h2-first"), "alert", now=second)
    assert next_hour.allowed is True
    assert next_hour.hour_tag != first.strftime("%Y-%m-%dT%H")


def test_each_setup_and_publication_kind_has_its_own_book():
    now = _at(11)
    for index in range(5):
        subject = _subject(f"pin-{index}", "PINVAL")
        reservation = reserve_publication(subject, "alert", now=now)
        assert reservation.allowed
        assert commit_publication(subject, reservation)

    assert not reserve_publication(
        _subject("pin-sixth", "PINVAL"), "alert", now=now).allowed
    assert reserve_publication(
        _subject("alb-first", "ALBROX"), "alert", now=now).allowed
    assert reserve_publication(
        _subject("pin-confirm-first", "PINVAL"), "confirmation", now=now).allowed


def test_score_ten_bypasses_a_full_book_without_consuming_a_slot():
    now = _at(14)
    for index in range(5):
        subject = _subject(f"normal-{index}", score=9)
        reservation = reserve_publication(subject, "confirmation", now=now)
        assert reservation.allowed
        assert commit_publication(subject, reservation)

    blocked = reserve_publication(
        _subject("normal-sixth", score=9), "confirmation", now=now)
    assert blocked.allowed is False
    assert blocked.reason == "HOURLY_NORMAL_CAP"

    exceptional = reserve_publication(
        _subject("score-ten", score=10), "confirmation", now=now)
    assert exceptional.allowed is True
    assert exceptional.bypassed is True
    assert exceptional.reason == "SCORE10_BYPASS"
    assert commit_publication(_subject("score-ten", score=10), exceptional) is True

    # Invalid scores are never promoted into the exceptional lane.
    invalid = reserve_publication(
        _subject("invalid-score", score=float("nan")), "confirmation", now=now)
    assert invalid.allowed is False
    assert invalid.bypassed is False
    snapshot = cadence_snapshot("PINVAL", "confirmation", now=now)
    assert snapshot["used"] == 5
    assert snapshot["bypassed"] == 1


def test_score_ten_still_has_an_atomic_same_signal_claim():
    now = _at(15)

    def attempt(_index):
        subject = _subject("same-score-ten", score=10)
        return reserve_publication(subject, "alert", now=now)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, range(2)))
    assert sum(reservation.allowed for reservation in outcomes) == 1
    winner = next(reservation for reservation in outcomes if reservation.allowed)
    assert winner.bypassed is True
    assert winner.reason == "SCORE10_BYPASS"
    assert next(reservation for reservation in outcomes if not reservation.allowed).reason \
        == "PUBLICATION_IN_FLIGHT"
    assert cadence_snapshot("PINVAL", "alert", now=now)["used"] == 0


def test_receipt_free_failure_releases_the_slot_for_retry():
    now = _at(16)
    failed_subject = _subject("failed")
    failed = reserve_publication(failed_subject, "alert", now=now)
    assert failed.allowed
    assert release_publication(failed_subject, failed) is True

    winners = []
    for index in range(5):
        subject = _subject(f"replacement-{index}")
        reservation = reserve_publication(subject, "alert", now=now)
        winners.append(reservation)
        assert reservation.allowed
    assert cadence_snapshot("PINVAL", "alert", now=now)["used"] == 5


def test_partial_publication_retry_reuses_its_original_hour_slot():
    first_hour = _at(18)
    subject = _subject("partial")
    first = reserve_publication(subject, "confirmation", now=first_hour)
    assert first.allowed
    assert commit_publication(subject, first)

    retry = reserve_publication(
        subject, "confirmation", now=first_hour + timedelta(hours=3))
    assert retry.allowed is True
    assert retry.idempotent is True
    assert retry.hour_tag == first.hour_tag
    assert retry.reason == "ALREADY_COMMITTED"
    assert cadence_snapshot(
        "PINVAL", "confirmation", now=first_hour + timedelta(hours=3))["used"] == 0


def test_receipt_free_pending_retry_crossing_hour_uses_the_new_book():
    first_hour = _at(20)
    subject = _subject("pending-cross-hour")
    first = reserve_publication(subject, "alert", now=first_hour)
    assert first.allowed

    retry = reserve_publication(subject, "alert", now=first_hour + timedelta(hours=1))
    assert retry.allowed
    assert retry.hour_tag != first.hour_tag
    assert retry.token != first.token
    assert cadence_snapshot(
        "PINVAL", "alert", now=first_hour + timedelta(hours=1))["used"] == 1


def test_confirmation_wrapper_blocks_sixth_but_calls_sender_for_score_ten(monkeypatch):
    import main

    now = datetime.now(timezone.utc)
    for index in range(5):
        subject = _subject(f"wrapper-fill-{index}", setup="TECHCLASSIC")
        reservation = reserve_publication(subject, "confirmation", now=now)
        assert reservation.allowed
        assert commit_publication(subject, reservation)

    calls = []
    monkeypatch.setattr(main, "send_confirmed",
                        lambda candidate, frame: calls.append(candidate.signal_id) or True)
    normal = SimpleNamespace(
        signal_id="wrapper-sixth", setup_code="TECHCLASSIC", score=9,
        metadata={},
    )
    assert main._send_confirmed_with_cadence(normal, None) is False
    assert calls == []

    exceptional = SimpleNamespace(
        signal_id="wrapper-score10", setup_code="TECHCLASSIC", score=10,
        metadata={},
    )
    assert main._send_confirmed_with_cadence(exceptional, None) is True
    assert calls == ["wrapper-score10"]
