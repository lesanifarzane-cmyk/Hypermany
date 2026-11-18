#!/usr/bin/env python3
"""Fail-closed Railway signup/provisioning readiness watcher.

``platformStatus.isStable`` only describes the core Railway platform.  During
October 2026 Railway kept that flag true while an active status-page notice
said that new signups remained paused.  A migration to a new account must
therefore satisfy both independent oracles:

* the public GraphQL platform status is stable and has no maintenance; and
* active status-page notices contain no signup/project-provisioning blocker.

The GitHub Actions watcher uses this module, so it remains alive outside
Railway.  No Railway token is needed and secret values are never printed.
"""
from __future__ import annotations

import argparse
import html
from html.parser import HTMLParser
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Mapping

API = "https://backboard.railway.com/graphql/v2"
STATUS_PAGE = "https://status.railway.com/"
QUERY = """
query VivaRailwayStatus {
  platformStatus {
    isStable
    incident { id message status createdAt url }
    maintenance { id }
  }
}
"""

# These expressions are intentionally narrow: they require both a
# signup/provisioning subject and an active blocking word in the same short
# sentence.  Thus text such as "signups have reopened" does not block.
_SIGNUP_BLOCKERS = (
    re.compile(
        r"\b(?:new\s+)?sign[ -]?ups?\b[^.!?]{0,180}"
        r"\b(?:paused|suspended|disabled|closed|unavailable|restricted|blocked)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:registration|project\s+creation|new\s+projects?|provisioning)\b"
        r"[^.!?]{0,180}\b(?:paused|suspended|disabled|closed|unavailable|restricted|blocked)\b",
        re.IGNORECASE,
    ),
)


def _request_json(url: str, payload: Mapping[str, Any], timeout: int = 30) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(dict(payload)).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "zaramonad1-railway-readiness/2.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _request_text(url: str, timeout: int = 30) -> str:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "zaramonad1-railway-readiness/2.0"},
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace")


def fetch_status(timeout: int = 30) -> dict:
    body = _request_json(API, {"query": QUERY}, timeout=timeout)
    errors = body.get("errors") or []
    if errors:
        message = str((errors[0] or {}).get("message") or errors[0])[:240]
        raise RuntimeError(f"Railway GraphQL error: {message}")
    status = ((body.get("data") or {}).get("platformStatus") or {})
    if "isStable" not in status:
        raise RuntimeError("Railway response did not contain platformStatus.isStable")
    return status


class _VisibleTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _visible_text(fragment: str) -> str:
    parser = _VisibleTextParser()
    parser.feed(fragment)
    return re.sub(r"\s+", " ", " ".join(parser.parts)).strip()


