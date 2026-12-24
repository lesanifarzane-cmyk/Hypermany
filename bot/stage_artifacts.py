"""Durable one-render-per-(signal, lifecycle-stage) contract.

A lifecycle stage owns one immutable native-frame image.  The first renderer
reserves the frame boundary, a fingerprint of the actual OHLCV bytes and the
stage evidence, then records the PNG digest.  Every Telegram destination reuses
the resulting ``file_id``; no destination is allowed to rerender.

If upload fails before Telegram returns a ``file_id``, an in-process retry uses
the cached bytes.  After a restart, regeneration is accepted only when the
frozen frame, evidence and PNG digest are byte-identical to the durable record.
Otherwise publication fails closed rather than silently moving an old chart.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import math
import threading
from copy import deepcopy
from datetime import datetime, timezone
from typing import Callable, Optional, Tuple

import pandas as pd

_PREFIX = "lifecycle_artifact:"
# One historical recovery path copied READY's Telegram file into confirmation.
# Such a record is evidence of a cross-stage artifact, not a valid reservation;
# it may remain stored for audit, but no publication path may reuse it again.
_CROSS_STAGE_PROVENANCE = frozenset({
    "STRANDED_PRE_ARTIFACT_READY_SNAPSHOT",
})
_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()
_BYTES: dict[str, bytes] = {}


class ArtifactConflict(RuntimeError):
    """A later render/delivery disagreed with the immutable stage artifact."""


def canonical_stage(stage: str) -> str:
    raw = str(stage or "").strip().lower().replace("-", "_")
    aliases = {
        "education": "alert",
        "initial": "alert",
        "initial_alert": "alert",
        "analysis": "approach",
        "stage_a": "approach",
        "stage_b": "ready",
        "confirmed": "confirmation",
        "trail_stop": "stop",
        "trailing_stop": "stop",
        "closed": "final",
        "result": "final",
    }
    return aliases.get(raw, raw or "unknown")


def artifact_key(signal_id: str, stage: str) -> str:
    return f"{_PREFIX}{str(signal_id)}:{canonical_stage(stage)}"


def _lock(key: str) -> threading.RLock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


def _get(key: str, kv_get=None) -> dict:
    if kv_get is None:
        from database.bot_kv import get_json
        kv_get = get_json
    try:
        return dict(kv_get(key, {}) or {})
    except TypeError:
        return dict(kv_get(key) or {})
    except Exception:
        return {}


def _set(key: str, value: dict, kv_set=None) -> None:
    if kv_set is None:
        from database.bot_kv import set_json
        kv_set = set_json
    result = kv_set(key, deepcopy(value))
    if result is False:
        raise RuntimeError(f"stage artifact persistence failed: {key}")


def get_artifact(signal_id: str, stage: str, kv_get=None) -> dict:
    return _get(artifact_key(signal_id, stage), kv_get=kv_get)


def is_cross_stage_artifact(record: dict) -> bool:
    """True only for an audited record known to originate in another stage."""
    return str((record or {}).get("provenance") or "") in _CROSS_STAGE_PROVENANCE


def _frame_stamp(frame) -> str:
    if frame is None or getattr(frame, "empty", True):
        return ""
    try:
        raw = frame["timestamp"].iloc[-1] if "timestamp" in frame.columns else frame.index[-1]
        ts = pd.Timestamp(raw)
        if pd.isna(ts):
            return ""
        return ts.isoformat()
    except Exception:
        return ""


def _frame_last_close(frame) -> float:
    """Exact price represented by the lifecycle chart's youngest candle.

    This value is part of the immutable publication receipt.  Captions read it
    back from the same receipt instead of probing an independent venue ticker
    seconds later (the TAOUSDT chart/caption split-brain regression).
    """
    try:
        if frame is None or getattr(frame, "empty", True) or "close" not in frame.columns:
            return 0.0
        value = float(frame["close"].iloc[-1])
        return value if math.isfinite(value) and value > 0 else 0.0
    except Exception:
        return 0.0


def _trim_to_stamp(frame, stamp: str):
    if frame is None or getattr(frame, "empty", True) or not stamp:
        return frame
    target = pd.Timestamp(stamp)
    try:
        values = pd.to_datetime(frame["timestamp"] if "timestamp" in frame.columns else frame.index)
        # Compare in one timezone domain.  ``utc=True`` accepts both naive and
        # aware source frames without moving the represented instant.
        target_utc = pd.Timestamp(target).tz_localize("UTC") if target.tzinfo is None else target.tz_convert("UTC")
        values_utc = pd.to_datetime(values, utc=True)
        mask = values_utc <= target_utc
        trimmed = frame.loc[mask].copy()
        if trimmed.empty:
            return None
        actual_raw = trimmed["timestamp"].iloc[-1] if "timestamp" in trimmed.columns else trimmed.index[-1]
        actual = pd.Timestamp(actual_raw)
        actual_utc = actual.tz_localize("UTC") if actual.tzinfo is None else actual.tz_convert("UTC")
        # A missing reserved candle means the retry cannot reproduce the same
        # artifact.  Do not silently substitute an earlier/newer frame.
        if actual_utc != target_utc:
            return None
        return trimmed
    except Exception:
        return None


def _stable_hash(value) -> str:
    try:
        blob = json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), default=str).encode("utf-8")
    except Exception:
        blob = repr(value).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


_STAGE_TF_SECONDS = {
    "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "2h": 7200, "4h": 14400, "8h": 28800,
    "12h": 43200, "1d": 86400, "3d": 259200, "1w": 604800,
}


def closed_stage_frame(frame, chart_tf: str, now=None):
    """Return a deep, reproducible closed-candle stage tape.

    Venue ``closed_only=False`` frames end in a mutable bucket.  Reserving that
    row made a restart compare the final OHLC with its earlier forming OHLC and
    permanently strand the artifact.  Stage images now freeze only buckets
    whose close time is known to have passed; ordinary non-stage charts may
    still display a live candle.
    """
    if frame is None or getattr(frame, "empty", True):
        return frame
    try:
        work = frame.copy(deep=True)
        tf_seconds = int(_STAGE_TF_SECONDS.get(str(chart_tf or "").lower(), 0))
        if not tf_seconds or "timestamp" not in work.columns:
            return work
        clock = pd.Timestamp(now if now is not None else datetime.now(timezone.utc))
        clock = (clock.tz_localize("UTC") if clock.tzinfo is None
                 else clock.tz_convert("UTC"))
        stamps = pd.to_datetime(work["timestamp"], utc=True, errors="coerce")
        mask = stamps + pd.to_timedelta(tf_seconds, unit="s") <= clock
        closed = work.loc[mask].copy()
        # Fail closed rather than relabel a forming row as immutable.  Callers
        # turn an empty frame into a retryable publication, never a false chart.
        return closed.reset_index(drop=True)
    except Exception:
        return frame.copy(deep=True)


def _frame_json(frame) -> str:
    if frame is None or getattr(frame, "empty", True):
        return ""
    work = frame.copy()
    if "timestamp" not in work.columns:
        work = work.reset_index()
        if "timestamp" not in work.columns and len(work.columns):
            work = work.rename(columns={work.columns[0]: "timestamp"})
    cols = [c for c in ("timestamp", "open", "high", "low", "close", "volume", "turnover")
            if c in work.columns]
    if not cols:
        return ""
    if "timestamp" in work.columns:
        stamps = pd.to_datetime(work["timestamp"], utc=True, errors="coerce")
        work["timestamp"] = stamps.dt.tz_convert("UTC").dt.tz_localize(None)
    return work[cols].to_json(
        orient="split", date_format="iso", date_unit="ns", double_precision=15)


def _same_utc_instant(left, right) -> bool:
    try:
        a, b = pd.Timestamp(str(left)), pd.Timestamp(str(right))
        a = a.tz_localize("UTC") if a.tzinfo is None else a.tz_convert("UTC")
        b = b.tz_localize("UTC") if b.tzinfo is None else b.tz_convert("UTC")
        return bool(a == b)
    except Exception:
        return False


def _assert_snapshot_receipt_matches(
        signal_id: str, stage: str, requested: dict, stored: dict
) -> None:
    """Fail closed before reusing cached bytes/file IDs for another quote."""
    if not requested:
        return
    if not stored:
        raise ArtifactConflict(
            f"atomic snapshot receipt missing for {signal_id}/{stage}")
    try:
        wanted_price = float(requested.get("live_price") or 0.0)
        stored_price = float(stored.get("live_price") or 0.0)
    except (TypeError, ValueError):
        wanted_price = stored_price = 0.0
    wanted_at = str(requested.get("observed_at") or "")
    stored_at = str(stored.get("observed_at") or "")
    wanted_source = str(requested.get("source") or "")
    stored_source = str(stored.get("source") or "")
    if (wanted_price <= 0 or stored_price <= 0
            or not math.isclose(wanted_price, stored_price,
                                rel_tol=1e-10, abs_tol=1e-12)
            or not wanted_at or not stored_at
            or not _same_utc_instant(wanted_at, stored_at)
            or (wanted_source and stored_source
                and wanted_source != stored_source)):
        raise ArtifactConflict(
            f"atomic snapshot receipt mismatch for {signal_id}/{stage}")


def _frame_hash(frame) -> str:
    try:
        payload = _frame_json(frame)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest() if payload else ""
    except Exception:
        return ""


def _encode_frame(frame) -> str:
    """Bounded compressed OHLCV receipt used only until Telegram owns bytes."""
    try:
        payload = _frame_json(frame).encode("utf-8")
        if not payload:
            return ""
        return base64.b64encode(gzip.compress(payload, compresslevel=6, mtime=0)).decode("ascii")
    except Exception:
        return ""


def _decode_frame(value: str):
    try:
        raw = gzip.decompress(base64.b64decode(str(value).encode("ascii"))).decode("utf-8")
        payload = json.loads(raw)
        frame = pd.DataFrame(payload.get("data") or [], columns=payload.get("columns") or [])
        if "timestamp" in frame.columns:
            frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True, errors="coerce")
            # Preserve the product's conventional naive-UTC tape; hashing uses
            # ISO instants and remains stable across aware/naive callers.
            frame["timestamp"] = frame["timestamp"].dt.tz_convert("UTC").dt.tz_localize(None)
        for col in ("open", "high", "low", "close", "volume", "turnover"):
            if col in frame.columns:
                frame[col] = pd.to_numeric(frame[col], errors="coerce")
        return frame
    except Exception:
        return None


def render_once(signal_id: str, stage: str, frame,
                renderer: Callable, *, chart_tf: str = "", evidence=None,
                publication_snapshot=None,
                frame_policy: str = "CLOSED_ONLY_PERSISTED_V1",
                kv_get=None, kv_set=None) -> Tuple[Optional[bytes], str, dict]:
    """Return ``(png_bytes_or_none, file_id, record)`` for one frozen stage.

    ``evidence`` is the confirmation/hit snapshot that owns the image.  A
    receipt can therefore never be reused for materially different evidence.
    """
    sid = str(signal_id or "")
    if not sid:
        return None, "", {}
    stage_name = canonical_stage(stage)
    key = artifact_key(sid, stage_name)
    with _lock(key):
        record = _get(key, kv_get=kv_get)
        if is_cross_stage_artifact(record):
            raise ArtifactConflict(
                f"cross-stage artifact refused for {sid}/{stage_name}")
        requested_snapshot = dict(publication_snapshot or {})
        evidence_sha = _stable_hash(evidence or {})
        file_id = str(record.get("file_id") or "")
        # One-time release migration: pre-atomic Spot/lifecycle renders that
        # never reached Telegram must not strand their public stage forever.
        # They are safe to replace because there is no file_id and no delivery
        # receipt. Published/ambiguous external artifacts remain immutable and
        # fail closed in the normal validation path below.
        _stored_snapshot = dict(record.get("publication_snapshot") or {})
        _requested_schema = str(requested_snapshot.get("schema") or "")
        _stored_schema = str(_stored_snapshot.get("schema") or "")
        _no_external_receipt = bool(
            not file_id and not (record.get("deliveries") or {}))
        _pre_atomic_upgrade = bool(
            requested_snapshot
            and _requested_schema.startswith("ATOMIC_EVENT_QUOTE")
            and not _stored_schema.startswith("ATOMIC_EVENT_QUOTE")
            and _no_external_receipt
            and str(record.get("status") or "") in {"", "RESERVED", "RENDERED"}
            and (record.get("frame_last_ts") or record.get("frame_snapshot_gzip")
                 or record.get("sha256")))
        if _pre_atomic_upgrade:
            previous = {
                "status": str(record.get("status") or ""),
                "frame_sha256": str(record.get("frame_sha256") or ""),
                "evidence_sha256": str(record.get("evidence_sha256") or ""),
                "png_sha256": str(record.get("sha256") or ""),
                "snapshot_schema": _stored_schema,
            }
            for field in (
                    "frame_last_ts", "frame_sha256", "evidence_sha256",
                    "chart_tf", "frame_last_close", "publication_snapshot",
                    "frame_policy", "frame_snapshot_gzip", "reserved_at",
                    "sha256", "byte_size", "rendered_at"):
                record.pop(field, None)
            record.update({
                "status": "",
                "pre_atomic_recovery": previous,
                "recovered_at": datetime.now(timezone.utc).isoformat(),
                "recovery_reason": "UNDELIVERED_PRE_ATOMIC_ARTIFACT",
            })
            _BYTES.pop(key, None)
            _set(key, record, kv_set=kv_set)
        if file_id or key in _BYTES:
            expected_evidence = str(record.get("evidence_sha256") or "")
            if expected_evidence and expected_evidence != evidence_sha:
                raise ArtifactConflict(
                    f"immutable evidence mismatch for {sid}/{stage_name}: "
                    f"{expected_evidence} != {evidence_sha}")
            _assert_snapshot_receipt_matches(
                sid, stage_name, requested_snapshot,
                dict(record.get("publication_snapshot") or {}),
            )
            if file_id:
                return None, file_id, record
            return _BYTES[key], "", record

        stamp = str(record.get("frame_last_ts") or "")
        persisted = str(record.get("frame_snapshot_gzip") or "")
        if persisted:
            frozen = _decode_frame(persisted)
            if frozen is None or getattr(frozen, "empty", True):
                raise ArtifactConflict(
                    f"persisted frame unreadable for {sid}/{stage_name}")
        elif stamp:
            frozen = _trim_to_stamp(frame, stamp)
            if frozen is None:
                raise ArtifactConflict(
                    f"reserved candle unavailable for {sid}/{stage_name}: {stamp}")
        else:
            frozen = frame
            stamp = _frame_stamp(frozen)
            if not stamp:
                return None, "", record

        frame_sha = _frame_hash(frozen)
        frame_last_close = _frame_last_close(frozen)
        try:
            requested_price = float(
                requested_snapshot.get("live_price") or frame_last_close or 0.0)
        except (TypeError, ValueError):
            requested_price = 0.0
        # An event receipt is valid only when its quote was materialized into
        # the youngest candle.  Never store one price in the immutable frame
        # and another in the publication receipt (DOT TP1 split-brain).
        if requested_snapshot and (
                requested_price <= 0 or frame_last_close <= 0
                or not math.isclose(requested_price, frame_last_close,
                                    rel_tol=1e-10, abs_tol=1e-12)):
            raise ArtifactConflict(
                f"atomic snapshot price mismatch for {sid}/{stage_name}: "
                f"{requested_price} != {frame_last_close}")
        publication_receipt = {
            "schema": str(requested_snapshot.get("schema")
                          or "CLOSED_STAGE_FRAME_PRICE_V1"),
            "live_price": requested_price or frame_last_close,
            "frame_last_ts": stamp,
            "observed_at": str(requested_snapshot.get("observed_at") or stamp),
            "source": str(requested_snapshot.get("source") or "CLOSED_STAGE_FRAME"),
            "chart_tf": str(chart_tf or record.get("chart_tf") or "").lower(),
        }
        expected_frame = str(record.get("frame_sha256") or "")
        expected_evidence = str(record.get("evidence_sha256") or "")
        _status = str(record.get("status") or "")
        _no_external_effect = bool(
            not record.get("file_id") and not (record.get("deliveries") or {}))
        recoverable_reservation = bool(
            _status in {"", "RESERVED"} and not record.get("sha256")
            and _no_external_effect)
        # Before persisted-frame receipts existed, a renderer could write its
        # PNG hash and then fail the Telegram send. Those RENDERED records have
        # no external owner and are safe to migrate once; otherwise they strand
        # every future retry on finalized candle/evidence hashes forever.
        recoverable_legacy_render = bool(
            _status == "RENDERED" and record.get("sha256")
            and _no_external_effect and not persisted)
        recoverable_identity = recoverable_reservation or recoverable_legacy_render
        recovered = False
        if recoverable_legacy_render:
            record.setdefault("recovery_previous_png_sha256", record.get("sha256"))
            record.pop("sha256", None)
            recovered = True
        if expected_frame and frame_sha and expected_frame != frame_sha:
            if not recoverable_identity or persisted:
                raise ArtifactConflict(
                    f"immutable frame mismatch for {sid}/{stage_name}: "
                    f"{expected_frame} != {frame_sha}")
            # Legacy reservations/renders captured a forming row but never
            # escaped the process. Rebase once to its final closed OHLC.
            record.setdefault("recovery_previous_frame_sha256", expected_frame)
            record["frame_sha256"] = frame_sha
            recovered = True
        if expected_evidence and expected_evidence != evidence_sha:
            if not recoverable_identity:
                raise ArtifactConflict(
                    f"immutable evidence mismatch for {sid}/{stage_name}: "
                    f"{expected_evidence} != {evidence_sha}")
            # Canonical-plan repair is safe while no Telegram file/delivery
            # receipt exists to contradict it.
            record.setdefault("recovery_previous_evidence_sha256", expected_evidence)
            record["evidence_sha256"] = evidence_sha
            recovered = True

        snapshot = persisted or _encode_frame(frozen)
        if not record.get("frame_last_ts"):
            record.update({
                "signal_id": sid,
                "stage": stage_name,
                "frame_last_ts": stamp,
                "frame_sha256": frame_sha,
                "evidence_sha256": evidence_sha,
                "chart_tf": str(chart_tf or "").lower(),
                "frame_last_close": frame_last_close,
                "publication_snapshot": publication_receipt,
                "frame_policy": str(frame_policy or "CLOSED_ONLY_PERSISTED_V1"),
                "frame_snapshot_gzip": snapshot,
                "reserved_at": datetime.now(timezone.utc).isoformat(),
                "status": "RESERVED",
            })
            _set(key, record, kv_set=kv_set)
        else:
            # Upgrade an early record before rendering. Populated immutable
            # identities remain protected unless the no-side-effect recovery
            # rule above explicitly audited their previous hash.
            changed = recovered
            if frame_sha and not record.get("frame_sha256"):
                record["frame_sha256"] = frame_sha
                changed = True
            if not record.get("evidence_sha256"):
                record["evidence_sha256"] = evidence_sha
                changed = True
            if snapshot and not record.get("frame_snapshot_gzip"):
                record["frame_snapshot_gzip"] = snapshot
                record["frame_policy"] = str(
                    frame_policy or "CLOSED_ONLY_PERSISTED_V1")
                changed = True
            # Safe additive upgrade: these values are derived from the already
            # reserved/persisted frame, never from a newer ticker or wall clock.
            if frame_last_close > 0 and not record.get("frame_last_close"):
                record["frame_last_close"] = frame_last_close
                changed = True
            if frame_last_close > 0 and not record.get("publication_snapshot"):
                record["publication_snapshot"] = publication_receipt
                changed = True
            if recovered:
                record["recovered_at"] = datetime.now(timezone.utc).isoformat()
                record["recovery_reason"] = (
                    "UNDELIVERED_LEGACY_RENDER" if recoverable_legacy_render
                    else "UNRENDERED_LEGACY_RESERVATION")
            if changed:
                _set(key, record, kv_set=kv_set)

        try:
            png = renderer(frozen)
            if not png:
                raise RuntimeError("EMPTY_RENDER_OUTPUT")
            png = bytes(png)
        except Exception as exc:
            # Reservation precedes rendering by design, so a crash or a falsy
            # painter result must leave a durable diagnosis beside the frozen
            # frame rather than an indistinguishable RESERVED tombstone.  The
            # reservation remains retryable and no external receipt is minted.
            try:
                _kind = ("EMPTY_RENDER_OUTPUT"
                         if isinstance(exc, RuntimeError)
                         and str(exc) == "EMPTY_RENDER_OUTPUT"
                         else type(exc).__name__)
                _detail = (_kind if _kind == "EMPTY_RENDER_OUTPUT"
                           else f"{_kind}: {exc}")
                record.update({
                    "status": "RESERVED",
                    "last_error": str(_detail)[:1000],
                    "last_error_kind": _kind,
                    "last_error_at": datetime.now(timezone.utc).isoformat(),
                    "render_failure_count": int(
                        record.get("render_failure_count") or 0) + 1,
                })
                _set(key, record, kv_set=kv_set)
            except Exception:
                pass
            if isinstance(exc, RuntimeError) and str(exc) == "EMPTY_RENDER_OUTPUT":
                return None, "", record
            raise
        digest = hashlib.sha256(png).hexdigest()
        expected = str(record.get("sha256") or "")
        if expected and expected != digest:
            raise ArtifactConflict(
                f"immutable artifact mismatch for {sid}/{stage_name}: "
                f"{expected} != {digest}")
        _previous_render_error = str(record.pop("last_error", "") or "")
        record.pop("last_error_kind", None)
        record.pop("last_error_at", None)
        record.update({
            "sha256": digest,
            "byte_size": len(png),
            "status": "RENDERED",
            "rendered_at": record.get("rendered_at") or datetime.now(timezone.utc).isoformat(),
        })
        if _previous_render_error:
            record["previous_render_error"] = _previous_render_error
            record["render_error_cleared_at"] = datetime.now(timezone.utc).isoformat()
        _set(key, record, kv_set=kv_set)
        _BYTES[key] = png
        return png, "", record


def bind_file_id(signal_id: str, stage: str, file_id: str,
                 *, message_id: int = 0, chat_id: str = "",
                 kv_get=None, kv_set=None) -> dict:
    """Attach Telegram's durable identity without ever replacing an old one."""
    sid, fid = str(signal_id or ""), str(file_id or "")
    if not sid or not fid:
        return {}
    key = artifact_key(sid, stage)
    with _lock(key):
        record = _get(key, kv_get=kv_get)
        if is_cross_stage_artifact(record):
            raise ArtifactConflict(
                f"cross-stage artifact refused for {sid}/{canonical_stage(stage)}")
        old = str(record.get("file_id") or "")
        if old and old != fid:
            raise ArtifactConflict(
                f"file_id replacement refused for {sid}/{canonical_stage(stage)}")
        record.update({
            "signal_id": sid,
            "stage": canonical_stage(stage),
            "file_id": fid,
            "status": "UPLOADED",
            "uploaded_at": record.get("uploaded_at") or datetime.now(timezone.utc).isoformat(),
        })
        # Telegram now owns the immutable bytes.  The compressed tape was only
        # a crash bridge before this receipt; release it to keep durable KV
        # bounded while retaining frame/evidence hashes for audit.
        if record.pop("frame_snapshot_gzip", None):
            record["frame_snapshot_released_at"] = datetime.now(timezone.utc).isoformat()
        if message_id:
            record.setdefault("origin_message_id", int(message_id))
        if chat_id:
            record.setdefault("origin_chat_id", str(chat_id))
        _set(key, record, kv_set=kv_set)
        return record


