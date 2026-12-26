"""Dedicated Telegram transport and durable outbox worker."""
from __future__ import annotations

import hashlib
import html as _html
import json
import logging
import random
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from smart_money.formatting import format_event
from smart_money.store import SqlRadarStore


logger = logging.getLogger("smart_money.telegram")
EXPECTED_VIVA_MON_SIGNALS_TITLE = "VIVA-MON-SIGNALS"
DEFAULT_SEPARATOR_STICKER_PATH = (
    Path(__file__).resolve().parents[1] / "assets" / "stickers" / "sm_separator.webp"
)
DEFAULT_SEPARATOR_TEXT = "✦ ━━━━━━━━━━━━━━ ✦"

_TG_HTML_TAG_RE = re.compile(
    r"</?(?:b|strong|i|em|u|ins|s|strike|del|code|pre|blockquote|tg-spoiler)>|"
    r"<a\s+href=\"[^\"<>]+\">|</a>",
    re.IGNORECASE,
)
_TG_HTML_ENTITY_RE = re.compile(r"&(?:#\d+|#x[0-9a-fA-F]+|amp|lt|gt|quot);")


def sanitize_telegram_html(text: str) -> str:
    """Escape stray ``<``, ``>``, ``&`` while preserving valid Telegram HTML tags."""
    src = str(text or "")
    out: list[str] = []
    pos = 0
    for m in _TG_HTML_TAG_RE.finditer(src):
        chunk = src[pos:m.start()]
        if chunk:
            chunk = _TG_HTML_ENTITY_RE.sub(lambda em: f"\x00ENT:{em.group(0)}\x00", chunk)
            chunk = chunk.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            chunk = re.sub(r"\x00ENT:([^\x00]+)\x00", r"\1", chunk)
            out.append(chunk)
        out.append(m.group(0))
        pos = m.end()
    tail = src[pos:]
    if tail:
        tail = _TG_HTML_ENTITY_RE.sub(lambda em: f"\x00ENT:{em.group(0)}\x00", tail)
        tail = tail.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        tail = re.sub(r"\x00ENT:([^\x00]+)\x00", r"\1", tail)
        out.append(tail)
    return "".join(out)


def strip_telegram_html(text: str) -> str:
    """Fallback plain-text renderer used only if Telegram rejects HTML entities."""
    return _html.unescape(_TG_HTML_TAG_RE.sub("", str(text or "")))


def telegram_message_link(chat_id: str, message_id: int, *,
                          username: str = "") -> str:
    """Return a public (t.me/<user>/<id>) or internal (t.me/c/<id>/<mid>) URL."""
    try:
        mid = int(message_id or 0)
    except (TypeError, ValueError):
        return ""
    if mid <= 0:
        return ""
    handle = str(username or "").strip().lstrip("@")
    if handle:
        return f"https://t.me/{handle}/{mid}"
    raw = str(chat_id or "").strip()
    if raw.startswith("-100") and raw[4:].isdigit():
        return f"https://t.me/c/{raw[4:]}/{mid}"
    if raw.startswith("@") and raw[1:].replace("_", "").isalnum():
        return f"https://t.me/{raw[1:]}/{mid}"
    return ""


class TelegramDeliveryError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = True,
                 retry_after_seconds: int = 0):
        super().__init__(message)
        self.retryable = bool(retryable)
        self.retry_after_seconds = max(0, int(retry_after_seconds))