def active_incident_text(page_html: str) -> str:
    """Return the rendered *latest update* of every active incident.

    The homepage embeds both historical incidents and every older update of an
    active incident.  Searching either full collection causes two opposite
    bugs: a resolved incident can block forever, and an old "signups paused"
    update can block even after a newer update says they reopened.  The visible
    active cards mark only each current update with ``LATEST``; those are the
    texts we inspect.  The serialized boundaries remain a format/emptiness
    oracle so an unexpected frontend change fails closed.
    """
    start_marker = "activeIncidents:"
    end_marker = ",recentIncidents:"
    start = page_html.find(start_marker)
    if start < 0:
        raise RuntimeError("status page did not expose activeIncidents")
    end = page_html.find(end_marker, start)
    if end < 0:
        raise RuntimeError("status page did not expose recentIncidents boundary")
    payload = page_html[start + len(start_marker):end].strip()
    if re.match(r"^\$R\[\d+\]=\[\]$", payload):
        return ""

    rendered = page_html[:start]
    latest = re.findall(
        r">\s*LATEST\s*</span>.*?<p\b[^>]*>(.*?)</p>", rendered,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not latest:
        raise RuntimeError("active incidents exist but no rendered LATEST update was found")
    return " ".join(_visible_text(fragment) for fragment in latest)


def fetch_active_incident_text(timeout: int = 30) -> str:
    return active_incident_text(_request_text(STATUS_PAGE, timeout=timeout))


def signup_block_reason(active_text: str) -> str:
    normalized = re.sub(r"\s+", " ", str(active_text or "")).strip()
    for pattern in _SIGNUP_BLOCKERS:
        match = pattern.search(normalized)
        if match:
            return match.group(0)[:240]
    return ""


def status_fields(status: Mapping[str, Any], active_text: str = "") -> dict[str, str]:
    incident = status.get("incident") or {}
    maintenance = status.get("maintenance") or {}
    stable = bool(status.get("isStable"))
    blocker = signup_block_reason(active_text)
    # Core stability alone is insufficient.  An active signup/provisioning
    # notice is an explicit veto even when API/build/deploy components are up.
    ready = stable and not maintenance and not blocker
    return {
        "ready": "true" if ready else "false",
        "stable": "true" if stable else "false",
        "signup_blocked": "true" if blocker else "false",
        "signup_block_reason": blocker,
        "incident_id": str(incident.get("id") or ""),
        "incident_status": str(incident.get("status") or ""),
        "incident_message": str(incident.get("message") or ""),
        "incident_url": str(incident.get("url") or ""),
        "maintenance_id": str(maintenance.get("id") or ""),
    }


def write_github_output(path: str, fields: Mapping[str, str]) -> None:
    """Write simple single-line values to GITHUB_OUTPUT safely."""
    target = Path(path)
    with target.open("a", encoding="utf-8") as stream:
        for key, value in fields.items():
            clean = str(value).replace("\r", " ").replace("\n", " ")
            stream.write(f"{key}={clean}\n")


def telegram_text(fields: Mapping[str, str]) -> str:
    incident = fields.get("incident_id") or "—"
    prior = fields.get("incident_status") or "—"
    url = fields.get("incident_url") or STATUS_PAGE
    return (
        "✅ <b>محدودیت ساخت پروژهٔ Railway برداشته شد</b>\n\n"
        "وضعیت هستهٔ پلتفرم: <b>STABLE</b>\n"
        "اعلان فعالِ توقف ثبت‌نام/Provisioning: <b>ندارد</b>\n"
        f"رخداد GraphQL: <code>{html.escape(incident)}</code> ({html.escape(prior)})\n"
        f"<a href=\"{html.escape(url, quote=True)}\">صفحهٔ رسمی وضعیت</a>\n\n"
        "ورک‌فلو مهاجرت امن Zaramonad1 از شاخهٔ release فراخوانی شد.\n"
        "واچر ۱۰ دقیقه‌ای پس از این پیام خاموش می‌شود."
    )


def send_telegram(token: str, chat_id: str, text: str, timeout: int = 30) -> dict:
    token = str(token or "").strip()
    chat_id = str(chat_id or "").strip()
    if not token:
        raise RuntimeError("RAILWAY_STATUS_TELEGRAM_TOKEN is empty")
    if not chat_id:
        raise RuntimeError("RAILWAY_STATUS_CHAT_ID is empty")
    # The token is only placed in the HTTPS request target; it is never logged.
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    request = urllib.request.Request(
        url,
        data=urllib.parse.urlencode({
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # Telegram's error body cannot contain the request URL/token; keep only
        # its short description and never stringify the original request.
        try:
            body = json.loads(exc.read().decode("utf-8"))
            detail = str(body.get("description") or "HTTP error")[:180]
        except Exception:
            detail = f"HTTP {exc.code}"
        raise RuntimeError(f"Telegram send failed: {detail}") from None
    if not body.get("ok"):
        raise RuntimeError(
            "Telegram send failed: " + str(body.get("description") or "unknown")[:180]
        )
    return body


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--github-output", default=os.getenv("GITHUB_OUTPUT", ""))
    parser.add_argument(
        "--notify-ready",
        action="store_true",
        help="send one Telegram message only after both readiness oracles clear",
    )
    parser.add_argument("--timeout", type=int, default=30)
    args = parser.parse_args(argv)

    try:
        timeout = max(5, args.timeout)
        status = fetch_status(timeout=timeout)
        active_text = fetch_active_incident_text(timeout=timeout)
        fields = status_fields(status, active_text)
        if args.github_output:
            write_github_output(args.github_output, fields)
        incident = fields["incident_id"] or "none"
        state = fields["incident_status"] or "none"
        print(
            f"Railway stable={fields['stable']} ready={fields['ready']} "
            f"signup_blocked={fields['signup_blocked']} "
            f"incident={incident} status={state}"
        )
        if args.notify_ready and fields["ready"] == "true":
            send_telegram(
                os.getenv("RAILWAY_STATUS_TELEGRAM_TOKEN", ""),
                os.getenv("RAILWAY_STATUS_CHAT_ID", ""),
                telegram_text(fields),
                timeout=timeout,
            )
            print("Telegram restore notification sent.")
        return 0
    except Exception as exc:
        # Fail closed.  No URL-bearing urllib exception is printed, protecting
        # bot tokens and preventing an unknown oracle format from alerting.
        print(f"watch error: {type(exc).__name__}: {str(exc)[:300]}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