def register_existing_file_id(signal_id: str, stage: str, file_id: str,
                              *, source_stage: str = "",
                              provenance: str = "legacy",
                              evidence=None, kv_get=None, kv_set=None) -> dict:
    """Import only a legacy artifact proven to belong to this same stage."""
    sid, fid = str(signal_id or ""), str(file_id or "")
    if not sid or not fid:
        return {}
    stage_name = canonical_stage(stage)
    source_name = canonical_stage(source_stage) if source_stage else ""
    if not source_name or source_name != stage_name:
        raise ArtifactConflict(
            f"cross-stage legacy import refused for {sid}: "
            f"{source_name or 'unknown'} -> {stage_name}")
    key = artifact_key(sid, stage_name)
    with _lock(key):
        record = _get(key, kv_get=kv_get)
        if is_cross_stage_artifact(record):
            raise ArtifactConflict(
                f"cross-stage artifact refused for {sid}/{stage_name}")
        old = str(record.get("file_id") or "")
        if old and old != fid:
            raise ArtifactConflict(
                f"file_id replacement refused for {sid}/{stage_name}")
        evidence_sha = _stable_hash(evidence or {})
        old_evidence = str(record.get("evidence_sha256") or "")
        if old_evidence and old_evidence != evidence_sha:
            raise ArtifactConflict(
                f"legacy evidence mismatch for {sid}/{stage_name}")
        record.update({
            "signal_id": sid,
            "stage": stage_name,
            "source_stage": source_name,
            "file_id": fid,
            "evidence_sha256": old_evidence or evidence_sha,
            "status": "UPLOADED",
            "legacy_adopted": True,
            "provenance": str(provenance or "legacy"),
            "uploaded_at": record.get("uploaded_at")
                           or datetime.now(timezone.utc).isoformat(),
        })
        _set(key, record, kv_set=kv_set)
        return record


