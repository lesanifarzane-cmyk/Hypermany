"""Deterministically restore the audit Telegram deletion/closure contract.

Arena snapshots may omit the large bot/messages_v7.py file.  Run after restoring
that file from bot/messages_v7.py.audit.gz; this replaces only the deletion and
retention block and makes no network/database calls.
"""
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "bot" / "messages_v7.py"
START = "def delete_message(chat_id: str, message_id: int) -> bool:"
END = "\n\ndef purge_candidate_alert_posts(candidate: SignalCandidate) -> int:"

BLOCK = r'''class TelegramDeleteCount(int):
    """Backward-compatible count carrying the full Bot API receipt."""

    def __new__(cls, value: int, receipt: Optional[dict] = None):
        obj = int.__new__(cls, int(value or 0))
        obj.receipt = dict(receipt or {})
        return obj


class TelegramPurgeResult(dict):
    """Legacy three-counter mapping plus a structured cleanup receipt."""

    def __init__(self, *args, receipt: Optional[dict] = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.receipt = dict(receipt or {})


def _normalise_delete_ids(message_ids) -> list[int]:
    ids: list[int] = []
    for value in message_ids or ():
        try:
            mid = int(value or 0)
        except (TypeError, ValueError):
            continue
        if mid > 0 and mid not in ids:
            ids.append(mid)
    return ids


def _delete_error_status(error_code: int, description: str) -> str:
    text = str(description or "").lower()
    # Desired-state semantics: if Telegram says the message is already absent,
    # cleanup is complete even though the delete call itself returned 400.
    if int(error_code or 0) == 400 and any(token in text for token in (
            "message to delete not found", "message_id_invalid")):
        return "ALREADY_ABSENT"
    if int(error_code or 0) in {408, 409, 429} or int(error_code or 0) >= 500:
        return "FAILED_RETRYABLE"
    return "FAILED_TERMINAL"


def _delete_receipt(*, endpoint: str, chat_id: str, ids: list[int],
                    status: str, attempts: int = 0, error_code: int = 0,
                    description: str = "") -> dict:
    resolved = list(ids) if status in {"DELETED", "ACKNOWLEDGED", "ALREADY_ABSENT",
                                      "NOOP_RESOLVED"} else []
    retryable = list(ids) if status == "FAILED_RETRYABLE" else []
    terminal = list(ids) if status in {"FAILED_TERMINAL", "SKIPPED_INVALID"} else []
    return {
        "schema": "telegram-delete-v1",
        "operation": str(endpoint),
        "chat_id": str(chat_id or ""),
        "requested_ids": list(ids),
        "status": status,
        "ok": len(resolved) == len(ids),
        "resolved_ids": resolved,
        "retryable_ids": retryable,
        "terminal_failed_ids": terminal,
        "telegram_acknowledged": status in {"DELETED", "ACKNOWLEDGED"},
        # deleteMessages returns only True and may skip already-absent IDs; it
        # cannot prove which member was physically deleted. Desired-state ACK
        # is retained without fabricating per-message physical deletion facts.
        "individual_deletion_verified": status == "DELETED" and len(ids) == 1,
        "attempts": int(attempts or 0),
        "api_error_code": int(error_code or 0),
        "api_description": str(description or "")[:500],
    }


def _tg_delete_request(endpoint: str, chat_id: str, ids: list[int]) -> dict:
    """One Telegram deletion request with classified, retry-safe outcome."""
    chat = str(chat_id or "")
    ids = _normalise_delete_ids(ids)
    if not ids:
        return _delete_receipt(endpoint=endpoint, chat_id=chat, ids=[],
                               status="NOOP_RESOLVED")
    if not TOKEN or not chat:
        # Missing runtime configuration can be repaired; never release the DB
        # payload as though Telegram had acknowledged deletion.
        return _delete_receipt(
            endpoint=endpoint, chat_id=chat, ids=ids,
            status="FAILED_RETRYABLE", description="missing token or chat id")

    data = {"chat_id": chat}
    if endpoint == "deleteMessage":
        data["message_id"] = int(ids[0])
    else:
        data["message_ids"] = json.dumps(ids)
    url = f"https://api.telegram.org/bot{TOKEN}/{endpoint}"
    for attempt in range(1, 4):
        try:
            with _chat_send_lock(chat):
                _tg_pace()
                response = _http_session().post(url, data=data, timeout=15)
        except Exception as exc:
            return _delete_receipt(
                endpoint=endpoint, chat_id=chat, ids=ids,
                status="FAILED_RETRYABLE", attempts=attempt,
                description=f"transport error: {type(exc).__name__}: {exc}")
        try:
            body = response.json()
        except Exception:
            body = {}
        if response.ok and bool(body.get("ok")):
            return _delete_receipt(
                endpoint=endpoint, chat_id=chat, ids=ids,
                status="DELETED" if endpoint == "deleteMessage" else "ACKNOWLEDGED",
                attempts=attempt)

        error_code = int(body.get("error_code") or response.status_code or 0)
        description = str(body.get("description") or getattr(response, "text", "") or "")
        status = _delete_error_status(error_code, description)
        if status == "FAILED_RETRYABLE" and error_code == 429 and attempt < 3:
            try:
                retry_after = int((body.get("parameters") or {}).get("retry_after") or 5)
            except Exception:
                retry_after = 5
            time.sleep(max(1, retry_after + 1))
            continue
        return _delete_receipt(
            endpoint=endpoint, chat_id=chat, ids=ids, status=status,
            attempts=attempt, error_code=error_code, description=description)
    return _delete_receipt(endpoint=endpoint, chat_id=chat, ids=ids,
                           status="FAILED_RETRYABLE", attempts=3,
                           description="retry budget exhausted")


def _merge_delete_receipts(receipts: list[dict], *, chat_id: str,
                           requested_ids: list[int]) -> dict:
    resolved: list[int] = []
    retryable: list[int] = []
    terminal: list[int] = []
    items = []
    for receipt in receipts:
        resolved.extend(receipt.get("resolved_ids") or [])
        retryable.extend(receipt.get("retryable_ids") or [])
        terminal.extend(receipt.get("terminal_failed_ids") or [])
        for mid in receipt.get("requested_ids") or []:
            items.append({
                "message_id": int(mid),
                "status": str(receipt.get("status") or "UNKNOWN"),
                "api_error_code": int(receipt.get("api_error_code") or 0),
                "api_description": str(receipt.get("api_description") or "")[:240],
            })
    resolved = list(dict.fromkeys(int(x) for x in resolved))
    retryable = [int(x) for x in dict.fromkeys(retryable) if int(x) not in resolved]
    terminal = [int(x) for x in dict.fromkeys(terminal)
                if int(x) not in resolved and int(x) not in retryable]
    if len(resolved) == len(requested_ids):
        status = "ALL_RESOLVED"
    elif resolved:
        status = "PARTIAL"
    elif retryable:
        status = "FAILED_RETRYABLE"
    else:
        status = "FAILED_TERMINAL"
    return {
        "schema": "telegram-delete-v1",
        "operation": "deleteMessages",
        "chat_id": str(chat_id or ""),
        "requested_ids": list(requested_ids),
        "status": status,
        "ok": len(resolved) == len(requested_ids),
        "resolved_ids": resolved,
        "retryable_ids": retryable,
        "terminal_failed_ids": terminal,
        "telegram_acknowledged": any(bool(r.get("telegram_acknowledged")) for r in receipts),
        "individual_deletion_verified": all(
            bool(r.get("individual_deletion_verified"))
            or str(r.get("status")) in {"ALREADY_ABSENT", "NOOP_RESOLVED"}
            for r in receipts),
        "attempts": sum(int(r.get("attempts") or 0) for r in receipts),
        "items": items,
    }


def delete_message_outcome(chat_id: str, message_id: int) -> dict:
    ids = _normalise_delete_ids([message_id])
    if not ids:
        return _delete_receipt(endpoint="deleteMessage", chat_id=str(chat_id or ""),
                               ids=[], status="SKIPPED_INVALID",
                               description="invalid message id")
    return _tg_delete_request("deleteMessage", str(chat_id or ""), ids)


def delete_message(chat_id: str, message_id: int) -> bool:
    """Legacy bool wrapper; use :func:`delete_message_outcome` for auditing."""
    return bool(delete_message_outcome(chat_id, message_id).get("ok"))


def delete_messages_outcome(chat_id: str, message_ids) -> dict:
    """Delete a bounded package and retain per-ID outcome classes."""
    ids = _normalise_delete_ids(message_ids)
    chat = str(chat_id or "")
    if not ids:
        return _delete_receipt(endpoint="deleteMessages", chat_id=chat, ids=[],
                               status="NOOP_RESOLVED")
    receipts: list[dict] = []
    for start in range(0, len(ids), 100):
        chunk = ids[start:start + 100]
        if len(chunk) == 1:
            receipts.append(_tg_delete_request("deleteMessage", chat, chunk))
            continue
        batch = _tg_delete_request("deleteMessages", chat, chunk)
        # A malformed member or an older Bot API can reject the whole batch.
        # Only deterministic 400/404 is decomposed; transport/rate/permission
        # failures remain intact for a later retry rather than being multiplied.
        if (not batch.get("ok") and int(batch.get("api_error_code") or 0) in {400, 404}
                and str(batch.get("status")) != "ALREADY_ABSENT"):
            receipts.extend(_tg_delete_request("deleteMessage", chat, [mid])
                            for mid in chunk)
        else:
            receipts.append(batch)
    return _merge_delete_receipts(receipts, chat_id=chat, requested_ids=ids)


def delete_messages(chat_id: str, message_ids) -> int:
    """Backward-compatible resolved count carrying ``.receipt`` metadata."""
    receipt = delete_messages_outcome(chat_id, message_ids)
    return TelegramDeleteCount(len(receipt.get("resolved_ids") or []), receipt)


def _candidate_message_package(candidate: SignalCandidate) -> dict:
    """Collect only the unconfirmed package, grouped by destination chat."""
    md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
    try:
        chain = _setup_chain_get(candidate)
    except Exception:
        chain = {}

    education = [
        md.get("education_separator_message_id"),
        md.get("education_chart_message_id"),
        md.get("education_message_id"),
        chain.get("edu"),
    ]
    execution = [
        md.get("alerts_short_message_id"), md.get("approaching_message_id"),
        md.get("pro_separator_message_id"),
    ]
    execution.extend(chain.get(key) for key in (
        "anchor_pro", "anchor_photo", "edu_short", "slot", "slot_photo",
        "upd", "approach", "approach_photo", "watch_a", "pro",
    ))
    # Older rows stored boolean ``1`` instead of the separator receipt. Never
    # mistake that flag for Telegram message #1; new rows carry an explicit tag.
    if chain.get("pro_sep_is_message"):
        execution.append(chain.get("pro_sep"))
    journal = [chain.get("sig_approach"), chain.get("sig_approach_photo")]
    # Several deployments intentionally point two logical lanes at one channel.
    # Merge rather than using a dict literal (which silently overwrote one lane).
    package: Dict[str, List] = {}
    for chat, values in (
        (str(CHAT_ID_EDUCATION or CHAT_ID_ADMIN), education),
        (str(CHAT_ID_EXECUTION or CHAT_ID_ADMIN), execution),
        (str(CHAT_ID_VIVA_SIGNALS or ""), journal),
    ):
        if chat:
            package.setdefault(chat, []).extend(values)
    return package


def purge_unconfirmed_candidate_package(
    candidate: SignalCandidate, *, return_details: bool = False,
):
    """Retire known unconfirmed posts and preserve a verifiable API receipt.

    Candidate IDs/payload remain untouched here.  Only the later atomic closure
    transaction may make the row retention-eligible.
    """
    empty_receipt = {
        "schema": "telegram-purge-v1",
        "signal_id": str(getattr(candidate, "signal_id", "") or ""),
        "status": "NOOP_RESOLVED", "lanes": [], "attempted": 0,
        "resolved": 0, "retryable": 0, "terminal_failed": 0,
    }
    empty = TelegramPurgeResult(
        {"attempted": 0, "deleted": 0, "failed": 0}, receipt=empty_receipt)
    try:
        from database.candidate_store import candidate_status
        if candidate_status(str(candidate.signal_id)).upper() == "CONFIRMED":
            empty.receipt["status"] = "BLOCKED_CONFIRMED"
            return empty if return_details else 0
    except Exception as exc:
        receipt = dict(empty_receipt, status="BLOCKED_LIFECYCLE_UNKNOWN",
                       retryable=1, reason=f"{type(exc).__name__}: {exc}")
        blocked = TelegramPurgeResult(
            {"attempted": 0, "deleted": 0, "failed": 1}, receipt=receipt)
        return blocked if return_details else 0

    attempted = resolved = 0
    lane_receipts: list[dict] = []
    for chat, values in _candidate_message_package(candidate).items():
        ids = _normalise_delete_ids(values)
        if not ids:
            continue
        attempted += len(ids)
        done = delete_messages(chat, ids) if chat else TelegramDeleteCount(0)
        count = min(len(ids), max(0, int(done or 0)))
        receipt = getattr(done, "receipt", None)
        if not isinstance(receipt, dict) or not receipt:
            # Compatibility for tests/embedders monkeypatching the legacy int
            # API. Unknown remainder stays retryable, never terminal.
            receipt = {
                "schema": "telegram-delete-v1", "operation": "compatibility-wrapper",
                "chat_id": str(chat or ""), "requested_ids": list(ids),
                "status": "ALL_RESOLVED" if count == len(ids) else "PARTIAL",
                "ok": count == len(ids), "resolved_ids": list(ids[:count]),
                "retryable_ids": list(ids[count:]), "terminal_failed_ids": [],
                "telegram_acknowledged": count > 0,
                "individual_deletion_verified": False,
            }
        lane_receipts.append(receipt)
        resolved += len(receipt.get("resolved_ids") or [])

    retryable = sum(len(r.get("retryable_ids") or []) for r in lane_receipts)
    terminal_failed = sum(len(r.get("terminal_failed_ids") or []) for r in lane_receipts)
    failed = max(0, attempted - resolved)
    package_receipt = {
        "schema": "telegram-purge-v1",
        "signal_id": str(candidate.signal_id),
        "status": ("VERIFIED_ABSENT" if failed == 0
                   else "PARTIAL" if resolved else
                   "FAILED_RETRYABLE" if retryable else "FAILED_TERMINAL"),
        "attempted": attempted,
        "resolved": resolved,
        "retryable": retryable,
        "terminal_failed": terminal_failed,
        "lanes": lane_receipts,
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    # Attempt receipts aid diagnosis but are deliberately separate from the
    # final closure key written atomically with telegram_purged_at.
    attempt_persisted = False
    try:
        from database.bot_kv import set_json
        attempt_persisted = bool(set_json(
            f"telegram_delete_attempt:{candidate.signal_id}", package_receipt))
    except Exception:
        attempt_persisted = False
    package_receipt["attempt_receipt_persisted"] = attempt_persisted
    result = TelegramPurgeResult(
        {"attempted": attempted, "deleted": resolved, "failed": failed},
        receipt=package_receipt)
    return result if return_details else resolved


def purge_stale_unconfirmed_posts(limit: int = 100) -> dict:
    """Bounded cleanup: closure receipt first, relational purge mark second."""
    from database.candidate_store import (
        get_telegram_cleanup_candidates, mark_candidate_telegram_purged,
    )
    active_h = max(1, int(os.getenv("UNCONFIRMED_TELEGRAM_RETENTION_HOURS", "24") or 24))
    grace_h = max(0, int(os.getenv("RESOLVED_TELEGRAM_GRACE_HOURS", "1") or 1))
    rows = get_telegram_cleanup_candidates(active_h, grace_h, limit=limit)
    out = {"candidates": 0, "messages": 0, "retry": 0, "timed_out": 0}
    for candidate in rows:
        result = purge_unconfirmed_candidate_package(candidate, return_details=True)
        out["messages"] += int(result.get("deleted") or 0)
        timed_out = False
        try:
            made = datetime.fromisoformat(
                str(candidate.created_at or "").replace("Z", "+00:00"))
            if made.tzinfo is None:
                made = made.replace(tzinfo=timezone.utc)
            timed_out = (
                datetime.now(timezone.utc) - made.astimezone(timezone.utc)
            ).total_seconds() >= 48 * 3600
        except Exception:
            timed_out = False

        receipt = dict(getattr(result, "receipt", {}) or {})
        verified = (int(result.get("failed") or 0) == 0
                    and str(receipt.get("status") or "") == "VERIFIED_ABSENT")
        if verified or timed_out:
            receipt["closure_status"] = (
                "VERIFIED_ABSENT" if verified else "TELEGRAM_48H_TIMEOUT")
            receipt["closed_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            if mark_candidate_telegram_purged(
                    str(candidate.signal_id), receipt=receipt):
                out["candidates"] += 1
                if timed_out and not verified:
                    out["timed_out"] += 1
                # Auxiliary app mirrors may be released only after closure was
                # durably committed with the SQL mark.
                try:
                    from database.bot_kv import delete_keys, set_json
                    sid = str(candidate.signal_id)
                    delete_keys([
                        f"app_chart|{sid}", f"app_msg|{sid}|compact",
                        f"app_msg|{sid}|update", f"app_msg|{sid}|approach",
                    ])
                    set_json(f"setup_chain|{_public_code(candidate)}", {
                        "telegram_purged_at": receipt["closed_at"]
                    })
                except Exception:
                    pass
            else:
                out["retry"] += 1
        else:
            out["retry"] += 1
    return out
'''

text = PATH.read_text()
a = text.index(START)
b = text.index(END, a)
PATH.write_text(text[:a] + BLOCK + text[b:])
print(PATH, "telegram durability block restored")
