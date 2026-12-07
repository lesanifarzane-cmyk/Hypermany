"""Semantic dedupe and cross-worker publication reservation regressions."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from analysis.models import SignalCandidate


def _pattern(edge_shift=0.0):
    return {
        "type": "TRENDLINE", "law_slug": "TRENDLINE", "law_valid": True,
        "geometry_owner": "PINVAL_DETECTOR",
        "pinval_owned": True, "pin_association": True,
        "lines": [{
            "side": "HIGH", "slope": -0.1, "intercept": 110.0 + edge_shift,
            "points": [
                {"ts": "2026-10-18T00:00:00+00:00", "index": 10,
                 "price": 109.0 + edge_shift},
                {"ts": "2026-10-19T00:00:00+00:00", "index": 20,
                 "price": 108.0 + edge_shift},
            ],
            "touch_count": 4,
            "touch_evidence": [
                {"index": index, "price": 110.0 + edge_shift - 0.1 * index}
                for index in (10, 13, 17, 20)
            ],
        }],
    }


def _candidate(signal_id, *, setup="PINVAL", edge_shift=0.0):
    now = datetime(2026, 10, 19, 2, 0, tzinfo=timezone.utc)
    return SignalCandidate(
        signal_id=signal_id, symbol="BNBUSDT", style="SWING",
        setup_code=setup, setup_name=setup, strategy_fa="semantic test",
        direction="SHORT", score=9, status="EDUCATIONAL",
        entry_zone_bottom=107.8 + edge_shift,
        entry_zone_top=108.2 + edge_shift, planned_entry=108.0 + edge_shift,
        sl=111.0 + edge_shift, tp1=102.0 + edge_shift,
        tp2=98.0 + edge_shift, rr_tp1=2.0, rr_tp2=3.0,
        bias="BEARISH", trigger_timeframe="1h",
        created_at=now.isoformat(), expires_at=(now + timedelta(days=2)).isoformat(),
        metadata={
            "source_candle_close_utc": "2026-10-19T01:00:00+00:00",
            "geometry_publication_required": True,
            "geometry_owner": "PINVAL_DETECTOR",
            "owned_pattern": _pattern(edge_shift),
            "principal_geometry_locked": True,
            "viva_breakout_line": 108.0 + edge_shift,
        },
    )


def _sqlite(monkeypatch, tmp_path):
    path = tmp_path / "semantic.db"
    monkeypatch.setenv("CANDIDATE_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CANDIDATE_DB_PATH", str(path))
    from database.candidate_store import init_candidate_store
    init_candidate_store()
    return path


def test_semantic_key_ignores_display_id_and_setup_alias_but_not_geometry():
    from analysis.semantic_identity import semantic_key, semantic_payload

    first = _candidate("VIVA-PINVAL-K111111", setup="PINVAL")
    duplicate = _candidate("VIVA-PINWALL-K999999", setup="PINWALLQ")
    independent = _candidate("VIVA-PINVAL-K222222", setup="PINVAL", edge_shift=2.5)
    assert semantic_key(first) == semantic_key(duplicate)
    assert semantic_key(first) != semantic_key(independent)
    payload = semantic_payload(first)
    assert payload["patterns"][0]["lines"][0]["points"][0]["ts"].endswith("+00:00")
    assert "signal_id" not in payload


def test_candidate_insert_reserves_semantics_in_same_transaction(monkeypatch, tmp_path):
    _sqlite(monkeypatch, tmp_path)
    from database.candidate_store import add_candidate

    first = _candidate("SEMANTIC-A", setup="PINVAL")
    duplicate = _candidate("SEMANTIC-B", setup="PINWALLQ")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(add_candidate, (first, duplicate)))
    assert sorted(results) == [False, True]


def test_publication_claim_is_atomic_and_destination_aware(monkeypatch, tmp_path):
    _sqlite(monkeypatch, tmp_path)
    from database.publication_state import claim_publication, clear_for_tests

    clear_for_tests()
    candidate = _candidate("CLAIM-A")
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(pool.map(
            lambda _: claim_publication(candidate, "alert", "education", "-100A"),
            range(8)))
    assert sum(claim.acquired for claim in claims) == 1
    assert all(claim.outcome in {"ACQUIRED", "BUSY"} for claim in claims)

    # The same semantic publication is independently allowed in another
    # required channel/role, but not twice in the same destination.
    other = claim_publication(candidate, "alert", "execution", "-100B")
    assert other.acquired is True


def test_schema_ddl_runs_once_outside_hot_delivery_transactions(
        monkeypatch, tmp_path):
    _sqlite(monkeypatch, tmp_path)
    import database.publication_state as state

    creates = []
    real_create = state._create_table

    def counted_create(conn):
        creates.append(True)
        return real_create(conn)

    monkeypatch.setattr(state, "_create_table", counted_create)
    state.clear_for_tests()  # fresh SQLite namespace: one committed DDL pass
    candidate = _candidate("DDL-ONCE")
    claim = state.claim_publication(
        candidate, "confirmation", "execution", "-100DDL")
    assert claim.acquired
    assert state.mark_sending(claim)
    assert state.record_partial(claim, photo_message_id=71)
    assert state.record_partial(claim, text_message_id=72)
    assert state.commit_publication(
        claim, photo_message_id=71, text_message_id=72)
    assert creates == [True]


def test_schema_probe_transient_failure_never_falls_into_ddl(monkeypatch):
    from contextlib import contextmanager
    import pytest
    import database.publication_state as state

    @contextmanager
    def broken_connection():
        class Broken:
            def execute(self, *_args, **_kwargs):
                raise RuntimeError("deadlock detected")
        yield Broken()

    creates = []
    monkeypatch.setattr(state, "_active_cache_namespace",
                        lambda: ("transient-test", id(creates)))
    monkeypatch.setattr(state, "_connection", broken_connection)
    monkeypatch.setattr(state, "_create_table",
                        lambda _conn: creates.append(True))
    with pytest.raises(RuntimeError, match="deadlock detected"):
        state._ensure_table()
    assert creates == []


def test_sending_is_never_blindly_reclaimed_but_committed_is_idempotent(
        monkeypatch, tmp_path):
    _sqlite(monkeypatch, tmp_path)
    from database.publication_state import (
        claim_publication, clear_for_tests, commit_publication, mark_sending)

    clear_for_tests()
    candidate = _candidate("STATE-A")
    claim = claim_publication(candidate, "confirmation", "execution", "-100A")
    assert claim.acquired and mark_sending(claim)
    blocked = claim_publication(
        _candidate("STATE-B", setup="PINWALLQ"),
        "confirmation", "execution", "-100A", lease_seconds=0)
    assert blocked.outcome == "UNCERTAIN"

    assert commit_publication(claim, photo_message_id=41, text_message_id=42)
    replay = claim_publication(
        _candidate("STATE-C", setup="PINWALL"),
        "confirmation", "execution", "-100A")
    assert replay.committed
    assert (replay.photo_message_id, replay.text_message_id) == (41, 42)


def test_complete_sending_receipt_is_adopted_during_rolling_handover(
        monkeypatch, tmp_path):
    _sqlite(monkeypatch, tmp_path)
    from database.publication_state import (
        claim_publication, clear_for_tests, commit_publication, mark_sending,
        record_partial,
    )

    clear_for_tests()
    candidate = _candidate("HANDOVER-A")
    owner = claim_publication(
        candidate, "confirmation", "journal", "-100JOURNAL")
    assert owner.acquired and mark_sending(owner)
    assert record_partial(owner, photo_message_id=501)
    assert record_partial(owner, text_message_id=502)

    # A replacement worker observes a complete external receipt.  It adopts
    # those exact ids rather than replaying Telegram or leaving the candidate
    # permanently stuck behind SENDING.
    replacement = claim_publication(
        candidate, "confirmation", "journal", "-100JOURNAL")
    assert replacement.committed
    assert (replacement.photo_message_id, replacement.text_message_id) == (501, 502)

    # The old worker can lose its final CAS after the adoption; this is not a
    # reason to delete the already-committed Telegram package.
    assert not commit_publication(owner, photo_message_id=501, text_message_id=502)
    replay = claim_publication(
        candidate, "confirmation", "journal", "-100JOURNAL")
    assert replay.committed
    assert (replay.photo_message_id, replay.text_message_id) == (501, 502)


def test_stage_delivery_reuses_semantic_receipt_across_different_ids(
        monkeypatch, tmp_path):
    _sqlite(monkeypatch, tmp_path)
    from database.publication_state import clear_for_tests
    import bot.messages_v7 as messages
    import bot.stage_artifacts as artifacts

    clear_for_tests()
    sends = []
    monkeypatch.setattr(artifacts, "get_delivery", lambda *a, **k: {})
    monkeypatch.setattr(artifacts, "record_delivery", lambda *a, **k: {})
    monkeypatch.setattr(messages, "_send_photo_file_id",
                        lambda *a, **k: sends.append("photo") or 101)
    monkeypatch.setattr(messages, "send_message",
                        lambda *a, **k: sends.append("text") or 102)

    first = messages._post_stage_chart_then_text(
        _candidate("DELIVERY-A", setup="PINVAL"), "alert", "education",
        None, "one", "-100A", file_id="FILE-A")
    duplicate = messages._post_stage_chart_then_text(
        _candidate("DELIVERY-B", setup="PINWALLQ"), "alert", "education",
        None, "two", "-100A", file_id="FILE-B")
    assert first == (101, 102)
    assert duplicate == first
    assert sends == ["photo", "text"]