def _delivery_key(role: str, chat_id: str) -> str:
    return f"{str(role or 'channel').strip().lower()}@{str(chat_id or '')}"


def get_delivery(signal_id: str, stage: str, role: str, chat_id: str,
                 kv_get=None) -> dict:
    record = get_artifact(signal_id, stage, kv_get=kv_get)
    return dict((record.get("deliveries") or {}).get(_delivery_key(role, chat_id)) or {})


def record_delivery(signal_id: str, stage: str, role: str, chat_id: str,
                    *, photo_message_id: int, text_message_id: int,
                    kv_get=None, kv_set=None) -> dict:
    """Commit an idempotent photo+text destination receipt.

    A delivery is complete only when both message ids exist.  Existing complete
    receipts are immutable; a retry therefore resumes missing destinations and
    never duplicates a completed one.
    """
    sid, chat = str(signal_id or ""), str(chat_id or "")
    photo_mid, text_mid = int(photo_message_id or 0), int(text_message_id or 0)
    if not sid or not chat or not photo_mid or not text_mid:
        raise ValueError("complete stage delivery requires signal, chat, photo and text ids")
    key = artifact_key(sid, stage)
    dkey = _delivery_key(role, chat)
    with _lock(key):
        record = _get(key, kv_get=kv_get)
        if is_cross_stage_artifact(record):
            raise ArtifactConflict(
                f"cross-stage artifact refused for {sid}/{canonical_stage(stage)}")
        deliveries = dict(record.get("deliveries") or {})
        old = dict(deliveries.get(dkey) or {})
        if old:
            if (int(old.get("photo_message_id") or 0) != photo_mid
                    or int(old.get("text_message_id") or 0) != text_mid):
                raise ArtifactConflict(
                    f"delivery replacement refused for {sid}/{canonical_stage(stage)}/{dkey}")
            return old
        receipt = {
            "role": str(role or "channel"),
            "chat_id": chat,
            "photo_message_id": photo_mid,
            "text_message_id": text_mid,
            "delivered_at": datetime.now(timezone.utc).isoformat(),
        }
        deliveries[dkey] = receipt
        record["deliveries"] = deliveries
        record["status"] = "PUBLISHED"
        _set(key, record, kv_set=kv_set)
        return receipt


def clear_memory_cache() -> None:
    """Test helper; durable records remain untouched."""
    _BYTES.clear()