class DedicatedTelegramPublisher:
    def __init__(self, token: str, chat_id: str, *, timeout_seconds: float = 12.0,
                 expected_title: str = EXPECTED_VIVA_MON_SIGNALS_TITLE,
                 opener=None):
        if not str(token).strip() or not str(chat_id).strip():
            raise ValueError("dedicated Telegram token and chat id are required")
        self.token = str(token).strip()
        self.chat_id = str(chat_id).strip()
        self.expected_title = str(expected_title).strip()
        if not self.expected_title:
            raise ValueError("exact Telegram destination title is required")
        self.timeout_seconds = float(timeout_seconds)
        self._opener = opener or urllib.request.urlopen
        self.chat_username = ""

    def message_link(self, message_id: int) -> str:
        return telegram_message_link(
            self.chat_id, message_id, username=getattr(self, "chat_username", ""))

    def _call(self, method: str, payload: dict) -> dict:
        request = urllib.request.Request(
            f"https://api.telegram.org/bot{self.token}/{method}",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST", headers={"Content-Type": "application/json",
                                    "User-Agent": "VIVA-Smart-Money-Radar/1"})
        try:
            with self._opener(request, timeout=self.timeout_seconds) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            retry_after = 0
            try:
                body = json.loads(exc.read().decode("utf-8"))
                retry_after = int(((body.get("parameters") or {}).get(
                    "retry_after") or 0))
                description = str(body.get("description") or exc.reason)
            except Exception:
                description = str(exc.reason)
            retryable = exc.code == 429 or exc.code >= 500
            raise TelegramDeliveryError(
                f"Telegram HTTP {exc.code}: {description}", retryable=retryable,
                retry_after_seconds=retry_after) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise TelegramDeliveryError(
                f"Telegram transport failed: {exc}", retryable=True) from exc
        except Exception as exc:
            raise TelegramDeliveryError(
                "Telegram returned invalid JSON", retryable=True) from exc
        if not body.get("ok"):
            description = str(body.get("description") or "Telegram rejected message")
            code = int(body.get("error_code") or 0)
            retry_after = int(((body.get("parameters") or {}).get(
                "retry_after") or 0))
            raise TelegramDeliveryError(
                description, retryable=(code == 429 or code >= 500),
                retry_after_seconds=retry_after)
        result = body.get("result")
        if not isinstance(result, dict):
            raise TelegramDeliveryError("Telegram response omitted result")
        return dict(result)

    def verify_destination(self, *, enforce_title: bool = True) -> dict:
        """Read-only proof for the primary Smart Money channel.

        Always verifies bot identity (``getMe``), exact numeric ``chat_id``,
        ``type == 'channel'``, and posting permission (``getChatMember``).
        When ``enforce_title`` is ``False`` (used at runtime after the owner
        renames a channel in Telegram), a title change is logged instead of
        aborting startup with ``FAILED_ISOLATED``.
        """
        identity = self._call("getMe", {})
        bot_id = int(identity.get("id") or 0)
        if bot_id <= 0 or not bool(identity.get("is_bot")):
            raise TelegramDeliveryError(
                "Telegram bot identity proof failed", retryable=False)
        chat = self._call("getChat", {"chat_id": self.chat_id})
        if str(chat.get("id") or "") != self.chat_id:
            raise TelegramDeliveryError(
                "Telegram destination identity mismatch", retryable=False)
        if str(chat.get("type") or "") != "channel":
            raise TelegramDeliveryError(
                "Smart Money destination is not a Telegram channel",
                retryable=False)
        actual_title = str(chat.get("title") or "").strip()
        if actual_title != self.expected_title:
            if enforce_title:
                raise TelegramDeliveryError(
                    "Telegram destination title is not exact VIVA-MON-SIGNALS",
                    retryable=False)
            logger.warning(
                "smart_money_primary_title_changed chat_id=%s actual=%r expected=%r",
                self.chat_id, actual_title, self.expected_title,
            )
        membership = self._call("getChatMember", {
            "chat_id": self.chat_id, "user_id": bot_id})
        status = str(membership.get("status") or "")
        can_post = bool(
            status == "creator"
            or (status == "administrator"
                and membership.get("can_post_messages") is True))
        if not can_post:
            raise TelegramDeliveryError(
                "current VIVA bot lacks post permission in VIVA-MON-SIGNALS",
                retryable=False)
        self.chat_username = str(chat.get("username") or "").strip().lstrip("@")
        return {
            "bot_id": bot_id,
            "chat_id": self.chat_id,
            "chat_type": "channel",
            "chat_title": actual_title or self.expected_title,
            "membership_status": status,
            "can_post_messages": True,
        }

    def send(self, text: str, *, reply_to_message_id: int = 0,
             reply_markup: dict | None = None,
             disable_notification: bool = False) -> int:
        payload = {
            "chat_id": self.chat_id,
            "text": str(text),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if disable_notification:
            payload["disable_notification"] = True
        if reply_to_message_id > 0:
            payload["reply_parameters"] = {
                "message_id": int(reply_to_message_id),
                "allow_sending_without_reply": False,
            }
        if isinstance(reply_markup, dict) and reply_markup:
            payload["reply_markup"] = reply_markup
        result = self._call("sendMessage", payload)
        message_id = int(result.get("message_id") or 0)
        if message_id <= 0:
            raise TelegramDeliveryError("Telegram response omitted message_id")
        return message_id

    def send_sticker(self, *, file_id: str = "", sticker_bytes: bytes = b"",
                     filename: str = "separator.webp",
                     disable_notification: bool = True) -> tuple[int, str]:
        """Send a static WEBP sticker by cached ``file_id`` or multipart upload."""
        if file_id:
            payload = {
                "chat_id": self.chat_id,
                "sticker": str(file_id),
                "disable_notification": bool(disable_notification),
            }
            result = self._call("sendSticker", payload)
        elif sticker_bytes:
            result = _telegram_post_file(
                self.token, "sendSticker",
                fields={
                    "chat_id": self.chat_id,
                    "disable_notification": "true" if disable_notification else "false",
                },
                file_field="sticker", file_bytes=bytes(sticker_bytes),
                filename=filename, content_type="image/webp",
                timeout_seconds=self.timeout_seconds, opener=self._opener,
            )
        else:
            raise ValueError("either file_id or sticker_bytes is required")
        message_id = int(result.get("message_id") or 0)
        sticker_obj = result.get("sticker") if isinstance(result.get("sticker"), dict) else {}
        returned_id = str(sticker_obj.get("file_id") or file_id or "")
        return message_id, returned_id

    def edit_text(self, message_id: int, text: str) -> bool:
        """Replace a sent message text (owner 2026-12-26: fired TP numbers on
        the main confirmation card link to win-rate channel receipts)."""
        mid = int(message_id or 0)
        if mid <= 0 or not str(text or "").strip():
            return False
        payload = {
            "chat_id": self.chat_id,
            "message_id": mid,
            "text": sanitize_telegram_html(text),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        try:
            self._call("editMessageText", payload)
            return True
        except TelegramDeliveryError as exc:
            if "message is not modified" in str(exc).lower():
                return True
            if "parse entities" in str(exc).lower():
                fallback = dict(payload)
                fallback["text"] = strip_telegram_html(text)
                fallback.pop("parse_mode", None)
                try:
                    self._call("editMessageText", fallback)
                    return True
                except Exception:
                    return False
            logger.warning("dedicated_edit_text_failed mid=%s error=%s",
                           mid, str(exc)[:160])
            return False

    def edit_reply_markup(self, message_id: int, reply_markup: dict) -> bool:
        """Attach or replace an inline keyboard on a previously sent post."""
        if int(message_id or 0) <= 0 or not isinstance(reply_markup, dict):
            return False
        payload = {
            "chat_id": self.chat_id,
            "message_id": int(message_id),
            "reply_markup": reply_markup,
        }
        try:
            self._call("editMessageReplyMarkup", payload)
            return True
        except TelegramDeliveryError as exc:
            if "omitted result" in str(exc) or "message is not modified" in str(exc).lower():
                return True
            raise


@dataclass
class OutboxWorker:
    store: SqlRadarStore
    publisher: DedicatedTelegramPublisher
    max_attempts: int = 8
    formatter: Callable = format_event
    # Optional second channel (VIVASMC-Chanel). Every delivered position gets a
    # chart there; a chart failure is retried and counted, never silent.
    details: object = None
    symbol_resolver: Callable = None
    candle_fetcher: Callable = None
    chart_renderer: Callable = None
    chart_failures: int = 0
    chart_sent: int = 0
    # First messages need >= 3 same-direction wallets (owner rule). Updates to an
    # already delivered message bypass this gate.
    signal_gate: Callable = None
    # Runtime Smart Money publication is aggregate-only: individual wallet
    # events are suppressed in the confirmed signal channel.  Per-wallet simple
    # charts in the details channel remain opt-in (``per_wallet_charts``) because
    # owner rules prefer ALBROX charts on confirmed aggregate entry & final exit.
    aggregate_only: bool = False
    per_wallet_charts: bool = False

    def _send_details(self, event, position, *, silent: bool = False) -> None:
        if self.details is None:
            return
        from smart_money.charts import (chart_caption, fetch_ourbit_candles,
                                        render_position_chart)
        try:
            symbol = self.symbol_resolver(event.asset) if self.symbol_resolver else None
            if not symbol:
                if not silent:
                    self.details.send_text(
                        f"⚠️ چارت در دسترس نیست: {_html.escape(str(event.asset or ''), quote=False)} "
                        f"در Ourbit فهرست نشده | شناسه: {_html.escape(str(event.event_id or ''), quote=False)}")
                self.chart_failures += 1
                return
            fetch = self.candle_fetcher or fetch_ourbit_candles
            render = self.chart_renderer or render_position_chart
            candles = fetch(symbol, end_ms=int(event.event_time_ms))
            png = render(candles, symbol=symbol, direction=event.direction,
                         entry_price=event.entry_price,
                         entry_time_ms=int(event.event_time_ms))
            self.details.send_chart(png, chart_caption(event, symbol=symbol))
            self.chart_sent += 1
        except Exception as exc:  # chart failures must not block text delivery
            self.chart_failures += 1
            logger.warning("smart_money_chart_failed event_id=%s error=%s",
                           event.event_id, str(exc)[:200])

    def _deliver_aggregate_only(self, event, delivery, *, now_ms: int) -> bool:
        """Suppress per-event main posts; optionally retain capped tiered charts."""
        from smart_money.aggregate import ACTIVITY_WINDOW_MS
        from smart_money.selection import TIER_A_ALT_CORE, TIER_B_PROVEN_CRYPTO
        from smart_money.tiers import wallet_tier
        try:
            position = self.store.get_position(event.wallet, event.asset)
            if position is None:
                self.store.mark_aggregate_only_event(
                    event.event_id, detail="AGGREGATE_ONLY_POSITION_MISSING")
                return True
            base_type = str(getattr(event.base_event_type, "value",
                                    event.base_event_type) or "").upper()
            # CLOSE / REDUCE / INCREASE / LIQUIDATION are never published
            # individually in aggregate-only mode and must not retry into FAILED.
            if base_type not in {"OPEN", "REVERSE"}:
                self.store.mark_aggregate_only_event(
                    event.event_id, detail="PER_EVENT_UPDATE_SUPPRESSED")
                return True
            if self.per_wallet_charts and self.details is not None:
                wallet_row = self.store.get_wallet(event.wallet) or {}
                metrics = wallet_row.get("metrics") or {}
                tier = str(wallet_row.get("selection_tier") or "")
                qualifies = (
                    tier in {TIER_A_ALT_CORE, TIER_B_PROVEN_CRYPTO}
                    and wallet_tier(metrics) is not None
                )
                if qualifies and (self.signal_gate is None
                                  or self.signal_gate(event)):
                    event_time = int(getattr(event, "event_time_ms", 0) or now_ms)
                    window_start = event_time // ACTIVITY_WINDOW_MS * ACTIVITY_WINDOW_MS
                    # Dedicated budget key so optional per-wallet charts cannot
                    # starve ALBROX aggregate entry/exit charts on the same asset.
                    if self.store.reserve_chart_slot(
                            f"wallet:{event.asset}", window_start, maximum=2):
                        self._send_details(event, position, silent=True)
            self.store.mark_aggregate_only_event(
                event.event_id, detail="PER_EVENT_TEXT_SUPPRESSED")
            return True
        except Exception as exc:
            attempts = int(delivery.get("delivery_attempts") or 1)
            terminal = attempts >= max(1, self.max_attempts)
            self.store.mark_delivery_retry(
                event.event_id, error=f"AGGREGATE_ONLY:{exc}",
                next_attempt_ms=now_ms + 60_000, terminal=terminal)
            logger.exception("smart_money_aggregate_only_event_failed event_id=%s",
                             event.event_id)
            return True

    def deliver_once(self, *, now_ms: int | None = None) -> bool:
        now = int(now_ms or int(time.time() * 1000))
        claimed = self.store.claim_next_delivery(now_ms=now)
        if claimed is None:
            return False
        event, delivery = claimed
        if self.aggregate_only:
            return self._deliver_aggregate_only(event, delivery, now_ms=now)
        try:
            position = self.store.get_position(event.wallet, event.asset)
            if position is None:
                raise TelegramDeliveryError(
                    "durable position missing for persisted event", retryable=False)
            wallet = self.store.get_wallet(event.wallet) or {}
            metrics = wallet.get("metrics") or {}
            rank = int(wallet.get("rank_value") or 0)
            text = self.formatter(
                event, position, metrics=metrics, wallet_rank=rank,
                selection_tier=str(wallet.get("selection_tier") or ""),
                awakened_after_days=int(
                    event.details.get("awakened_after_days") or 0))
            parent_id = self.store.parent_message_id(event)
            if parent_id == 0 and self.signal_gate is not None and not self.signal_gate(event):
                attempts = int(delivery.get("delivery_attempts") or 1)
                self.store.mark_delivery_retry(
                    event.event_id, error="BELOW_SAME_DIRECTION_THRESHOLD",
                    next_attempt_ms=now + 300_000,
                    terminal=attempts >= max(1, self.max_attempts))
                return True
            message_id = self.publisher.send(
                text, reply_to_message_id=parent_id)
            self.store.mark_delivered(event, message_id, delivered_at_ms=now)
            self._send_details(event, position)
            return True
        except TelegramDeliveryError as exc:
            attempts = int(delivery.get("delivery_attempts") or 1)
            terminal = (not exc.retryable) or attempts >= max(1, self.max_attempts)
            if exc.retry_after_seconds:
                delay_seconds = exc.retry_after_seconds
            else:
                cap = min(900.0, 2.0 ** min(attempts, 9))
                delay_seconds = random.uniform(max(1.0, cap * 0.5), cap)
            self.store.mark_delivery_retry(
                event.event_id, error=str(exc),
                next_attempt_ms=now + int(delay_seconds * 1000),
                terminal=terminal)
            logger.warning(
                "smart_money_delivery_failed event_id=%s attempts=%s terminal=%s error=%s",
                event.event_id, attempts, terminal, str(exc)[:200])
            return True
        except Exception as exc:
            attempts = int(delivery.get("delivery_attempts") or 1)
            terminal = attempts >= max(1, self.max_attempts)
            delay_seconds = random.uniform(2.0, min(900.0, 2.0 ** min(attempts, 9)))
            self.store.mark_delivery_retry(
                event.event_id, error=f"UNEXPECTED:{exc}",
                next_attempt_ms=now + int(delay_seconds * 1000),
                terminal=terminal)
            logger.exception("smart_money_delivery_unexpected event_id=%s", event.event_id)
            return True

    def deliver_report_once(self, *, now_ms: int | None = None) -> bool:
        now = int(now_ms or int(time.time() * 1000))
        report = self.store.claim_next_report(now_ms=now)
        if report is None:
            return False
        try:
            message_id = self.publisher.send(str(report.get("payload_text") or ""))
            self.store.mark_report_delivered(
                str(report["report_id"]), message_id, delivered_at_ms=now)
            return True
        except TelegramDeliveryError as exc:
            attempts = int(report.get("delivery_attempts") or 1)
            terminal = (not exc.retryable) or attempts >= max(1, self.max_attempts)
            cap = min(900.0, 2.0 ** min(attempts, 9))
            delay = exc.retry_after_seconds or random.uniform(max(1.0, cap * 0.5), cap)
            self.store.mark_report_retry(
                str(report["report_id"]), error=str(exc),
                next_attempt_ms=now + int(delay * 1000), terminal=terminal)
            return True
        except Exception as exc:
            attempts = int(report.get("delivery_attempts") or 1)
            terminal = attempts >= max(1, self.max_attempts)
            delay = random.uniform(2.0, min(900.0, 2.0 ** min(attempts, 9)))
            self.store.mark_report_retry(
                str(report["report_id"]), error=f"UNEXPECTED:{exc}",
                next_attempt_ms=now + int(delay * 1000), terminal=terminal)
            logger.exception("smart_money_report_delivery_unexpected report_id=%s",
                             report.get("report_id"))
            return True

    def run(self, stop_event: threading.Event, *, idle_seconds: float = 1.0) -> None:
        while not stop_event.is_set():
            worked = self.deliver_once()
            if not worked:
                worked = self.deliver_report_once()
            if not worked:
                stop_event.wait(max(0.1, float(idle_seconds)))


class DetailsChartPublisher:
    """Second channel (VIVASMC-Chanel): charts for every Smart Money position.

    Uses the same bot as the primary publisher. Only sendPhoto is used here;
    the primary VIVA-MON-SIGNALS channel stays text-only.
    """

    def __init__(self, token: str, chat_id: str, *, expected_title: str = "VIVASMC-Chanel",
                 timeout_seconds: float = 20.0, opener=None):
        if not str(token).strip() or not str(chat_id).strip():
            raise ValueError("details Telegram token and chat id are required")
        self.token = str(token).strip()
        self.chat_id = str(chat_id).strip()
        self.expected_title = str(expected_title).strip()
        self.timeout_seconds = float(timeout_seconds)
        self._opener = opener or urllib.request.urlopen
        self.chat_username = ""

    def _post_multipart(self, method: str, fields: dict, *, photo: bytes = b"",
                        photo_name: str = "chart.png",
                        file_field: str = "photo") -> dict:
        boundary = "----vivasmc" + hashlib.sha256(
            (method + str(time.time())).encode()).hexdigest()[:16]
        parts = []
        for key, value in fields.items():
            parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"'
                          f'\r\n\r\n{value}\r\n').encode("utf-8"))
        if photo:
            parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
                          f'filename="{photo_name}"\r\nContent-Type: image/png\r\n\r\n')
                         .encode("utf-8") + photo + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(parts)
        request = urllib.request.Request(
            f"https://api.telegram.org/bot{self.token}/{method}", data=body, method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                     "User-Agent": "VIVA-Smart-Money-Radar/1"})
        try:
            with self._opener(request, timeout=self.timeout_seconds) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            retry_after = 0
            try:
                payload = json.loads(exc.read().decode("utf-8"))
                retry_after = int(((payload.get("parameters") or {}).get("retry_after") or 0))
                description = str(payload.get("description") or exc.reason)
            except Exception:
                description = str(exc.reason)
            raise TelegramDeliveryError(
                f"Telegram HTTP {exc.code}: {description}",
                retryable=(exc.code == 429 or exc.code >= 500),
                retry_after_seconds=retry_after) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise TelegramDeliveryError(f"Telegram transport failed: {exc}", retryable=True) from exc
        if not result.get("ok"):
            raise TelegramDeliveryError(str(result.get("description") or "rejected"),
                                        retryable=int(result.get("error_code") or 0) >= 500)
        payload = result.get("result")
        return dict(payload) if isinstance(payload, dict) else {}

    def message_link(self, message_id: int) -> str:
        return telegram_message_link(
            self.chat_id, message_id, username=getattr(self, "chat_username", ""))

    def verify_destination(self, *, enforce_title: bool = True) -> dict:
        chat = self._post_multipart("getChat", {"chat_id": self.chat_id})
        if chat.get("id") is not None and str(chat.get("id") or "") != self.chat_id:
            raise TelegramDeliveryError(
                "details destination identity mismatch", retryable=False)
        raw_title = str(chat.get("title") or "").strip()
        title = re.sub(r"^[^0-9A-Za-z]+", "", raw_title).strip()
        if title != self.expected_title:
            if enforce_title:
                raise TelegramDeliveryError(
                    "details destination title is not exact VIVASMC-Chanel", retryable=False)
            logger.warning(
                "smart_money_details_title_changed chat_id=%s actual=%r expected=%r",
                self.chat_id, raw_title, self.expected_title,
            )
        self.chat_username = str(chat.get("username") or "").strip().lstrip("@")
        return chat

    def send_text(self, text: str, *, disable_notification: bool = False) -> int:
        fields = {
            "chat_id": self.chat_id,
            "text": sanitize_telegram_html(text),
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }
        if disable_notification:
            fields["disable_notification"] = "true"
        try:
            result = self._post_multipart("sendMessage", fields)
        except TelegramDeliveryError as exc:
            if "can't parse entities" not in str(exc).lower():
                raise
            logger.warning("smart_money_details_html_fallback error=%s", str(exc)[:160])
            plain_fields = {
                "chat_id": self.chat_id,
                "text": strip_telegram_html(text),
                "disable_web_page_preview": "true",
            }
            if disable_notification:
                plain_fields["disable_notification"] = "true"
            result = self._post_multipart("sendMessage", plain_fields)
        return int(result.get("message_id") or 0)

    def send_sticker(self, *, file_id: str = "", sticker_bytes: bytes = b"",
                     filename: str = "separator.webp",
                     disable_notification: bool = True) -> tuple[int, str]:
        fields = {
            "chat_id": self.chat_id,
            "disable_notification": "true" if disable_notification else "false",
        }
        if file_id:
            fields["sticker"] = str(file_id)
            result = self._post_multipart("sendSticker", fields)
        elif sticker_bytes:
            result = _telegram_post_file(
                self.token, "sendSticker", fields=fields,
                file_field="sticker", file_bytes=bytes(sticker_bytes),
                filename=filename, content_type="image/webp",
                timeout_seconds=self.timeout_seconds, opener=self._opener,
            )
        else:
            raise ValueError("either file_id or sticker_bytes is required")
        message_id = int(result.get("message_id") or 0)
        sticker_obj = result.get("sticker") if isinstance(result.get("sticker"), dict) else {}
        returned_id = str(sticker_obj.get("file_id") or file_id or "")
        return message_id, returned_id

    def send_chart(self, png: bytes, caption: str, *,
                   reply_to_message_id: int = 0,
                   reply_markup: dict | None = None,
                   filename: str = "VIVA-chart.png") -> int:
        """Send the chart as a DOCUMENT (lossless PNG).

        Owner rule 2026-12-19 (chart quality): Telegram's sendPhoto converts
        PNGs to JPEG capped at 1280px — labels and candles visibly blur.
        sendDocument delivers the exact rendered pixels (2160x1224 at 144dpi).
        """
        fields = {"chat_id": self.chat_id, "caption": caption}
        if int(reply_to_message_id or 0) > 0:
            fields["reply_parameters"] = json.dumps({
                "message_id": int(reply_to_message_id),
                "allow_sending_without_reply": True,
            })
        if isinstance(reply_markup, dict) and reply_markup:
            fields["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
        result = self._post_multipart("sendDocument", fields, photo=png,
                                      photo_name=filename,
                                      file_field="document")
        message_id = int(result.get("message_id") or 0)
        if message_id <= 0:
            raise TelegramDeliveryError("Telegram sendDocument omitted message_id")
        return message_id

    def edit_reply_markup(self, message_id: int, reply_markup: dict) -> bool:
        if int(message_id or 0) <= 0 or not isinstance(reply_markup, dict):
            return False
        try:
            self._post_multipart("editMessageReplyMarkup", {
                "chat_id": self.chat_id,
                "message_id": str(int(message_id)),
                "reply_markup": json.dumps(reply_markup, ensure_ascii=False),
            })
            return True
        except TelegramDeliveryError as exc:
            if "message is not modified" in str(exc).lower():
                return True
            raise


def _telegram_post_file(
    token: str, method: str, *, fields: dict, file_field: str,
    file_bytes: bytes, filename: str, content_type: str,
    timeout_seconds: float = 20.0, opener=None,
) -> dict:
    """Upload a single multipart file field to the Telegram Bot API."""
    boundary = "----vivasmc" + hashlib.sha256(
        (method + filename + str(time.time())).encode()).hexdigest()[:16]
    parts = []
    for key, value in fields.items():
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"'
                      f'\r\n\r\n{value}\r\n').encode("utf-8"))
    parts.append(
        (f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
         f'filename="{filename}"\r\nContent-Type: {content_type}\r\n\r\n')
        .encode("utf-8") + bytes(file_bytes) + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}", data=body, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                 "User-Agent": "VIVA-Smart-Money-Radar/1"})
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(request, timeout=float(timeout_seconds)) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        retry_after = 0
        try:
            payload = json.loads(exc.read().decode("utf-8"))
            retry_after = int(((payload.get("parameters") or {}).get("retry_after") or 0))
            description = str(payload.get("description") or exc.reason)
        except Exception:
            description = str(exc.reason)
        raise TelegramDeliveryError(
            f"Telegram HTTP {exc.code}: {description}",
            retryable=(exc.code == 429 or exc.code >= 500),
            retry_after_seconds=retry_after) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise TelegramDeliveryError(f"Telegram transport failed: {exc}", retryable=True) from exc
    if not result.get("ok"):
        raise TelegramDeliveryError(str(result.get("description") or "rejected"),
                                    retryable=int(result.get("error_code") or 0) >= 500)
    payload = result.get("result")
    return dict(payload) if isinstance(payload, dict) else {}


