"""Durable terminal guard for one public Spot journey.

A Spot warning is geometric, while the public journey is owned by
``(symbol, trigger timeframe, public code)``.  Confirmation closes that public
journey.  The close is stored as an immutable, atomic KV row and warning paths
perform a fresh read immediately before Telegram is contacted.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional


def _symbol(value: str) -> str:
    return str(value or "").strip().upper()


def _tf(value: str) -> str:
    return str(value or "").strip().upper()


def _code(value: str) -> str:
    return str(value or "").strip().upper()


def terminal_key(symbol: str, tf: str, code: str) -> str:
    """Exact immutable marker key for one public Spot chain."""
    return f"spot_terminal|{_symbol(symbol)}|{_tf(tf)}|{_code(code)}"


def mark_terminal(symbol: str, tf: str, code: str, *, message_id: int = 0,
                  confirmed_at: str = "") -> bool:
    """Atomically close a public journey after its confirmation was published."""
    sym, frame, public_code = _symbol(symbol), _tf(tf), _code(code)
    if not sym or not frame or not public_code:
        return False
    try:
        from database.bot_kv import put_json_if_absent

        return bool(put_json_if_absent(
            terminal_key(sym, frame, public_code),
            {
                "terminal": "CONFIRMED",
                "symbol": sym,
                "tf": frame,
                "code": public_code,
                "message_id": int(message_id or 0),
                "confirmed_at": str(confirmed_at or datetime.now(timezone.utc).isoformat(
                    timespec="seconds")),
            },
        ))
    except Exception as exc:
        print(f"spot terminal mark degraded {sym}|{frame}|{public_code}: {exc}")
        return False


def is_terminal(symbol: str, tf: str, code: str) -> bool:
    """Fresh cross-worker check of one exact chain marker.

    A fresh storage read is authoritative.  If that read degrades, a cached
    marker may still suppress a duplicate; absence in both stores fails open so
    a database outage does not permanently mute a never-confirmed journey.
    """
    sym, frame, public_code = _symbol(symbol), _tf(tf), _code(code)
    if not sym or not frame or not public_code:
        return False
    key = terminal_key(sym, frame, public_code)
    try:
        from database.bot_kv import get_json, get_json_fresh

        fresh = get_json_fresh(key, None)
        if isinstance(fresh, dict):
            return str(fresh.get("terminal") or "").upper() == "CONFIRMED"
        cached = get_json(key, None)
        return bool(isinstance(cached, dict)
                    and str(cached.get("terminal") or "").upper() == "CONFIRMED")
    except Exception:
        return False


def current_chain_code(symbol: str, tf: str, lane: str = "LIVE",
                       geometry_id: str = "") -> str:
    """Resolve the exact geometry code, with a narrow legacy compatibility read."""
    sym, frame = _symbol(symbol), _tf(tf)
    if not sym or not frame:
        return ""
    suffix = "|MACRO" if str(lane or "").upper() == "MACRO" else ""
    base = f"spot_chain|{sym}|{frame}{suffix}"
    geometry = str(geometry_id or "").strip().lower()
    try:
        from database.bot_kv import get_json, get_json_fresh

        def _read(key: str) -> dict:
            state = get_json_fresh(key, None)
            if not isinstance(state, dict):
                state = get_json(key, {}) or {}
            return dict(state or {})

        if geometry:
            exact = _read(f"{base}|G|{geometry}")
            code = _code(exact.get("code") or "")
            if code:
                return code
            # During a rolling deploy, an old base row is admissible only when
            # it proves ownership of this same fingerprint.  An unqualified or
            # sibling legacy row may never close a new geometry.
            legacy = _read(base)
            if str(legacy.get("geometry_id") or "").strip().lower() == geometry:
                return _code(legacy.get("code") or "")
            return ""

        index_key = f"spot_chain_index|{sym}|{frame}{suffix}"
        index = _read(index_key)
        indexed_key = str(index.get("key") or "")
        if indexed_key:
            code = _code(_read(indexed_key).get("code") or "")
            if code:
                return code
        return _code(_read(base).get("code") or "")
    except Exception:
        return ""


def current_chain_is_terminal(symbol: str, tf: str,
                              code: Optional[str] = None,
                              lane: str = "LIVE",
                              geometry_id: str = "") -> bool:
    """True only when this exact/latest public code is terminal."""
    public_code = _code(code or current_chain_code(
        symbol, tf, lane, geometry_id))
    return bool(public_code and is_terminal(symbol, tf, public_code))
