"""Fail-safe runtime and CI-facing guardrails for Railway market-data cost.

The scanner deliberately has one owner for full candidate-book expansion:
``viva-candidate-monitor``. A future scheduler refactor must not silently add a
second owner. The owner check blocks such a production call at runtime, while
an AST regression test fails CI before deployment.

Cumulative market counters and the private QUALITY_HOLD population are sampled
as normalized fifteen-minute rates. Breaches are observable in logs, durable KV
state and ``/health``. The guard never kills the scanner or suppresses a valid
alert/confirmation path.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import os
import threading
import time
from typing import Any, Dict, Optional

_LOCK = threading.RLock()
_BASE_AT: Optional[float] = None
_BASE_COUNTERS: Dict[str, int] = {}
_BASE_QUALITY_HOLD: Optional[int] = None
_LAST_ALERT_AT = 0.0
_SAMPLE_INDEX = 0

# Low-overhead exclusive-time profiler. Nested spans subtract their children,
# so detector/network/render/DB shares can be added without double-counting the
# enclosing scheduler loop. ``thread_time`` attributes CPU to the calling
# worker; wall-minus-CPU is reported as wait/non-CPU time, not guessed as work.
_COST_LOCK = threading.RLock()
_COST_LOCAL = threading.local()
_COST_TOTALS: Dict[tuple, Dict[str, float]] = {}
_COST_CATEGORIES = (
    "scheduler", "network_fetch", "detector", "renderer",
    "retry", "db_kv", "background_loop",
)
_PROCESS_STARTED_MONO = time.monotonic()
_BASE_PROCESS_CPU: Optional[float] = None
_BASE_COST_TOTALS: Dict[tuple, Dict[str, float]] = {}


def _thread_cpu() -> float:
    try:
        return float(time.thread_time())
    except Exception:
        return float(time.process_time())


def _cost_bucket(category: str, lane: str = "", operation: str = "") -> tuple:
    return (str(category or "other").strip().lower(),
            str(lane or "").strip().lower(),
            str(operation or "").strip().lower())


def _record_cost(category: str, lane: str, operation: str, *,
                 calls: float = 0.0, wall: float = 0.0,
                 cpu: float = 0.0, wait: float = 0.0,
                 errors: float = 0.0, retries: float = 0.0,
                 units: float = 0.0) -> None:
    key = _cost_bucket(category, lane, operation)
    with _COST_LOCK:
        row = _COST_TOTALS.setdefault(key, {
            "calls": 0.0, "wall_seconds": 0.0, "cpu_seconds": 0.0,
            "wait_seconds": 0.0, "errors": 0.0, "retries": 0.0,
            "units": 0.0,
        })
        row["calls"] += max(0.0, float(calls or 0.0))
        row["wall_seconds"] += max(0.0, float(wall or 0.0))
        row["cpu_seconds"] += max(0.0, float(cpu or 0.0))
        row["wait_seconds"] += max(0.0, float(wait or 0.0))
        row["errors"] += max(0.0, float(errors or 0.0))
        row["retries"] += max(0.0, float(retries or 0.0))
        row["units"] += max(0.0, float(units or 0.0))


@contextmanager
def cost_span(category: str, *, lane: str = "", operation: str = ""):
    """Measure one exclusive wall/CPU/wait span without changing behavior."""
    frame = {
        "wall": time.monotonic(), "cpu": _thread_cpu(),
        "child_wall": 0.0, "child_cpu": 0.0,
    }
    stack = getattr(_COST_LOCAL, "stack", None)
    if stack is None:
        stack = []
        _COST_LOCAL.stack = stack
    stack.append(frame)
    failed = False
    try:
        yield
    except BaseException:
        failed = True
        raise
    finally:
        total_wall = max(0.0, time.monotonic() - float(frame["wall"]))
        total_cpu = max(0.0, _thread_cpu() - float(frame["cpu"]))
        exclusive_wall = max(0.0, total_wall - float(frame["child_wall"]))
        exclusive_cpu = max(0.0, total_cpu - float(frame["child_cpu"]))
        if stack and stack[-1] is frame:
            stack.pop()
        elif frame in stack:
            stack.remove(frame)
        if stack:
            stack[-1]["child_wall"] += total_wall
            stack[-1]["child_cpu"] += total_cpu
        _record_cost(
            category, lane, operation, calls=1.0,
            wall=exclusive_wall, cpu=exclusive_cpu,
            wait=max(0.0, exclusive_wall - exclusive_cpu),
            errors=1.0 if failed else 0.0,
        )


def record_cost_event(category: str, *, lane: str = "", operation: str = "",
                      count: int = 1, wall_seconds: float = 0.0,
                      cpu_seconds: float = 0.0,
                      wait_seconds: float = 0.0, errors: int = 0,
                      retries: int = 0, units: float = 0.0) -> None:
    """Add a counter/sample when a context span would be impractical."""
    _record_cost(
        category, lane, operation, calls=max(0, int(count or 0)),
        wall=wall_seconds, cpu=cpu_seconds,
        wait=wait_seconds, errors=max(0, int(errors or 0)),
        retries=max(0, int(retries or 0)), units=units,
    )


def _cost_totals_copy() -> Dict[tuple, Dict[str, float]]:
    with _COST_LOCK:
        return {key: dict(value) for key, value in _COST_TOTALS.items()}


def _aggregate_cost(rows: Dict[tuple, Dict[str, float]], *,
                    by_lane: bool = False) -> Dict[str, Dict[str, float]]:
    out: Dict[str, Dict[str, float]] = {}
    for (category, lane, _operation), values in rows.items():
        name = f"{category}:{lane or 'default'}" if by_lane else category
        bucket = out.setdefault(name, {
            "calls": 0.0, "wall_seconds": 0.0, "cpu_seconds": 0.0,
            "wait_seconds": 0.0, "errors": 0.0, "retries": 0.0,
            "units": 0.0,
        })
        for field in bucket:
            bucket[field] += float(values.get(field) or 0.0)
    for category in (() if by_lane else _COST_CATEGORIES):
        out.setdefault(category, {
            "calls": 0.0, "wall_seconds": 0.0, "cpu_seconds": 0.0,
            "wait_seconds": 0.0, "errors": 0.0, "retries": 0.0,
            "units": 0.0,
        })
    return out


def runtime_attribution_snapshot() -> dict:
    """Cumulative process and exclusive category counters for health/debug."""
    rows = _cost_totals_copy()
    return {
        "process": {
            "uptime_seconds": round(
                max(0.0, time.monotonic() - _PROCESS_STARTED_MONO), 3),
            "cpu_seconds": round(max(0.0, time.process_time()), 6),
        },
        "categories": _aggregate_cost(rows),
        "lanes": _aggregate_cost(rows, by_lane=True),
    }


def _int_env(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(str(os.getenv(name, default) or default).strip())
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))


def _threshold() -> int:
    # Acceptance gate fixed before the containment deploy:
    # at most 1,281 calls/15m (>=60% below the measured incident baseline).
    return _int_env("RUNTIME_COST_GUARD_KLINE_15M_MAX", 1281, 1, 1_000_000)


def _cold_threshold() -> int:
    return _int_env("RUNTIME_COST_GUARD_COLD_FETCH_15M_MAX", 384, 1, 1_000_000)


def _eviction_threshold() -> int:
    return _int_env("RUNTIME_COST_GUARD_TAPE_EVICTION_15M_MAX", 4, 0, 1_000_000)


def _quality_hold_max() -> int:
    return _int_env("RUNTIME_COST_GUARD_QUALITY_HOLD_MAX", 700, 1, 1_000_000)


def _quality_hold_growth_threshold() -> int:
    return _int_env(
        "RUNTIME_COST_GUARD_QUALITY_HOLD_GROWTH_15M_MAX", 48, 1, 1_000_000)


def _window_seconds() -> int:
    return _int_env("RUNTIME_COST_GUARD_WINDOW_SECONDS", 900, 300, 3600)


def _alert_cooldown_seconds() -> int:
    return _int_env("RUNTIME_COST_GUARD_ALERT_COOLDOWN_SECONDS", 3600, 300, 86400)


def _initial_state() -> Dict[str, Any]:
    return {
        "status": "warming",
        "reason": "WARMING",
        "reasons": [],
        "sample_complete": False,
        "sample_index": 0,
        "threshold_kline_calls_15m": _threshold(),
        "normalized_kline_calls_15m": None,
        "observed_kline_delta": None,
        "threshold_cold_fetches_15m": _cold_threshold(),
        "normalized_cold_fetches_15m": None,
        "observed_cold_fetch_delta": None,
        "threshold_tape_evictions_15m": _eviction_threshold(),
        "normalized_tape_evictions_15m": None,
        "observed_tape_eviction_delta": None,
        "quality_hold_max": _quality_hold_max(),
        "quality_hold_growth_15m_max": _quality_hold_growth_threshold(),
        "quality_hold_count": None,
        "normalized_quality_hold_growth_15m": None,
        "observed_quality_hold_delta": None,
        "tape_entries": None,
        "tape_cap": None,
        "observed_seconds": None,
        "sampled_at": None,
        "owner_violations": 0,
        "last_owner_thread": "",
        "process_cpu_seconds": round(max(0.0, time.process_time()), 6),
        "process_cpu_delta": None,
        "process_cpu_pct_one_core": None,
        "process_non_cpu_seconds": None,
        "cost_attribution_coverage_pct": None,
        "cost_unattributed_cpu_seconds": None,
        "cost_attribution_15m": {},
        "cost_attribution_lanes_15m": {},
        "cost_cumulative": {},
    }


_STATE: Dict[str, Any] = _initial_state()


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


def _refresh_thresholds_locked() -> None:
    _STATE.update({
        "threshold_kline_calls_15m": _threshold(),
        "threshold_cold_fetches_15m": _cold_threshold(),
        "threshold_tape_evictions_15m": _eviction_threshold(),
        "quality_hold_max": _quality_hold_max(),
        "quality_hold_growth_15m_max": _quality_hold_growth_threshold(),
    })


def _breach_reasons_locked() -> list[str]:
    reasons: list[str] = []
    if int(_STATE.get("owner_violations") or 0) > 0:
        reasons.append("SECOND_CANDIDATE_BOOK_OWNER_BLOCKED")

    value = _STATE.get("normalized_kline_calls_15m")
    if value is not None and float(value) > float(_STATE["threshold_kline_calls_15m"]):
        reasons.append("KLINE_RATE_ABOVE_GUARD")

    evictions = _STATE.get("normalized_tape_evictions_15m")
    eviction_breach = (
        evictions is not None
        and float(evictions) > float(_STATE["threshold_tape_evictions_15m"])
    )
    if eviction_breach:
        reasons.append("TAPE_EVICTION_RATE_ABOVE_GUARD")

    cold = _STATE.get("normalized_cold_fetches_15m")
    # The first process sample naturally warms an empty cache. Cold fetches
    # alone become actionable from sample two; any simultaneous eviction makes
    # the first sample a real cyclic-thrash incident and is actionable at once.
    if (cold is not None
            and float(cold) > float(_STATE["threshold_cold_fetches_15m"])
            and (int(_STATE.get("sample_index") or 0) >= 2 or eviction_breach)):
        reasons.append("COLD_FETCH_RATE_ABOVE_GUARD")

    count = _STATE.get("quality_hold_count")
    if count is not None and int(count) > int(_STATE["quality_hold_max"]):
        reasons.append("QUALITY_HOLD_COUNT_ABOVE_GUARD")
    growth = _STATE.get("normalized_quality_hold_growth_15m")
    if (growth is not None
            and float(growth) > float(_STATE["quality_hold_growth_15m_max"])):
        reasons.append("QUALITY_HOLD_GROWTH_ABOVE_GUARD")
    return reasons


def _finish_verdict_locked(previous: str, now_mono: float, *,
                            new_sample: bool = False) -> dict:
    reasons = _breach_reasons_locked()
    if reasons:
        status = "breach"
        reason = reasons[0]
    elif bool(_STATE.get("sample_complete")):
        status = "ok"
        reason = "RUNTIME_COST_WITHIN_GUARD"
    else:
        status = "warming"
        reason = "WARMING"
    _STATE.update({"status": status, "reason": reason, "reasons": reasons})
    out = dict(_STATE)
    out["state_changed"] = previous != status
    out["new_sample"] = bool(new_sample)
    out["alert_due"] = bool(
        status == "breach" and _claim_alert_locked(now_mono))
    return out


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
    """Record, expose and rate-limit an attempted second full-book owner."""
    now_m = float(time.monotonic() if now_mono is None else now_mono)
    actual = str(thread_name or threading.current_thread().name or "unknown")
    with _LOCK:
        previous = str(_STATE.get("status") or "warming")
        _refresh_thresholds_locked()
        _STATE.update({
            "owner_violations": int(_STATE.get("owner_violations") or 0) + 1,
            "last_owner_thread": actual,
            "sampled_at": _utc_stamp(now_utc),
        })
        return _finish_verdict_locked(previous, now_m)


def observe_runtime_metrics(
    total_calls: int,
    *,
    tape_cold_fetches: Optional[int] = None,
    tape_evictions: Optional[int] = None,
    quality_hold_count: Optional[int] = None,
    tape_entries: Optional[int] = None,
    tape_cap: Optional[int] = None,
    now_mono: Optional[float] = None,
    now_utc: Optional[datetime] = None,
) -> dict:
    """Normalize cumulative runtime metrics into one fifteen-minute verdict."""
    global _BASE_AT, _BASE_COUNTERS, _BASE_QUALITY_HOLD, _SAMPLE_INDEX
    global _BASE_PROCESS_CPU, _BASE_COST_TOTALS
    now_m = float(time.monotonic() if now_mono is None else now_mono)
    process_cpu = max(0.0, float(time.process_time()))
    cost_totals = _cost_totals_copy()
    cost_cumulative = _aggregate_cost(cost_totals)
    counters = {"kline_calls": max(0, int(total_calls or 0))}
    if tape_cold_fetches is not None:
        counters["tape_cold_fetches"] = max(0, int(tape_cold_fetches or 0))
    if tape_evictions is not None:
        counters["tape_evictions"] = max(0, int(tape_evictions or 0))
    qhold = (None if quality_hold_count is None
             else max(0, int(quality_hold_count or 0)))
    window = _window_seconds()

    with _LOCK:
        previous = str(_STATE.get("status") or "warming")
        _refresh_thresholds_locked()
        _STATE["process_cpu_seconds"] = round(process_cpu, 6)
        _STATE["cost_cumulative"] = cost_cumulative
        if qhold is not None:
            _STATE["quality_hold_count"] = qhold
        if tape_entries is not None:
            _STATE["tape_entries"] = max(0, int(tape_entries or 0))
        if tape_cap is not None:
            _STATE["tape_cap"] = max(0, int(tape_cap or 0))

        reset = (_BASE_AT is None or _BASE_PROCESS_CPU is None
                 or process_cpu < float(_BASE_PROCESS_CPU or 0.0)
                 or any(
                     key in _BASE_COUNTERS and value < _BASE_COUNTERS[key]
                     for key, value in counters.items()
                 ))
        if reset:
            _BASE_AT = now_m
            _BASE_COUNTERS = dict(counters)
            _BASE_QUALITY_HOLD = qhold
            _BASE_PROCESS_CPU = process_cpu
            _BASE_COST_TOTALS = cost_totals
            _SAMPLE_INDEX = 0
            _STATE.update({
                "sample_complete": False,
                "sample_index": 0,
                "normalized_kline_calls_15m": None,
                "observed_kline_delta": None,
                "normalized_cold_fetches_15m": None,
                "observed_cold_fetch_delta": None,
                "normalized_tape_evictions_15m": None,
                "observed_tape_eviction_delta": None,
                "normalized_quality_hold_growth_15m": None,
                "observed_quality_hold_delta": None,
                "process_cpu_delta": None,
                "process_cpu_pct_one_core": None,
                "process_non_cpu_seconds": None,
                "cost_attribution_coverage_pct": None,
                "cost_unattributed_cpu_seconds": None,
                "cost_attribution_15m": {},
                "cost_attribution_lanes_15m": {},
                "observed_seconds": None,
                "sampled_at": _utc_stamp(now_utc),
            })
            return _finish_verdict_locked(previous, now_m)

        elapsed = max(0.0, now_m - float(_BASE_AT))
        if elapsed < window:
            return _finish_verdict_locked(previous, now_m)

        def _normalized(name: str) -> tuple[Optional[int], Optional[float]]:
            if name not in counters or name not in _BASE_COUNTERS:
                return None, None
            delta = max(0, int(counters[name]) - int(_BASE_COUNTERS[name]))
            return delta, round(float(delta) * 900.0 / max(1.0, elapsed), 2)

        kline_delta, kline_rate = _normalized("kline_calls")
        cold_delta, cold_rate = _normalized("tape_cold_fetches")
        eviction_delta, eviction_rate = _normalized("tape_evictions")
        quality_delta: Optional[int] = None
        quality_rate: Optional[float] = None
        if qhold is not None and _BASE_QUALITY_HOLD is not None:
            quality_delta = int(qhold) - int(_BASE_QUALITY_HOLD)
            quality_rate = round(
                float(max(0, quality_delta)) * 900.0 / max(1.0, elapsed), 2)

        process_cpu_delta = max(
            0.0, process_cpu - float(_BASE_PROCESS_CPU or 0.0))
        process_cpu_pct = round(
            process_cpu_delta * 100.0 / max(1e-9, elapsed), 3)
        process_non_cpu = max(0.0, elapsed - process_cpu_delta)
        cost_delta_rows: Dict[tuple, Dict[str, float]] = {}
        fields = ("calls", "wall_seconds", "cpu_seconds", "wait_seconds",
                  "errors", "retries", "units")
        for cost_key in set(cost_totals) | set(_BASE_COST_TOTALS):
            current = cost_totals.get(cost_key) or {}
            baseline = _BASE_COST_TOTALS.get(cost_key) or {}
            cost_delta_rows[cost_key] = {
                field: max(0.0, float(current.get(field) or 0.0)
                           - float(baseline.get(field) or 0.0))
                for field in fields
            }
        category_delta = _aggregate_cost(cost_delta_rows)
        lane_delta = _aggregate_cost(cost_delta_rows, by_lane=True)
        scale = 900.0 / max(1.0, elapsed)
        attributed_cpu = sum(
            float(row.get("cpu_seconds") or 0.0)
            for row in category_delta.values())
        attributed_wall = sum(
            float(row.get("wall_seconds") or 0.0)
            for row in category_delta.values())

        def _format_attribution(source):
            formatted = {}
            for name, row in sorted(source.items()):
                cpu = float(row.get("cpu_seconds") or 0.0)
                wall = float(row.get("wall_seconds") or 0.0)
                formatted[name] = {
                    "calls": round(float(row.get("calls") or 0.0) * scale, 2),
                    "cpu_seconds": round(cpu * scale, 4),
                    "wall_seconds": round(wall * scale, 4),
                    "wait_seconds": round(
                        float(row.get("wait_seconds") or 0.0) * scale, 4),
                    "errors": round(float(row.get("errors") or 0.0) * scale, 2),
                    "retries": round(float(row.get("retries") or 0.0) * scale, 2),
                    "units": round(float(row.get("units") or 0.0) * scale, 2),
                    "cpu_share_pct": round(
                        cpu * 100.0 / max(1e-9, process_cpu_delta), 2)
                        if process_cpu_delta > 0 else 0.0,
                    "instrumented_wall_share_pct": round(
                        wall * 100.0 / max(1e-9, attributed_wall), 2)
                        if attributed_wall > 0 else 0.0,
                }
            return formatted

        attribution = _format_attribution(category_delta)
        lane_attribution = _format_attribution(lane_delta)
        coverage = (min(100.0, attributed_cpu * 100.0
                        / max(1e-9, process_cpu_delta))
                    if process_cpu_delta > 0 else 0.0)

        _SAMPLE_INDEX += 1
        _STATE.update({
            "sample_complete": True,
            "sample_index": _SAMPLE_INDEX,
            "normalized_kline_calls_15m": kline_rate,
            "observed_kline_delta": kline_delta,
            "normalized_cold_fetches_15m": cold_rate,
            "observed_cold_fetch_delta": cold_delta,
            "normalized_tape_evictions_15m": eviction_rate,
            "observed_tape_eviction_delta": eviction_delta,
            "normalized_quality_hold_growth_15m": quality_rate,
            "observed_quality_hold_delta": quality_delta,
            "process_cpu_delta": round(process_cpu_delta, 6),
            "process_cpu_pct_one_core": process_cpu_pct,
            "process_non_cpu_seconds": round(process_non_cpu, 4),
            "cost_attribution_coverage_pct": round(coverage, 2),
            "cost_unattributed_cpu_seconds": round(
                max(0.0, process_cpu_delta - attributed_cpu), 6),
            "cost_attribution_15m": attribution,
            "cost_attribution_lanes_15m": lane_attribution,
            "observed_seconds": round(elapsed, 1),
            "sampled_at": _utc_stamp(now_utc),
        })
        _BASE_AT = now_m
        _BASE_COUNTERS = dict(counters)
        _BASE_QUALITY_HOLD = qhold
        _BASE_PROCESS_CPU = process_cpu
        _BASE_COST_TOTALS = cost_totals
        return _finish_verdict_locked(previous, now_m, new_sample=True)


def observe_kline_calls(total_calls: int, *, now_mono: Optional[float] = None,
                        now_utc: Optional[datetime] = None) -> dict:
    """Backward-compatible kline-only sampler used by focused tests/tools."""
    return observe_runtime_metrics(
        total_calls, now_mono=now_mono, now_utc=now_utc)


def snapshot() -> dict:
    """Constant-time, non-secret state for the health endpoint."""
    with _LOCK:
        return dict(_STATE)


def _reset_for_tests() -> None:
    global _BASE_AT, _BASE_COUNTERS, _BASE_QUALITY_HOLD
    global _BASE_PROCESS_CPU, _BASE_COST_TOTALS
    global _LAST_ALERT_AT, _SAMPLE_INDEX
    with _LOCK:
        _BASE_AT = None
        _BASE_COUNTERS = {}
        _BASE_QUALITY_HOLD = None
        _BASE_PROCESS_CPU = None
        _BASE_COST_TOTALS = {}
        _LAST_ALERT_AT = 0.0
        _SAMPLE_INDEX = 0
        _STATE.clear()
        _STATE.update(_initial_state())
    with _COST_LOCK:
        _COST_TOTALS.clear()
    try:
        _COST_LOCAL.stack = []
    except Exception:
        pass
