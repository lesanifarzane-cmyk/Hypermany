"""Phase 1 — STRUCTURED DECISION TRACE (handoff §9 مرحله ۱).

قانون کاربر (۲۰۲۶-۱۱-۰۸): «هیچ reject بدون reason code مجاز نیست».

این ماژول هیچ رفتاری را عوض نمی‌کند؛ فقط یک مسیر **مشاهده‌پذیری**
(observability) اضافه می‌کند:

  candidate_created → pattern_candidates → geometry_validated → selected
  → armed → touch → break_close/tohom → confirmed/rejected → published

برای هر gate این فیلدها ثبت می‌شود:
  gate_name, input_values, decision, reason_code, timestamp,
  setup_code, symbol, trigger_tf, pattern_instance_id

قواعد طراحی (سازگار با «جراحی»):
  * هیچ import چرخه‌ای (circular) با هستهٔ رندر/تلگرام/DB ندارد.
  * اگر به هر دلیلی در محیط خاموش باشد، هیچ استثنایی به مسیر اصلی نشت
    نمی‌کند — همه‌چیز در try/except محصور است.
  * خروجی به‌صورت خط JSON به stdout چاپ می‌شود (همان الگوی لاگ
    `print(...)` که کل مخزن از قبل استفاده می‌کند) تا هیچ لایهٔ ذخیره‌سازی
    جدیدی (که DB است) ساخته نشود.
  * فعال/غیرفعال بودن با `VIVA_DECISION_TRACE` کنترل می‌شود؛ پیش‌فرض
    **روشن** است چون ممیزی خواسته «هیچ reject بدون reason code» قابل اثبات
    باشد. حجم لاگ با `VIVA_DECISION_TRACE=0` کاملاً خاموش می‌شود.
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Dict, Iterable, List, Optional

# ── lifecycle steps (the exact chain the handoff asks to observe) ────────────
STEP_CANDIDATE_CREATED = "candidate_created"
STEP_PATTERN_CANDIDATES = "pattern_candidates"
STEP_GEOMETRY_VALIDATED = "geometry_validated"
STEP_SELECTED = "selected"
STEP_ARMED = "armed"
STEP_TOUCH = "touch"
STEP_BREAK_CLOSE = "break_close"
STEP_TOHOM = "tohom"
STEP_CONFIRMED = "confirmed"
STEP_REJECTED = "rejected"
STEP_PUBLISHED = "published"

LIFECYCLE_STEPS = (
    STEP_CANDIDATE_CREATED,
    STEP_PATTERN_CANDIDATES,
    STEP_GEOMETRY_VALIDATED,
    STEP_SELECTED,
    STEP_ARMED,
    STEP_TOUCH,
    STEP_BREAK_CLOSE,
    STEP_TOHOM,
    STEP_CONFIRMED,
    STEP_REJECTED,
    STEP_PUBLISHED,
)

_LOCK = threading.Lock()
_SEQ = {"n": 0}
# (step, gate, decision, reason, symbol, tf, pid) -> {first, last, n}
_DEDUPE: Dict[tuple, Dict[str, float]] = {}
_DEDUPE_WINDOW = float(os.getenv("VIVA_TRACE_DEDUPE_WINDOW", "900") or 900)
_DEDUPE_REPORT_EVERY = int(os.getenv("VIVA_TRACE_DEDUPE_EVERY", "25") or 25)


def trace_enabled() -> bool:
    """`VIVA_DECISION_TRACE=0` خاموش؛ پیش‌فرض روشن."""
    return str(os.getenv("VIVA_DECISION_TRACE", "1") or "1").strip().lower() \
        not in ("0", "false", "off", "no")


def _now_iso() -> str:
    try:
        from datetime import datetime, timezone
        return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    except Exception:
        return str(time.time())


def _clip(value: Any, limit: int = 220) -> Any:
    """مقدارهای trace نباید لاگ را منفجر کنند."""
    try:
        if value is None or isinstance(value, (int, float, bool)):
            return value
        if isinstance(value, str):
            return value[:limit]
        if isinstance(value, (list, tuple)):
            return [_clip(v, limit) for v in list(value)[:8]]
        if isinstance(value, dict):
            return {str(k): _clip(v, limit) for k, v in list(value.items())[:12]}
        return str(value)[:limit]
    except Exception:
        return "<unprintable>"


def emit(*, step: str, decision: str = "", reason_code: str = "",
         gate_name: str = "", setup_code: str = "", symbol: str = "",
         trigger_tf: str = "", pattern_instance_id: str = "",
         input_values: Optional[Dict[str, Any]] = None,
         extra: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """یک رویداد ساخت‌یافتهٔ trace چاپ می‌کند و همان dict را برمی‌گرداند.

    هیچ‌گاه raise نمی‌کند — این مسیر نباید یک اسکن را بشکند.
    """
    if not trace_enabled():
        return None
    # ── DEDUPLICATION (owner 2026-12-02, «۳۷ بار» ) ──────────────────────────
    # The same rejection was printed once per retry (37 identical lines in one
    # scan), which is pure log and CPU churn and buries the real events. One
    # line per (step, gate, decision, reason, symbol, tf, pid) per process,
    # with a `repeats` count appended when the same decision recurs inside the
    # reporting window. Distinct gates/reasons/symbols are never suppressed.
    try:
        _key = (str(step or ""), str(gate_name or ""), str(decision or ""),
                str(reason_code or ""), str(symbol or "").upper(),
                str(trigger_tf or ""), str(pattern_instance_id or ""))
        _now = time.time()
        with _LOCK:
            _seen = _DEDUPE.setdefault(_key, {"first": _now, "n": 0, "last": 0.0})
            _seen["n"] += 1
            repeat = _seen["n"]
            suppress = (repeat > 1 and (_now - _seen["last"]) < _DEDUPE_WINDOW
                        and repeat % _DEDUPE_REPORT_EVERY != 0)
            _seen["last"] = _now
            if len(_DEDUPE) > 4096:          # never grow without bound
                _DEDUPE.clear()
            _seen = dict(_seen)
        if suppress:
            return None
    except Exception:
        repeat = 1
    try:
        with _LOCK:
            _SEQ["n"] += 1
            seq = _SEQ["n"]
        record: Dict[str, Any] = {
            "ts": _now_iso(),
            "seq": seq,
            "step": str(step or ""),
            "decision": str(decision or ""),
            "reason_code": str(reason_code or ""),
            "gate_name": str(gate_name or ""),
            "setup_code": str(setup_code or "").upper(),
            "symbol": str(symbol or "").upper(),
            "trigger_tf": str(trigger_tf or ""),
            "pattern_instance_id": str(pattern_instance_id or ""),
        }
        if repeat > 1:
            record["repeats"] = int(repeat)
        if input_values:
            record["input_values"] = _clip(input_values)
        if extra:
            record["extra"] = _clip(extra)
        line = "VIVA_TRACE " + json.dumps(record, ensure_ascii=False, sort_keys=True)
        print(line, flush=True)
        return record
    except Exception:
        return None


# ── candidate-scoped helpers ────────────────────────────────────────────────

def _candidate_ids(candidate) -> Dict[str, str]:
    """شناسه‌های ثابت candidate را بدون دست‌زدن به ساختارش می‌خواند."""
    md = {}
    try:
        md = getattr(candidate, "metadata", None) or {}
    except Exception:
        md = {}
    if not isinstance(md, dict):
        md = {}
    return {
        "setup_code": str(getattr(candidate, "setup_code", "") or md.get("setup_code") or ""),
        "symbol": str(getattr(candidate, "symbol", "") or ""),
        "trigger_tf": str(getattr(candidate, "trigger_timeframe", "") or ""),
        "pattern_instance_id": str(
            md.get("pattern_instance_id") or md.get("pattern_lineage_key")
            or md.get("selected_pattern_pid") or md.get("pattern_pid") or ""),
        "signal_id": str(getattr(candidate, "signal_id", "") or ""),
    }


def trace_candidate(candidate, step: str, *, decision: str = "",
                    reason_code: str = "", gate_name: str = "",
                    input_values: Optional[Dict[str, Any]] = None,
                    extra: Optional[Dict[str, Any]] = None,
                    pattern_instance_id: str = "") -> Optional[Dict[str, Any]]:
    """emit() با شناسه‌های خودکارِ candidate."""
    try:
        ids = _candidate_ids(candidate)
        return emit(
            step=step, decision=decision, reason_code=reason_code,
            gate_name=gate_name,
            setup_code=ids["setup_code"], symbol=ids["symbol"],
            trigger_tf=ids["trigger_tf"],
            pattern_instance_id=pattern_instance_id or ids["pattern_instance_id"],
            input_values=input_values, extra=extra,
        )
    except Exception:
        return None


def trace_gate(gate_name: str, *, decision: str, reason_code: str,
               setup_code: str = "", symbol: str = "", trigger_tf: str = "",
               pattern_instance_id: str = "",
               input_values: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """ثبت یک gate با قرارداد اجباری هندوف.

    `reason_code` اجباری است: اگر gate تصمیم منفی گرفته و reason_code خالی
    باشد، خودِ trace این را با `MISSING_REASON_CODE` علامت می‌زند تا در
    بازبینی دیده شود.
    """
    try:
        rc = str(reason_code or "")
        if not rc and str(decision or "").upper() in ("REJECT", "VETO", "BLOCK", "FAIL"):
            rc = "MISSING_REASON_CODE"
        return emit(step="gate", decision=decision, reason_code=rc,
                    gate_name=gate_name, setup_code=setup_code, symbol=symbol,
                    trigger_tf=trigger_tf, pattern_instance_id=pattern_instance_id,
                    input_values=input_values)
    except Exception:
        return None


def rejected_reason(reason_code: str) -> str:
    """نرمال‌سازی reason_code — هیچ reject بدون کد."""
    rc = str(reason_code or "").strip()
    return rc or "UNSPECIFIED_REJECT"


def summarize(reasons: Iterable[str]) -> Dict[str, int]:
    """شمارش دلیل ردها — خروجی آماری خواسته‌شده در هندوف."""
    out: Dict[str, int] = {}
    try:
        for r in reasons or ():
            k = rejected_reason(r)
            out[k] = int(out.get(k, 0)) + 1
    except Exception:
        pass
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))
