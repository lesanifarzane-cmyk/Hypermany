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

import hashlib
import json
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


def _frame_hash(frame) -> str:
    if frame is None or getattr(frame, "empty", True):
        return ""
    try:
        work = frame.copy()
        if "timestamp" not in work.columns:
            work = work.reset_index()
            if "timestamp" not in work.columns and len(work.columns):
                work = work.rename(columns={work.columns[0]: "timestamp"})
        cols = [c for c in ("timestamp", "open", "high", "low", "close", "volume", "turnover")
                if c in work.columns]
        if not cols:
            return ""
        payload = work[cols].to_json(
            orient="split", date_format="iso", date_unit="ns", double_precision=15)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()
    except Exception:
        return ""


def render_once(signal_id: str, stage: str, frame,
                renderer: Callable, *, chart_tf: str = "", evidence=None,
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
        file_id = str(record.get("file_id") or "")
        if file_id:
            return None, file_id, record
        if key in _BYTES:
            return _BYTES[key], "", record

        stamp = str(record.get("frame_last_ts") or "")
        if stamp:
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
        evidence_sha = _stable_hash(evidence or {})
        expected_frame = str(record.get("frame_sha256") or "")
        expected_evidence = str(record.get("evidence_sha256") or "")
        if expected_frame and frame_sha and expected_frame != frame_sha:
            raise ArtifactConflict(
                f"immutable frame mismatch for {sid}/{stage_name}: "
                f"{expected_frame} != {frame_sha}")
        if expected_evidence and expected_evidence != evidence_sha:
            raise ArtifactConflict(
                f"immutable evidence mismatch for {sid}/{stage_name}: "
                f"{expected_evidence} != {evidence_sha}")

        if not record.get("frame_last_ts"):
            record.update({
                "signal_id": sid,
                "stage": stage_name,
                "frame_last_ts": stamp,
                "frame_sha256": frame_sha,
                "evidence_sha256": evidence_sha,
                "chart_tf": str(chart_tf or "").lower(),
                "reserved_at": datetime.now(timezone.utc).isoformat(),
                "status": "RESERVED",
            })
            _set(key, record, kv_set=kv_set)
        else:
            # Upgrade an early record created before frame/evidence fingerprints
            # existed, without permitting replacement of populated identities.
            changed = False
            if frame_sha and not record.get("frame_sha256"):
                record["frame_sha256"] = frame_sha
                changed = True
            if not record.get("evidence_sha256"):
                record["evidence_sha256"] = evidence_sha
                changed = True
            if changed:
                _set(key, record, kv_set=kv_set)

        png = renderer(frozen)
        if not png:
            return None, "", record
        png = bytes(png)
        digest = hashlib.sha256(png).hexdigest()
        expected = str(record.get("sha256") or "")
        if expected and expected != digest:
            raise ArtifactConflict(
                f"immutable artifact mismatch for {sid}/{stage_name}: "
                f"{expected} != {digest}")
        record.update({
            "sha256": digest,
            "byte_size": len(png),
            "status": "RENDERED",
            "rendered_at": record.get("rendered_at") or datetime.now(timezone.utc).isoformat(),
        })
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