class SimpleChannelPublisher:
    """Lightweight HTML/sticker Telegram publisher for auxiliary Smart Money channels.

    Used by Spot Hunter (``CHAT_ID_SPOT``), 2-hour cumulative activity reports
    (``CHAT_ID_TF_2H_4H``), and private Ourbit Innovation Zone
    (``CHAT_ID_TF_15M_1H``) without tying their title to ``VIVA-MON-SIGNALS``.
    """

    def __init__(self, token: str, chat_id: str, *, label: str = "channel",
                 timeout_seconds: float = 12.0, opener=None):
        if not str(token).strip() or not str(chat_id).strip():
            raise ValueError(f"{label} Telegram token and chat id are required")
        self.token = str(token).strip()
        self.chat_id = str(chat_id).strip()
        self.label = str(label)
        self.timeout_seconds = float(timeout_seconds)
        self._opener = opener or urllib.request.urlopen
        self.chat_username = ""

    def _call(self, method: str, payload: dict) -> dict:
        request = urllib.request.Request(
            f"https://api.telegram.org/bot{self.token}/{method}",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST", headers={"Content-Type": "application/json",
                                    "User-Agent": "VIVA-Smart-Money-Radar/1"})
        try:
            with self._opener(request, timeout=self.timeout_seconds) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            retry_after = 0
            try:
                body = json.loads(exc.read().decode("utf-8"))
                retry_after = int(((body.get("parameters") or {}).get("retry_after") or 0))
                description = str(body.get("description") or exc.reason)
            except Exception:
                description = str(exc.reason)
            raise TelegramDeliveryError(
                f"Telegram HTTP {exc.code}: {description}",
                retryable=(exc.code == 429 or exc.code >= 500),
                retry_after_seconds=retry_after) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise TelegramDeliveryError(f"Telegram transport failed: {exc}", retryable=True) from exc
        if not body.get("ok"):
            code = int(body.get("error_code") or 0)
            retry_after = int(((body.get("parameters") or {}).get("retry_after") or 0))
            raise TelegramDeliveryError(
                str(body.get("description") or "Telegram rejected message"),
                retryable=(code == 429 or code >= 500),
                retry_after_seconds=retry_after)
        result = body.get("result")
        return dict(result) if isinstance(result, dict) else {}

    def verify_can_post(self) -> dict:
        me = self._call("getMe", {})
        bot_id = int(me.get("id") or 0)
        chat = self._call("getChat", {"chat_id": self.chat_id})
        self.chat_username = str(chat.get("username") or "").strip().lstrip("@")
        chat_type = str(chat.get("type") or "")
        if chat_type == "channel" and bot_id > 0:
            member = self._call("getChatMember", {"chat_id": self.chat_id, "user_id": bot_id})
            status = str(member.get("status") or "")
            if status not in {"creator", "administrator"} or (
                    status == "administrator" and member.get("can_post_messages") is not True):
                raise TelegramDeliveryError(
                    f"bot lacks post permission in {self.label}", retryable=False)
        return chat

    def send(self, text: str, *, disable_notification: bool = False,
             reply_to_message_id: int = 0) -> int:
        payload = {
            "chat_id": self.chat_id,
            "text": sanitize_telegram_html(text),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if disable_notification:
            payload["disable_notification"] = True
        if int(reply_to_message_id or 0) > 0:
            payload["reply_parameters"] = {
                "message_id": int(reply_to_message_id),
                "allow_sending_without_reply": True,
            }
        try:
            result = self._call("sendMessage", payload)
        except TelegramDeliveryError as exc:
            if "can't parse entities" not in str(exc).lower():
                raise
            logger.warning("smart_money_%s_html_fallback error=%s", self.label, str(exc)[:160])
            fallback = dict(payload)
            fallback["text"] = strip_telegram_html(text)
            fallback.pop("parse_mode", None)
            result = self._call("sendMessage", fallback)
        message_id = int(result.get("message_id") or 0)
        if message_id <= 0:
            raise TelegramDeliveryError("Telegram response omitted message_id")
        return message_id

    def send_text(self, text: str, *, disable_notification: bool = False) -> int:
        return self.send(text, disable_notification=disable_notification)

    def delete_message(self, message_id: int) -> bool:
        """Delete a live message (owner 2026-12-22: replace the burst-label
        message with its confirmation card; same channel, no duplicate)."""
        mid = int(message_id or 0)
        if mid <= 0:
            return False
        try:
            self._call("deleteMessage", {"chat_id": self.chat_id,
                                         "message_id": mid})
            return True
        except Exception:
            return False

    def edit_text(self, message_id: int, text: str) -> bool:
        """Replace a sent message text (owner 2026-12-26: fired TP numbers on
        the main confirmation card link to win-rate channel receipts)."""
        mid = int(message_id or 0)
        if mid <= 0 or not str(text or "").strip():
            return False
        payload = {
            "chat_id": self.chat_id,
            "message_id": mid,
            "text": sanitize_telegram_html(text),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        try:
            self._call("editMessageText", payload)
            return True
        except TelegramDeliveryError as exc:
            if "message is not modified" in str(exc).lower():
                return True
            if "parse entities" in str(exc).lower():
                fallback = dict(payload)
                fallback["text"] = strip_telegram_html(text)
                fallback.pop("parse_mode", None)
                try:
                    self._call("editMessageText", fallback)
                    return True
                except Exception:
                    return False
            logger.warning("smart_money_%s_edit_text_failed mid=%s error=%s",
                           self.label, mid, str(exc)[:160])
            return False

    def send_photo(self, png: bytes, caption: str, *,
                   disable_notification: bool = False,
                   reply_to_message_id: int = 0) -> int:
        """Send a PNG chart with a short HTML caption (Telegram caps it at
        1024 chars) via multipart/form-data; the long card follows as a reply."""
        if not png:
            raise TelegramDeliveryError("empty photo payload", retryable=False)
        boundary = "----VivaSmartMoneyPhoto7MA4YWxk"
        body = bytearray()

        def _part(name: str, value: str) -> None:
            body.extend(f"--{boundary}\r\n".encode("utf-8"))
            body.extend(
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
            body.extend(value.encode("utf-8"))
            body.extend(b"\r\n")

        _part("chat_id", self.chat_id)
        _part("caption", sanitize_telegram_html(caption)[:1024])
        _part("parse_mode", "HTML")
        if disable_notification:
            _part("disable_notification", "true")
        if int(reply_to_message_id or 0) > 0:
            _part("reply_parameters", json.dumps({
                "message_id": int(reply_to_message_id),
                "allow_sending_without_reply": True,
            }))
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(
            b'Content-Disposition: form-data; name="photo"; filename="chart.png"\r\n')
        body.extend(b"Content-Type: image/png\r\n\r\n")
        body.extend(bytes(png))
        body.extend(b"\r\n")
        body.extend(f"--{boundary}--\r\n".encode("utf-8"))
        request = urllib.request.Request(
            f"https://api.telegram.org/bot{self.token}/sendPhoto",
            data=bytes(body), method="POST",
            headers={"Content-Type":
                     f"multipart/form-data; boundary={boundary}",
                     "User-Agent": "VIVA-Smart-Money-Radar/1"})
        try:
            with self._opener(request, timeout=self.timeout_seconds) as response:
                result_body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise TelegramDeliveryError(
                f"Telegram HTTP {exc.code}: photo upload failed",
                retryable=(exc.code == 429 or exc.code >= 500)) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise TelegramDeliveryError(
                f"Telegram transport failed: {exc}", retryable=True) from exc
        if not result_body.get("ok"):
            raise TelegramDeliveryError(
                str(result_body.get("description") or "Telegram rejected photo"),
                retryable=False)
        result = result_body.get("result")
        message_id = int(result.get("message_id") or 0) if isinstance(result, dict) else 0
        if message_id <= 0:
            raise TelegramDeliveryError("Telegram response omitted message_id")
        return message_id

    def send_chart(self, png: bytes, caption: str, *,
                   reply_to_message_id: int = 0,
                   disable_notification: bool = False,
                   filename: str = "VIVA-chart.png") -> int:
        """Send a chart as a lossless PNG DOCUMENT with reply support.

        Owner rule 2026-12-19: sendPhoto converts PNGs to 1280px JPEG (labels
        and candles blur). sendDocument delivers the exact rendered pixels.
        Charts thread under their alert card via ``reply_to_message_id``.
        """
        if not png:
            raise TelegramDeliveryError("empty chart payload", retryable=False)
        boundary = "----VivaSmartMoneyDoc7MA4YWxk"
        body = bytearray()

        def _part(name: str, value: str) -> None:
            body.extend(f"--{boundary}\r\n".encode("utf-8"))
            body.extend(
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
            body.extend(value.encode("utf-8"))
            body.extend(b"\r\n")

        _part("chat_id", self.chat_id)
        _part("caption", sanitize_telegram_html(caption)[:1024])
        _part("parse_mode", "HTML")
        if disable_notification:
            _part("disable_notification", "true")
        if int(reply_to_message_id or 0) > 0:
            _part("reply_parameters", json.dumps({
                "message_id": int(reply_to_message_id),
                "allow_sending_without_reply": True,
            }))
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(
            f'Content-Disposition: form-data; name="document"; filename="{filename}"\r\n'
            .encode("utf-8"))
        body.extend(b"Content-Type: image/png\r\n\r\n")
        body.extend(bytes(png))
        body.extend(b"\r\n")
        body.extend(f"--{boundary}--\r\n".encode("utf-8"))
        request = urllib.request.Request(
            f"https://api.telegram.org/bot{self.token}/sendDocument",
            data=bytes(body), method="POST",
            headers={"Content-Type":
                     f"multipart/form-data; boundary={boundary}",
                     "User-Agent": "VIVA-Smart-Money-Radar/1"})
        try:
            with self._opener(request, timeout=self.timeout_seconds) as response:
                result_body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise TelegramDeliveryError(
                f"Telegram HTTP {exc.code}: chart upload failed",
                retryable=(exc.code == 429 or exc.code >= 500)) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise TelegramDeliveryError(
                f"Telegram transport failed: {exc}", retryable=True) from exc
        if not result_body.get("ok"):
            raise TelegramDeliveryError(
                str(result_body.get("description") or "Telegram rejected chart"),
                retryable=False)
        result = result_body.get("result")
        message_id = int(result.get("message_id") or 0) if isinstance(result, dict) else 0
        if message_id <= 0:
            raise TelegramDeliveryError("Telegram response omitted message_id")
        return message_id

    def send_sticker(self, *, file_id: str = "", sticker_bytes: bytes = b"",
                     filename: str = "separator.webp",
                     disable_notification: bool = True) -> tuple[int, str]:
        if file_id:
            result = self._call("sendSticker", {
                "chat_id": self.chat_id,
                "sticker": str(file_id),
                "disable_notification": bool(disable_notification),
            })
        elif sticker_bytes:
            result = _telegram_post_file(
                self.token, "sendSticker",
                fields={
                    "chat_id": self.chat_id,
                    "disable_notification": "true" if disable_notification else "false",
                },
                file_field="sticker", file_bytes=bytes(sticker_bytes),
                filename=filename, content_type="image/webp",
                timeout_seconds=self.timeout_seconds, opener=self._opener,
            )
        else:
            raise ValueError("either file_id or sticker_bytes is required")
        message_id = int(result.get("message_id") or 0)
        sticker_obj = result.get("sticker") if isinstance(result.get("sticker"), dict) else {}
        return message_id, str(sticker_obj.get("file_id") or file_id or "")


def _default_kv_get(key: str) -> str:
    try:
        from database.bot_kv import get_json
        val = get_json(key, None)
        return str(val) if val else ""
    except Exception:
        return ""


def _default_kv_set(key: str, value: str) -> None:
    try:
        from database.bot_kv import set_json
        set_json(key, str(value))
    except Exception:
        pass


class ChannelSeparatorHelper:
    """Send a silent gold-line ``.webp`` sticker between consecutive channel posts.

    Guarantees:
    - Never blocks or fails delivery of the actual signal/update.
    - Never emits two separators back-to-back or a dangling trailing separator.
    - Groups multi-page posts sharing the same ``group_key``.
    - Caches the uploaded Telegram ``file_id`` in RAM + optional KV store.
    - Falls back to a short silent text line if ``sendSticker`` fails or the
      sticker asset is unavailable.
    """

    def __init__(self, *, sticker_path: Path | str = DEFAULT_SEPARATOR_STICKER_PATH,
                 fallback_text: str = DEFAULT_SEPARATOR_TEXT,
                 kv_get: Callable[[str], str] | None = None,
                 kv_set: Callable[[str, str], None] | None = None,
                 persist: bool = True):
        self.sticker_path = Path(sticker_path)
        self.fallback_text = str(fallback_text or DEFAULT_SEPARATOR_TEXT)
        self._kv_get = kv_get if kv_get is not None else (_default_kv_get if persist else None)
        self._kv_set = kv_set if kv_set is not None else (_default_kv_set if persist else None)
        self._lock = threading.Lock()
        self._last_group_by_chat: dict[str, str] = {}
        self._file_id_by_bot: dict[str, str] = {}
        self._sticker_bytes: bytes | None = None

    def _bot_key(self, publisher) -> str:
        tok = str(getattr(publisher, "token", "") or "")
        return hashlib.sha256(tok.encode("utf-8")).hexdigest()[:12] if tok else "default"

    def _load_bytes(self) -> bytes:
        if self._sticker_bytes is None:
            try:
                self._sticker_bytes = self.sticker_path.read_bytes()
            except Exception:
                self._sticker_bytes = b""
        return self._sticker_bytes

    def _get_file_id(self, bot_key: str) -> str:
        cached = self._file_id_by_bot.get(bot_key)
        if cached:
            return cached
        if self._kv_get is not None:
            try:
                stored = str(self._kv_get(f"sm_sep_file_id_v1:{bot_key}") or "").strip()
                if stored:
                    self._file_id_by_bot[bot_key] = stored
                    return stored
            except Exception:
                pass
        return ""

    def _save_file_id(self, bot_key: str, file_id: str) -> None:
        self._file_id_by_bot[bot_key] = str(file_id or "")
        if self._kv_set is not None:
            try:
                self._kv_set(f"sm_sep_file_id_v1:{bot_key}", str(file_id or ""))
            except Exception:
                pass

    def _last_group(self, chat_id: str) -> str:
        if chat_id in self._last_group_by_chat:
            return self._last_group_by_chat[chat_id]
        if self._kv_get is not None:
            try:
                stored = str(self._kv_get(f"sm_sep_last_v1:{chat_id}") or "").strip()
                self._last_group_by_chat[chat_id] = stored
                return stored
            except Exception:
                pass
        return ""

    def mark_posted(self, chat_id: str, group_key: str = "") -> None:
        cid = str(chat_id or "").strip()
        if not cid:
            return
        token = str(group_key or "1")
        with self._lock:
            self._last_group_by_chat[cid] = token
            if self._kv_set is not None:
                try:
                    self._kv_set(f"sm_sep_last_v1:{cid}", token)
                except Exception:
                    pass

    def maybe_send_before(self, publisher, *, chat_id: str = "",
                          group_key: str = "") -> bool:
        """Send a silent separator before the next post if a prior post exists."""
        if publisher is None:
            return False
        cid = str(chat_id or getattr(publisher, "chat_id", "") or "").strip()
        if not cid:
            return False
        token = str(group_key or "")
        with self._lock:
            prev = self._last_group(cid)
            if not prev:
                return False
            if token and prev == token:
                return False
            bot_key = self._bot_key(publisher)
            sent = False
            sticker_fn = getattr(publisher, "send_sticker", None)
            if callable(sticker_fn):
                fid = self._get_file_id(bot_key)
                if fid:
                    try:
                        sticker_fn(file_id=fid, disable_notification=True)
                        sent = True
                    except Exception:
                        self._save_file_id(bot_key, "")
                if not sent:
                    raw = self._load_bytes()
                    if raw:
                        try:
                            _, new_fid = sticker_fn(
                                sticker_bytes=raw,
                                filename=self.sticker_path.name,
                                disable_notification=True,
                            )
                            if new_fid:
                                self._save_file_id(bot_key, new_fid)
                            sent = True
                        except Exception as exc:
                            logger.warning(
                                "smart_money_separator_sticker_failed chat=%s error=%s",
                                cid, str(exc)[:160])
            if not sent:
                try:
                    send_fn = getattr(publisher, "send", None) or getattr(publisher, "send_text", None)
                    if callable(send_fn):
                        send_fn(self.fallback_text, disable_notification=True)
                        sent = True
                except Exception as exc:
                    logger.warning(
                        "smart_money_separator_text_failed chat=%s error=%s",
                        cid, str(exc)[:160])
            if sent:
                # Last message in the channel is now a separator; suppress any
                # duplicate separator on retry until mark_posted() succeeds.
                self._last_group_by_chat[cid] = ""
                if self._kv_set is not None:
                    try:
                        self._kv_set(f"sm_sep_last_v1:{cid}", "")
                    except Exception:
                        pass
            return sent
