"""Eco mode control plane — 70-80% Railway cost saver.

When enabled, all 3m/5m/15m scanning for spot+futures switches to 1h cadence.
Ourbit Innovation Zone (sm_ourbit_innovation) stays ALWAYS ON — separate engine.

Stored in bot_kv ``scanner_eco_mode`` ::
    {"enabled": bool, "updated_at": iso, "updated_by": int, "interval_minutes": 60}

Telegram controls the flag; the scanner reads it every cycle (no deploy needed).
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

_KV_ECO_KEY = "scanner_eco_mode"
_DEFAULT_ECO_MINUTES = 60

def is_eco_enabled(kv_get=None) -> bool:
    if kv_get is None:
        try:
            from database.bot_kv import get_json
            kv_get = get_json
        except Exception:
            return False
    try:
        data = kv_get(_KV_ECO_KEY, {}) or {}
        return bool(data.get("enabled"))
    except Exception:
        return False

def get_eco_interval_minutes(kv_get=None) -> int:
    if is_eco_enabled(kv_get):
        try:
            data = (kv_get or __import__("database.bot_kv", fromlist=["get_json"]).get_json)(_KV_ECO_KEY, {}) or {}
            v = int(data.get("interval_minutes") or _DEFAULT_ECO_MINUTES)
            return max(15, min(240, v))
        except Exception:
            return _DEFAULT_ECO_MINUTES
    return 0

def set_eco_mode(enabled: bool, kv_set=None, updated_by: int | None = None) -> bool:
    if kv_set is None:
        try:
            from database.bot_kv import set_json
            kv_set = set_json
        except Exception:
            return False
    payload = {
        "enabled": bool(enabled),
        "interval_minutes": _DEFAULT_ECO_MINUTES if enabled else 0,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "updated_by": int(updated_by or 0),
    }
    try:
        return bool(kv_set(_KV_ECO_KEY, payload))
    except Exception:
        return False

def eco_status_text(kv_get=None) -> str:
    enabled = is_eco_enabled(kv_get)
    if not enabled:
        return "🟢 <b>حالت عادی</b> — اسکن ۳دقیقه فعال (پرخطر • مصرف کامل Railway)"
    mins = get_eco_interval_minutes(kv_get)
    return f"🌙 <b>حالت Eco</b> — اسکن ۳دقیقه خاموش → هر {mins} دقیقه (صرفه‌جویی ~۸۰٪) — <i>Ourbit Exclusive همیشه روشن</i>"

def effective_monitor_minutes(default: int, kv_get=None) -> int:
    if is_eco_enabled(kv_get):
        return get_eco_interval_minutes(kv_get)
    return int(default)

def effective_full_scan_minutes(default: int, kv_get=None) -> int:
    if is_eco_enabled(kv_get):
        return max(int(default), get_eco_interval_minutes(kv_get))
    return int(default)

def effective_candidate_monitor_seconds(default: int, kv_get=None) -> int:
    if is_eco_enabled(kv_get):
        # 10s → 60s in eco (still checks but far fewer DB/Telegram cycles)
        return max(int(default), 60)
    return int(default)

def effective_realtime_seconds(default: int, kv_get=None) -> int:
    if is_eco_enabled(kv_get):
        return max(int(default), 60)
    return int(default)
