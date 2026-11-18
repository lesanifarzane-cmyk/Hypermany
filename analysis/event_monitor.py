"""Phase 4 — EVENT MONITOR: ARM / TOUCH / CLOSE / TOHOM (handoff 2026-11-08 §3).

مسئلهٔ کاربر (۲۰۲۶-۱۱-۰۸، «مشکل تایید بعد از تی پی»):

    «چرا باید ۵۰۰ دقیقه بعد تایید بده؟ وقتی موقعیت شناسایی شده و قیمت به
     نقطهٔ ورود رسید، باید همان لحظه تایید داده بشه — نه اینکه دیر شد پس
     کانفرمد شدن نباید صادر بشه.»

این ماژول **جایگزین** late-veto نیست؛ **پیش از** آن کار می‌کند:

  1. `ARMED/READY`  → candidate معتبر است، geometry/entry/SL/TP آماده است.
  2. `ENTRY_TOUCH`  → قیمت live به محدودهٔ entry رسیده (در همان cycle).
  3. `ENTRY_CONFIRM`→ شرط نهایی setup: first valid trigger-TF close یا TOHOM.

قرارداد:
  * **idempotent**: هر event با کلید `(signal_id, event_type, event_key)` فقط
    یک‌بار ثبت می‌شود (`event_key` = زمانِ رویداد یا شناسهٔ کندل).
  * **bulk**: قیمت همهٔ نمادها در یک snapshot گرفته می‌شود (نه یک درخواست
    به‌ازای هر candidate).
  * **fail-open**: خطای API هرگز candidate را حذف نمی‌کند؛ فقط log + retry.
  * **late/chase guard = safety net**: اگر رویداد از دست رفته بود و قیمت از
    TP1 گذشته بود، تأیید دیرهنگام به‌عنوان «ورود تازه» صادر نمی‌شود؛ علت
    با reason_code مشخص ثبت می‌شود.
  * **state پایدار**: `last_seen_price`, `last_event_state`, `first_touch_at`,
    `first_break_close_at`, `bars_since_break`, `last_monitor_at` در metadata
    همان candidate ذخیره می‌شوند (بدون تغییر schema دیتابیس).

این ماژول هیچ قالب تلگرام، هیچ ID و هیچ reply-chain را لمس نمی‌کند.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

# ── event states ───────────────────────────────────────────────────────────
ST_ARMED = "ARMED"
ST_TOUCH = "TOUCH"
ST_CLOSE = "CLOSE"
ST_TOHOM = "TOHOM"
ST_CONFIRMED = "CONFIRMED"
ST_REJECTED = "REJECTED"

# ── event types (the idempotency keys) ─────────────────────────────────────
EV_TOUCH = "ENTRY_TOUCH"
EV_CLOSE = "ENTRY_CONFIRM"
EV_TOHOM = "ENTRY_CONFIRM_TOHOM"

# ── reason codes (mandatory — no reject without a code) ────────────────────
RC_TOUCH_REACHED = "TOUCH_REACHED"
RC_BREAK_CLOSE = "BREAK_CLOSE_VALID"
RC_TOHOM_READY = "TOHOM_READY"
RC_TOUCH_MISSED = "TOUCH_MISSED"
RC_BREAK_CLOSE_MISSED = "BREAK_CLOSE_MISSED"
RC_LATE_TP1 = "LATE_TP1"
RC_CHASED_ENTRY = "CHASED_ENTRY"
RC_NO_NEW_BAR = "NO_NEW_BAR"
RC_TOHOM_NOT_READY = "TOHOM_NOT_READY"
RC_API_PRICE_MISSING = "API_PRICE_MISSING"

# event state keys stored in candidate.metadata
MD_EVENT_STATE = "event_state"
MD_EVENT_TOUCH_AT = "event_touch_at"
MD_EVENT_TOUCH_BAR = "event_touch_bar_id"
MD_EVENT_CLOSE_AT = "event_close_at"
MD_EVENT_CLOSE_BAR = "event_close_bar_id"
MD_EVENT_TOHOM_AT = "event_tohom_at"
MD_EVENT_SEEN = "event_seen"          # {event_type: event_key}
MD_EVENT_LAST_PRICE = "event_last_seen_price"
MD_EVENT_LAST_AT = "event_last_monitor_at"
MD_EVENT_BARS_SINCE_BREAK = "event_bars_since_break"
MD_EVENT_MISSED = "event_missed"      # [reason_code, ...]


def monitor_enabled() -> bool:
    """`VIVA_EVENT_MONITOR=0` خاموش؛ پیش‌فرض روشن."""
    import os
    return str(os.getenv("VIVA_EVENT_MONITOR", "1") or "1").strip().lower() \
        not in ("0", "false", "off", "no")


# ═══════════════════════════ candidate state ═══════════════════════════

def event_state(candidate) -> str:
    try:
        md = getattr(candidate, "metadata", None) or {}
        if not isinstance(md, dict):
            return ""
        return str(md.get(MD_EVENT_STATE) or "")
    except Exception:
        return ""


def _md(candidate) -> Dict[str, Any]:
    try:
        md = getattr(candidate, "metadata", None)
        if not isinstance(md, dict):
            md = {}
            candidate.metadata = md
        return md
    except Exception:
        return {}


def seen_events(candidate) -> Dict[str, str]:
    md = _md(candidate)
    s = md.get(MD_EVENT_SEEN)
    return dict(s) if isinstance(s, dict) else {}


def _already_seen(candidate, event_type: str, event_key: str) -> bool:
    """idempotency: (signal_id, event_type, event_key) فقط یک‌بار."""
    try:
        s = seen_events(candidate)
        return str(s.get(event_type) or "") == str(event_key or "")
    except Exception:
        return False


def _mark_seen(candidate, event_type: str, event_key: str) -> None:
    md = _md(candidate)
    s = md.get(MD_EVENT_SEEN)
    if not isinstance(s, dict):
        s = {}
    s[str(event_type)] = str(event_key or "")
    md[MD_EVENT_SEEN] = s


def record_missed(candidate, reason_code: str) -> None:
    md = _md(candidate)
    lst = md.get(MD_EVENT_MISSED)
    if not isinstance(lst, list):
        lst = []
    rc = str(reason_code or RC_API_PRICE_MISSING)
    if rc not in lst:
        lst.append(rc)
    md[MD_EVENT_MISSED] = lst[-12:]


def missed_reasons(candidate) -> List[str]:
    md = _md(candidate)
    lst = md.get(MD_EVENT_MISSED)
    return [str(x) for x in lst] if isinstance(lst, list) else []


# ═══════════════════════════ entry band ═══════════════════════════

def entry_band(candidate) -> Optional[Tuple[float, float, str]]:
    """باند ورود candidate: (low, high, source).

    منبع‌ها به‌ترتیب اولویت:
      1. `entry_zone_bottom/top`  (باند رسم‌شده)
      2. `planned_entry` ± ATR/2   (نقطهٔ ورود تنها)
      3. `sl` تا `planned_entry`   (باند فاصلهٔ ابطال→ورود)
    """
    try:
        md = _md(candidate)
        lo = md.get("entry_zone_bottom")
        hi = md.get("entry_zone_top")
        if lo is not None and hi is not None and float(lo) > 0 and float(hi) > 0:
            a, b = sorted((float(lo), float(hi)))
            return a, b, "entry_zone"
        entry = float(getattr(candidate, "planned_entry", 0) or 0)
        if entry <= 0:
            return None
        atr = float(md.get("atr") or 0) or abs(entry) * 0.002
        return entry - 0.5 * atr, entry + 0.5 * atr, "planned_entry"
    except Exception:
        return None


def break_edge(candidate) -> Optional[Tuple[float, str]]:
    """لبهٔ شکست candidate: (level, source)."""
    try:
        md = _md(candidate)
        for key in ("confirm_level_used", "viva_breakout_line", "viva_break_line",
                    "viva_watch_line", "pin_high", "pattern_break_level"):
            v = md.get(key)
            if v is not None and float(v) > 0:
                return float(v), str(key)
        return None
    except Exception:
        return None


def direction_of(candidate) -> str:
    try:
        return str(getattr(candidate, "direction", "") or "LONG").upper()
    except Exception:
        return "LONG"


# ═══════════════════════════ bulk evaluation ═══════════════════════════

def evaluate_touch(candidate, price: Optional[float]) -> Optional[Dict[str, Any]]:
    """آیا قیمت live به باند ورود رسیده است؟

    خروجی در صورت TOUCH: `{"event": EV_TOUCH, "reason_code": ..., "key": ...}`
    در غیر این صورت None.
    """
    try:
        if price is None or float(price) <= 0:
            return None
        band = entry_band(candidate)
        if band is None:
            return None
        lo, hi, _src = band
        px = float(price)
        if px < lo or px > hi:
            return None
        d = direction_of(candidate)
        # برای LONG، ورود از بالای باند «رسیدن» است؛ برای SHORT از پایین.
        # اما خودِ رسیدن به باند (لمس) رویداد است، نه جهت.
        md = _md(candidate)
        key = str(md.get(MD_EVENT_TOUCH_BAR) or f"{int(time.time())}")
        return {"event": EV_TOUCH, "reason_code": RC_TOUCH_REACHED,
                "key": key, "price": px, "band": [lo, hi], "direction": d}
    except Exception:
        return None


def evaluate_chase_guard(candidate, price: Optional[float]) -> Optional[str]:
    """safety net: آیا قیمت از TP1 گذشته (یعنی ورود chase شده)؟

    فقط وقتی رویداد از دست رفته باشد معنا دارد — یعنی هرگز جای event monitor
    را نمی‌گیرد.
    """
    try:
        if price is None:
            return None
        md = _md(candidate)
        tp1 = float(getattr(candidate, "tp1", 0) or 0) or float(md.get("tp1") or 0)
        if tp1 <= 0:
            return None
        px = float(price)
        d = direction_of(candidate)
        if d == "LONG" and px >= tp1:
            return RC_LATE_TP1
        if d == "SHORT" and px <= tp1:
            return RC_LATE_TP1
        return None
    except Exception:
        return None


def apply_touch(candidate, price: Optional[float], *,
                bar_id: str = "") -> Optional[Dict[str, Any]]:
    """رویداد TOUCH را (idempotent) ثبت می‌کند.

    اگر قبلاً همان event با همان key ثبت شده بود، None برمی‌گرداند
    (یعنی دوباره منتشر نمی‌شود).
    """
    try:
        if not monitor_enabled():
            return None
        ev = evaluate_touch(candidate, price)
        if ev is None:
            return None
        key = str(bar_id or ev.get("key") or "")
        if _already_seen(candidate, EV_TOUCH, key):
            return None
        md = _md(candidate)
        md[MD_EVENT_STATE] = ST_TOUCH
        md[MD_EVENT_TOUCH_AT] = str(time.time())
        md[MD_EVENT_TOUCH_BAR] = key
        md[MD_EVENT_LAST_PRICE] = float(price or 0)
        md[MD_EVENT_LAST_AT] = str(time.time())
        _mark_seen(candidate, EV_TOUCH, key)
        try:
            from analysis.decision_trace import trace_candidate as _dt_t
            _dt_t(candidate, "touch", decision="ACCEPT",
                  reason_code=str(ev.get("reason_code") or RC_TOUCH_REACHED),
                  gate_name="event_monitor",
                  input_values={"price": float(price or 0),
                                "band": ev.get("band"),
                                "direction": ev.get("direction")})
        except Exception:
            pass
        return ev
    except Exception:
        return None


def apply_close(candidate, *, bar_id: str = "", bars_since_break: int = 0,
                reason_code: str = RC_BREAK_CLOSE) -> Optional[Dict[str, Any]]:
    """رویداد CLOSE/TOHOM را (idempotent) ثبت می‌کند."""
    try:
        if not monitor_enabled():
            return None
        key = str(bar_id or f"{int(time.time())}")
        ev_type = EV_TOHOM if str(reason_code) == RC_TOHOM_READY else EV_CLOSE
        if _already_seen(candidate, ev_type, key):
            return None
        md = _md(candidate)
        md[MD_EVENT_STATE] = ST_TOHOM if ev_type == EV_TOHOM else ST_CLOSE
        md[MD_EVENT_CLOSE_AT] = str(time.time())
        md[MD_EVENT_CLOSE_BAR] = key
        md[MD_EVENT_BARS_SINCE_BREAK] = int(bars_since_break or 0)
        md[MD_EVENT_LAST_AT] = str(time.time())
        _mark_seen(candidate, ev_type, key)
        try:
            from analysis.decision_trace import trace_candidate as _dt_c
            _dt_c(candidate, "tohom" if ev_type == EV_TOHOM else "break_close",
                  decision="ACCEPT", reason_code=str(reason_code or RC_BREAK_CLOSE),
                  gate_name="event_monitor",
                  input_values={"bar_id": key,
                                "bars_since_break": int(bars_since_break or 0)})
        except Exception:
            pass
        return {"event": ev_type, "reason_code": reason_code, "key": key}
    except Exception:
        return None


def arm(candidate) -> None:
    """candidate معتبر و آمادهٔ ورود → ARMED."""
    try:
        md = _md(candidate)
        if not md.get(MD_EVENT_STATE):
            md[MD_EVENT_STATE] = ST_ARMED
        md[MD_EVENT_LAST_AT] = str(time.time())
    except Exception:
        pass


def touch_already_fired(candidate) -> bool:
    """آیا TOUCH قبلاً رخ داده؟ (برای «تأیید به‌موقع» — اگر touch رخ داده
    بود، تأییدِ بعد از آن نباید «دیر» شمرده شود مگر قیمت chase شده باشد)."""
    try:
        md = _md(candidate)
        return bool(md.get(MD_EVENT_TOUCH_AT))
    except Exception:
        return False


def publish_allowed(candidate, price: Optional[float]) -> Dict[str, Any]:
    """آیا اجازهٔ انتشار confirmation داده می‌شود؟

    خروجی: `{"ok": bool, "reason_code": str}`.

    قوانین:
      * اگر TOUCH رخ داده و قیمت chase نشده → OK (تأیید به‌موقع).
      * اگر قیمت از TP1 گذشته → REJECT با `LATE_TP1` (safety only).
      * اگر هیچ TOUCHی رخ نداده و رویداد از دست رفته → REJECT با
        `TOUCH_MISSED` (safety net؛ نه جایگزین monitor).
    """
    try:
        md = _md(candidate)
        chase = evaluate_chase_guard(candidate, price)
        if chase:
            record_missed(candidate, chase)
            return {"ok": False, "reason_code": chase}
        if touch_already_fired(candidate):
            return {"ok": True, "reason_code": RC_TOUCH_REACHED}
        # اگر confirmation از مسیر close/TOHOM آمده ولی touch ثبت نشده:
        # ممکن است قیمت از باند رد شده و کندل بسته شده باشد — این «EVENT
        # از دست رفته» است ولی هنوز chase نشده، پس اجازه می‌دهیم و علت را
        # ثبت می‌کنیم (بازبینی بعدی می‌بیند).
        if md.get(MD_EVENT_CLOSE_AT):
            record_missed(candidate, RC_TOUCH_MISSED)
            return {"ok": True, "reason_code": RC_TOUCH_MISSED}
        return {"ok": False, "reason_code": RC_TOUCH_MISSED}
    except Exception:
        return {"ok": True, "reason_code": "GUARD_ERROR_FAIL_OPEN"}


def snapshot(candidate) -> Dict[str, Any]:
    """وضعیت رویداد candidate — برای manifest/audit."""
    try:
        md = _md(candidate)
        return {
            "event_state": str(md.get(MD_EVENT_STATE) or ""),
            "touch_at": str(md.get(MD_EVENT_TOUCH_AT) or ""),
            "touch_bar_id": str(md.get(MD_EVENT_TOUCH_BAR) or ""),
            "close_at": str(md.get(MD_EVENT_CLOSE_AT) or ""),
            "close_bar_id": str(md.get(MD_EVENT_CLOSE_BAR) or ""),
            "tohom_at": str(md.get(MD_EVENT_TOHOM_AT) or ""),
            "bars_since_break": int(md.get(MD_EVENT_BARS_SINCE_BREAK) or 0),
            "last_seen_price": float(md.get(MD_EVENT_LAST_PRICE) or 0),
            "last_monitor_at": str(md.get(MD_EVENT_LAST_AT) or ""),
            "seen": seen_events(candidate),
            "missed": missed_reasons(candidate),
        }
    except Exception:
        return {}


def stats(candidates: Sequence[Any]) -> Dict[str, int]:
    """خروجی آماری خواسته‌شده در هندوف §10."""
    out: Dict[str, int] = {
        "armed": 0, "touched": 0, "closed": 0, "tohom": 0,
        "confirmed": 0, "touch_missed": 0, "break_close_missed": 0,
        "late_tp1": 0, "chased_entry": 0, "no_new_bar": 0,
        "tohom_not_ready": 0, "api_price_missing": 0,
    }
    try:
        for c in (candidates or ()):
            snap = snapshot(c)
            st = str(snap.get("event_state") or "")
            if st == ST_ARMED:
                out["armed"] += 1
            elif st == ST_TOUCH:
                out["touched"] += 1
            elif st == ST_CLOSE:
                out["closed"] += 1
            elif st == ST_TOHOM:
                out["tohom"] += 1
            elif st == ST_CONFIRMED:
                out["confirmed"] += 1
            for r in snap.get("missed") or ():
                key = str(r).lower()
                if key == RC_TOUCH_MISSED:
                    out["touch_missed"] += 1
                elif key == RC_BREAK_CLOSE_MISSED:
                    out["break_close_missed"] += 1
                elif key == RC_LATE_TP1:
                    out["late_tp1"] += 1
                elif key == RC_CHASED_ENTRY:
                    out["chased_entry"] += 1
                elif key == RC_NO_NEW_BAR:
                    out["no_new_bar"] += 1
                elif key == RC_TOHOM_NOT_READY:
                    out["tohom_not_ready"] += 1
                elif key == RC_API_PRICE_MISSING:
                    out["api_price_missing"] += 1
    except Exception:
        pass
    return out
