"""Fail-safe runtime and CI-facing guardrails for Railway market-data cost.

The scanner deliberately has one owner for full candidate-book expansion:
``viva-candidate-monitor``.  A future scheduler refactor must not silently add a
second owner again.  The owner check blocks such a production call at runtime,
while the AST regression test fails CI before deployment.

The module also turns cumulative kline counters into a normalized fifteen-minute
sample.  A breach is observable in logs, durable KV state and ``/health``; it
never kills the scanner or suppresses a legitimate alert path.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
import threading
import time
from typing import Any, Dict, Optional

_LOCK = threading.RLock()
_BASE_AT: Optional[float] = None
_BASE_CALLS: Optional[int] = None
_LAST_ALERT_AT = 0.0
_STATE: Dict[str, Any] = {
    "status": "warming",
    "sample_complete": False,
    "threshold_kline_calls_15m": 1281,
    "normalized_kline_calls_15m": None,
    "observed_kline_delta": None,
    "observed_seconds": None,
    "sampled_at": None,
    "owner_violations": 0,
    "last_owner_thread": "",
}


def _int_env(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(str(os.getenv(name, default) or default).strip())
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))


def _threshold() -> int:
    # This is the post-containment acceptance gate from the measured baseline:
    # 3,203 calls/15m -> at most 1,281 (>=60% reduction).
    return _int_env("RUNTIME_COST_GUARD_KLINE_15M_MAX", 1281, 1, 1_000_000)


def _window_seconds() -> int:
    return _int_env("RUNTIME_COST_GUARD_WINDOW_SECONDS", 900, 300, 3600)


def _alert_cooldown_seconds() -> int:
    return _int_env("RUNTIME_COST_GUARD_ALERT_COOLDOWN_SECONDS", 3600, 300, 86400)


def _utc_stamp(value: Optional[datetime] = None) -> str:
    now = value or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc).isoformat(timespec="seconds")


def _claim_alert_locked(now_mono: float) -> bool:
    global _LAST_ALERT_AT
    if _LAST_ALERT_AT <= 0 or now_mono - _LAST_ALERT_AT >= _alert_cooldown_seconds():
        _LAST_ALERT_AT = now_mono
        return True
    return False


def candidate_book_owner_allowed(*, thread_name: Optional[str] = None,
                                 test_mode: Optional[bool] = None) -> bool:
    """Whether this caller may expand the complete candidate book.

    Pytest calls the helper directly for deterministic unit proofs. Production
    gets no MainThread escape hatch: only the explicitly named worker owns it.
    """
    if test_mode is None:
        test_mode = bool(os.getenv("PYTEST_CURRENT_TEST"))
    if test_mode:
        return True
    expected = str(os.getenv(
        "CANDIDATE_MONITOR_OWNER_THREAD", "viva-candidate-monitor"
    ) or "viva-candidate-monitor").strip()
    actual = str(thread_name or threading.current_thread().name or "")
    return actual == expected


def register_candidate_owner_violation(*, thread_name: Optional[str] = None,
                                       now_mono: Optional[float] = None,
                                       now_utc: Optional[datetime] = None) -> dict:
    """Record and rate-limit an attempted second full-book owner."""
    now_m = float(time.monotonic() if now_mono is None else now_mono)
    actual = str(thread_name or threading.current_thread().name or "unknown")
    with _LOCK:
        previous = str(_STATE.get("status") or "warming")
        _STATE.update({
            "status": "breach",
            "sample_complete": bool(_STATE.get("sample_complete")),
            "threshold_kline_calls_15m": _threshold(),
            "owner_violations": int(_STATE.get("owner_violations") or 0) + 1,
            "last_owner_thread": actual,
            "sampled_at": _utc_stamp(now_utc),
        })
        out = dict(_STATE)
        out["reason"] = "SECOND_CANDIDATE_BOOK_OWNER_BLOCKED"
        out["state_changed"] = previous != "breach"
        out["alert_due"] = _claim_alert_locked(now_m)
        return out


def observe_kline_calls(total_calls: int, *, now_mono: Optional[float] = None,
                        now_utc: Optional[datetime] = None) -> dict:
    """Observe one cumulative counter and return a bounded 15-minute verdict."""
    global _BASE_AT, _BASE_CALLS
    now_m = float(time.monotonic() if now_mono is None else now_mono)
    calls = max(0, int(total_calls or 0))
    limit = _threshold()
    window = _window_seconds()
    with _LOCK:
        if _BASE_AT is None or _BASE_CALLS is None or calls < _BASE_CALLS:
            # First sample or process/counter restart.
            _BASE_AT, _BASE_CALLS = now_m, calls
            _STATE.update({
                "status": "warming",
                "sample_complete": False,
                "threshold_kline_calls_15m": limit,
                "normalized_kline_calls_15m": None,
                "observed_kline_delta": None,
                "observed_seconds": None,
                "sampled_at": _utc_stamp(now_utc),
            })
            out = dict(_STATE)
            out.update({"alert_due": False, "state_changed": False})
            return out

        elapsed = max(0.0, now_m - _BASE_AT)
        if elapsed < window:
            out = dict(_STATE)
            out.update({"alert_due": False, "state_changed": False})
            return out

        delta = max(0, calls - _BASE_CALLS)
        normalized = float(delta) * 900.0 / max(1.0, elapsed)
        previous = str(_STATE.get("status") or "warming")
        status = "breach" if normalized > limit else "ok"
        _STATE.update({
            "status": status,
            "sample_complete": True,
            "threshold_kline_calls_15m": limit,
            "normalized_kline_calls_15m": round(normalized, 2),
            "observed_kline_delta": int(delta),
            "observed_seconds": round(elapsed, 1),
            "sampled_at": _utc_stamp(now_utc),
        })
        _BASE_AT, _BASE_CALLS = now_m, calls
        out = dict(_STATE)
        out["reason"] = ("KLINE_RATE_ABOVE_GUARD" if status == "breach"
                         else "KLINE_RATE_WITHIN_GUARD")
        out["state_changed"] = previous != status
        out["alert_due"] = bool(
            status == "breach" and _claim_alert_locked(now_m))
        return out


def snapshot() -> dict:
    """Constant-time, non-secret state for the health endpoint."""
    with _LOCK:
        return dict(_STATE)


def _reset_for_tests() -> None:
    global _BASE_AT, _BASE_CALLS, _LAST_ALERT_AT
    with _LOCK:
        _BASE_AT = None
        _BASE_CALLS = None
        _LAST_ALERT_AT = 0.0
        _STATE.clear()
        _STATE.update({
            "status": "warming",
            "sample_complete": False,
            "threshold_kline_calls_15m": 1281,
            "normalized_kline_calls_15m": None,
            "observed_kline_delta": None,
            "observed_seconds": None,
            "sampled_at": None,
            "owner_violations": 0,
            "last_owner_thread": "",
        })
