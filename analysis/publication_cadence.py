"""Atomic hourly cadence for initial alerts and confirmations.

The publication boundary has one simple shape:

* each setup owns five normal slots in each UTC clock hour;
* alert and confirmation are independent publication kinds;
* a canonical publication score of 10 (or higher) bypasses the counter;
* a slot is reserved atomically before Telegram, committed after any public
  receipt, and released when an attempt produced no public side effect.

The durable document is deliberately keyed by ``hour + setup + kind``.  Its
``pending`` entries close the read/check/write race between Railway workers;
``committed`` entries make a partial multi-destination send resumable without
spending a second slot. A pending lease deliberately outlives its clock hour so
an ambiguous worker crash cannot reopen a sixth slot; the next hourly key resets
capacity, and retention later removes old books.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import time
import uuid
from typing import Any

from analysis.publication_policy import publication_score


NORMAL_PUBLICATIONS_PER_HOUR = 5
SCORE10_BYPASS = 10.0
# Longer than a clock hour so an ambiguous/crashed Telegram attempt can never
# expire inside the hour and open a sixth slot. Explicit receipt-free failures
# release immediately; the next hourly key resets capacity naturally.
PENDING_LEASE_SECONDS = 65 * 60
_KEY_PREFIX = "publication_hour_v1"
_ALLOWED_KINDS = frozenset({"alert", "confirmation"})


@dataclass(frozen=True)
class CadenceReservation:
    allowed: bool
    bypassed: bool
    reason: str
    setup_code: str
    publication_kind: str
    signal_id: str
    hour_tag: str
    token: str = ""
    reserved_at: float = 0.0
    used: int = 0
    limit: int = NORMAL_PUBLICATIONS_PER_HOUR
    idempotent: bool = False


def _field(subject: Any, name: str, default=None):
    if isinstance(subject, dict):
        return subject.get(name, default)
    return getattr(subject, name, default)


def _metadata(subject: Any) -> dict:
    if isinstance(subject, dict):
        md = subject.get("metadata")
        if not isinstance(md, dict):
            md = {}
            subject["metadata"] = md
        return md
    md = getattr(subject, "metadata", None)
    if not isinstance(md, dict):
        md = {}
        try:
            setattr(subject, "metadata", md)
        except Exception:
            return {}
    return md


def _normalise_now(now: datetime | None) -> datetime:
    value = now or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _normalise_kind(kind: str) -> str:
    value = str(kind or "").strip().lower()
    return value if value in _ALLOWED_KINDS else ""


def _normalise_setup(subject: Any) -> str:
    return str(_field(subject, "setup_code", "") or "").strip().upper()


def _normalise_signal_id(subject: Any) -> str:
    return str(_field(subject, "signal_id", "") or "").strip()


def _key(hour_tag: str, setup_code: str, publication_kind: str) -> str:
    return f"{_KEY_PREFIX}:{hour_tag}:{setup_code}:{publication_kind}"


def cadence_key(hour_tag: str, setup_code: str, publication_kind: str) -> str:
    """Public key helper for diagnostics and retention tests."""
    return _key(
        str(hour_tag), str(setup_code or "").strip().upper(),
        _normalise_kind(publication_kind),
    )


def _empty_document(hour_tag: str, setup_code: str,
                    publication_kind: str) -> dict:
    return {
        "schema": "PUBLICATION_HOURLY_CADENCE_V1",
        "hour": hour_tag,
        "setup": setup_code,
        "kind": publication_kind,
        "limit": NORMAL_PUBLICATIONS_PER_HOUR,
        "pending": {},
        "committed": {},
        # Score-10 identities use the same atomic claim machinery but these
        # maps are deliberately excluded from the five-slot count.
        "bypass_pending": {},
        "bypass_committed": {},
    }


def _clean_document(value: Any, *, hour_tag: str, setup_code: str,
                    publication_kind: str, now_epoch: float) -> dict:
    doc = dict(value) if isinstance(value, dict) else {}
    pending_raw = doc.get("pending")
    committed_raw = doc.get("committed")
    bypass_pending_raw = doc.get("bypass_pending")
    bypass_committed_raw = doc.get("bypass_committed")
    pending = dict(pending_raw) if isinstance(pending_raw, dict) else {}
    committed = dict(committed_raw) if isinstance(committed_raw, dict) else {}
    bypass_pending = (dict(bypass_pending_raw)
                      if isinstance(bypass_pending_raw, dict) else {})
    bypass_committed = (dict(bypass_committed_raw)
                        if isinstance(bypass_committed_raw, dict) else {})

    # Only reservations that can still own an in-flight Telegram attempt count.
    # Committed receipts remain for the lifetime of this hourly key so retries
    # of the same signal are idempotent.
    cutoff = float(now_epoch) - float(PENDING_LEASE_SECONDS)

    def _live(records: dict) -> dict:
        kept = {}
        for identity, record in records.items():
            if not isinstance(record, dict):
                continue
            try:
                reserved_at = float(record.get("reserved_at") or 0.0)
            except (TypeError, ValueError):
                reserved_at = 0.0
            token = str(record.get("token") or "")
            if token and reserved_at >= cutoff:
                kept[str(identity)] = dict(record)
        return kept

    return {
        "schema": "PUBLICATION_HOURLY_CADENCE_V1",
        "hour": hour_tag,
        "setup": setup_code,
        "kind": publication_kind,
        "limit": NORMAL_PUBLICATIONS_PER_HOUR,
        "pending": _live(pending),
        "committed": committed,
        "bypass_pending": _live(bypass_pending),
        "bypass_committed": bypass_committed,
    }


def _cadence_record(subject: Any, publication_kind: str) -> dict:
    records = _metadata(subject).get("publication_cadence")
    if not isinstance(records, dict):
        return {}
    value = records.get(publication_kind)
    return dict(value) if isinstance(value, dict) else {}


def _store_record(subject: Any, reservation: CadenceReservation,
                  state: str) -> None:
    if not reservation.allowed:
        return
    md = _metadata(subject)
    records = md.get("publication_cadence")
    if not isinstance(records, dict):
        records = {}
    records[reservation.publication_kind] = {
        "schema": "PUBLICATION_HOURLY_RESERVATION_V1",
        "hour": reservation.hour_tag,
        "setup": reservation.setup_code,
        "kind": reservation.publication_kind,
        "signal_id": reservation.signal_id,
        "token": reservation.token,
        "state": str(state),
        "bypassed": bool(reservation.bypassed),
    }
    md["publication_cadence"] = records


def forget_publication_reservation(subject: Any, publication_kind: str) -> None:
    """Drop candidate-local retry context after a durable terminal receipt."""
    kind = _normalise_kind(publication_kind)
    md = _metadata(subject)
    records = md.get("publication_cadence")
    if not kind or not isinstance(records, dict):
        return
    records.pop(kind, None)
    if records:
        md["publication_cadence"] = records
    else:
        md.pop("publication_cadence", None)


def reserve_publication(subject: Any, publication_kind: str, *,
                        now: datetime | None = None) -> CadenceReservation:
    """Atomically reserve one normal slot, or return a score-10 bypass.

    A candidate-local reservation record is reused across retry hours.  This is
    important for multi-destination publication: finishing yesterday's partial
    confirmation is the same publication, not a new spend in the current hour.
    """
    kind = _normalise_kind(publication_kind)
    setup = _normalise_setup(subject)
    signal_id = _normalise_signal_id(subject)
    score = publication_score(subject)
    current = _normalise_now(now)
    current_hour = current.strftime("%Y-%m-%dT%H")

    if not kind:
        return CadenceReservation(
            False, False, "INVALID_PUBLICATION_KIND", setup, str(publication_kind or ""),
            signal_id, current_hour,
        )
    if not setup:
        return CadenceReservation(
            False, False, "SETUP_MISSING", setup, kind, signal_id, current_hour,
        )
    if not signal_id:
        return CadenceReservation(
            False, False, "SIGNAL_ID_MISSING", setup, kind, signal_id, current_hour,
        )
    is_bypass = bool(score is not None and score >= SCORE10_BYPASS)

    prior = _cadence_record(subject, kind)
    prior_matches = (
        str(prior.get("setup") or "") == setup
        and str(prior.get("kind") or "") == kind
        and str(prior.get("signal_id") or "") == signal_id
        and bool(str(prior.get("hour") or ""))
        and bool(str(prior.get("token") or ""))
    )
    # A committed partial package keeps its original spend while destinations
    # resume later. A receipt-free pending attempt that crosses an hour must use
    # the new hour instead; its abandoned old-hour token cannot grant a free
    # publication in a later clock window.
    reuse_prior = bool(
        prior_matches
        and (str(prior.get("state") or "") == "committed"
             or str(prior.get("hour") or "") == current_hour)
    )
    if reuse_prior:
        # The class is fixed at the first side-effect boundary. A later score
        # change cannot move an already-published normal item out of its count,
        # or make a score-10 retry suddenly consume a normal slot.
        is_bypass = bool(prior.get("bypassed", False))
    hour_tag = str(prior.get("hour")) if reuse_prior else current_hour
    token = str(prior.get("token")) if reuse_prior else uuid.uuid4().hex
    now_epoch = current.timestamp()
    outcome = {"reason": "STORAGE_ERROR", "used": 0, "idempotent": False}
    default = _empty_document(hour_tag, setup, kind)

    def _reserve(value):
        doc = _clean_document(
            value, hour_tag=hour_tag, setup_code=setup,
            publication_kind=kind, now_epoch=now_epoch,
        )
        normal_pending = doc["pending"]
        normal_committed = doc["committed"]
        pending = doc["bypass_pending"] if is_bypass else normal_pending
        committed = doc["bypass_committed"] if is_bypass else normal_committed
        normal_used = len(normal_committed) + len(normal_pending)
        if signal_id in committed:
            outcome.update(
                reason=("SCORE10_BYPASS_COMMITTED" if is_bypass
                        else "ALREADY_COMMITTED"),
                used=normal_used, idempotent=True,
            )
            return doc
        existing = pending.get(signal_id)
        if isinstance(existing, dict):
            if str(existing.get("token") or "") == token:
                outcome.update(
                    reason=("SCORE10_BYPASS_RESERVED" if is_bypass
                            else "ALREADY_RESERVED"),
                    used=normal_used, idempotent=True,
                )
            else:
                outcome.update(
                    reason="PUBLICATION_IN_FLIGHT", used=normal_used,
                    idempotent=False,
                )
            return doc
        if not is_bypass and normal_used >= NORMAL_PUBLICATIONS_PER_HOUR:
            outcome.update(
                reason="HOURLY_NORMAL_CAP", used=normal_used, idempotent=False)
            return doc
        pending[signal_id] = {
            "token": token,
            "reserved_at": now_epoch,
            "score": score,
        }
        outcome.update(
            reason="SCORE10_BYPASS" if is_bypass else "RESERVED",
            used=normal_used if is_bypass else normal_used + 1,
            idempotent=False,
        )
        return doc

    try:
        from database.bot_kv import mutate_json
        stored = mutate_json(_key(hour_tag, setup, kind), _reserve, default)
    except Exception:
        stored = default

    pending_name = "bypass_pending" if is_bypass else "pending"
    committed_name = "bypass_committed" if is_bypass else "committed"
    stored_pending = stored.get(pending_name) if isinstance(stored, dict) else {}
    stored_committed = stored.get(committed_name) if isinstance(stored, dict) else {}
    pending_match = (
        isinstance(stored_pending, dict)
        and isinstance(stored_pending.get(signal_id), dict)
        and str(stored_pending[signal_id].get("token") or "") == token
    )
    committed_match = isinstance(stored_committed, dict) and signal_id in stored_committed
    allowed = bool(pending_match or committed_match)
    reason = str(outcome.get("reason") or "STORAGE_ERROR")
    if not allowed and reason in {
            "RESERVED", "ALREADY_RESERVED", "ALREADY_COMMITTED",
            "SCORE10_BYPASS", "SCORE10_BYPASS_RESERVED",
            "SCORE10_BYPASS_COMMITTED"}:
        reason = "STORAGE_ERROR"
    reservation = CadenceReservation(
        allowed=allowed,
        bypassed=is_bypass,
        reason=reason,
        setup_code=setup,
        publication_kind=kind,
        signal_id=signal_id,
        hour_tag=hour_tag,
        token=token if allowed else "",
        reserved_at=now_epoch if allowed else 0.0,
        used=max(0, int(outcome.get("used") or 0)),
        idempotent=bool(outcome.get("idempotent")) if allowed else False,
    )
    if allowed:
        _store_record(
            subject, reservation,
            "committed" if committed_match else "reserved",
        )
    return reservation


def commit_publication(subject: Any, reservation: CadenceReservation) -> bool:
    """Move a verified pending token to committed after a public receipt."""
    if not reservation.allowed or not reservation.token:
        return False
    # Use the reservation clock for deterministic retries/tests. The atomic
    # token comparison still prevents a stale owner from committing a slot that
    # another worker reclaimed.
    now_epoch = float(reservation.reserved_at or time.time())
    default = _empty_document(
        reservation.hour_tag, reservation.setup_code,
        reservation.publication_kind,
    )

    def _commit(value):
        doc = _clean_document(
            value, hour_tag=reservation.hour_tag,
            setup_code=reservation.setup_code,
            publication_kind=reservation.publication_kind,
            now_epoch=now_epoch,
        )
        pending_name = ("bypass_pending" if reservation.bypassed else "pending")
        committed_name = ("bypass_committed"
                          if reservation.bypassed else "committed")
        if reservation.signal_id in doc[committed_name]:
            return doc
        pending = doc[pending_name].get(reservation.signal_id)
        if (isinstance(pending, dict)
                and str(pending.get("token") or "") == reservation.token):
            doc[pending_name].pop(reservation.signal_id, None)
            doc[committed_name][reservation.signal_id] = {
                "token": reservation.token,
                "committed_at": now_epoch,
            }
        return doc

    try:
        from database.bot_kv import mutate_json
        stored = mutate_json(
            _key(reservation.hour_tag, reservation.setup_code,
                 reservation.publication_kind),
            _commit, default,
        )
    except Exception:
        stored = default
    committed_name = ("bypass_committed"
                      if reservation.bypassed else "committed")
    committed = stored.get(committed_name) if isinstance(stored, dict) else {}
    ok = isinstance(committed, dict) and reservation.signal_id in committed
    if ok:
        _store_record(subject, reservation, "committed")
    return bool(ok)


def release_publication(subject: Any, reservation: CadenceReservation) -> bool:
    """Release only this attempt's pending token after a receipt-free failure."""
    if not reservation.allowed or not reservation.token:
        return False
    now_epoch = float(reservation.reserved_at or time.time())
    default = _empty_document(
        reservation.hour_tag, reservation.setup_code,
        reservation.publication_kind,
    )

    def _release(value):
        doc = _clean_document(
            value, hour_tag=reservation.hour_tag,
            setup_code=reservation.setup_code,
            publication_kind=reservation.publication_kind,
            now_epoch=now_epoch,
        )
        pending_name = ("bypass_pending" if reservation.bypassed else "pending")
        pending = doc[pending_name].get(reservation.signal_id)
        if (isinstance(pending, dict)
                and str(pending.get("token") or "") == reservation.token):
            doc[pending_name].pop(reservation.signal_id, None)
        return doc

    try:
        from database.bot_kv import mutate_json
        stored = mutate_json(
            _key(reservation.hour_tag, reservation.setup_code,
                 reservation.publication_kind),
            _release, default,
        )
    except Exception:
        return False
    pending_name = "bypass_pending" if reservation.bypassed else "pending"
    committed_name = ("bypass_committed"
                      if reservation.bypassed else "committed")
    pending = stored.get(pending_name) if isinstance(stored, dict) else {}
    committed = stored.get(committed_name) if isinstance(stored, dict) else {}
    released = (
        isinstance(pending, dict)
        and reservation.signal_id not in pending
        and not (isinstance(committed, dict)
                 and reservation.signal_id in committed)
    )
    if released:
        forget_publication_reservation(subject, reservation.publication_kind)
    return bool(released)


def cadence_snapshot(setup_code: str, publication_kind: str, *,
                     now: datetime | None = None) -> dict:
    """Fresh diagnostic view of one setup/kind/hour counter."""
    current = _normalise_now(now)
    hour_tag = current.strftime("%Y-%m-%dT%H")
    setup = str(setup_code or "").strip().upper()
    kind = _normalise_kind(publication_kind)
    default = _empty_document(hour_tag, setup, kind)
    try:
        from database.bot_kv import get_json_fresh
        value = get_json_fresh(_key(hour_tag, setup, kind), default)
    except Exception:
        value = default
    doc = _clean_document(
        value, hour_tag=hour_tag, setup_code=setup,
        publication_kind=kind, now_epoch=current.timestamp(),
    )
    doc["used"] = len(doc["pending"]) + len(doc["committed"])
    doc["bypassed"] = (len(doc["bypass_pending"])
                       + len(doc["bypass_committed"]))
    return doc
