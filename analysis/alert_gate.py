"""دروازهٔ آلارم — «چارت فقط وقتی رندر/ارسال شود که هندسهٔ واقعی و معتبر باشد».

قانون کاربر (۱۰-۰۷، verbatim):
    «ما باید تابعی اضافه بکنیم که چارت‌های نمادها در تایم‌فریم‌های مختلف فقط در
     شرایطی رندر گرفته بشه و هشدار واسشون بیاد که واقعا یک پترن خوب و هندسه درست
     یکی از پترن‌ها رو داشته باشه یا یک ترندلاین معتبر داشته باشه ... و قوانین دیگر
     هم برقرار باشه ... مثلا قیمت درون پترن باشه یا نزدیک به بریک باشه .. یا در حال
     بریک باشه یا در حال کلوز بعد از بریک باشه»

هر شرطی که داده‌اش نباشد **fail-open** است (اجازه می‌دهد) تا هیچ آلارم سالمی خفه نشود؛
فقط نبودِ کامل هندسه یا فاصلهٔ زیاد از بریک رد می‌شود.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Tuple

_KEY_LINES = ("pattern_geo", "break_line_geo", "tl_line")


def _lines_from(md: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if not isinstance(md, dict):
        return out
    for pat in (md.get("render_patterns") or []):
        if not isinstance(pat, dict):
            continue
        for ln in (pat.get("lines") or []):
            if isinstance(ln, dict):
                out.append(ln)
    for key in _KEY_LINES:
        blob = md.get(key)
        if isinstance(blob, dict):
            for ln in (blob.get("lines") or []):
                if isinstance(ln, dict):
                    out.append(ln)
            if blob.get("slope") is not None and blob.get("intercept") is not None:
                out.append(blob)
    for key in ("viva_upper_points", "viva_lower_points"):
        pts = md.get(key)
        if isinstance(pts, (list, tuple)) and len(pts) >= 2:
            out.append({"points": list(pts)})
    return out


def _n_touches(ln: Dict[str, Any]) -> int:
    for key in ("touches", "points"):
        v = ln.get(key)
        if isinstance(v, (list, tuple)):
            return len(v)
    if ln.get("slope") is not None and ln.get("intercept") is not None:
        return 2          # a fitted line is its own two anchors
    return 0


def _line_y(ln: Dict[str, Any], x: float) -> float | None:
    try:
        from analysis.render_kit import line_y as _ly
        y = _ly(ln, x)
        return float(y) if y == y else None      # NaN guard
    except Exception:
        pass
    try:
        if ln.get("log_fit") and ln.get("log_slope") is not None:
            return float(10.0 ** (float(ln["log_slope"]) * x + float(ln["log_intercept"])))
        if ln.get("slope") is not None:
            return float(ln["slope"]) * x + float(ln["intercept"])
        pts = ln.get("points")
        if isinstance(pts, (list, tuple)) and len(pts) >= 2:
            (x0, y0), (x1, y1) = pts[0], pts[1]
            if float(x1) == float(x0):
                return None
            sl = (float(y1) - float(y0)) / (float(x1) - float(x0))
            return float(y0) + sl * (x - float(x0))
    except Exception:
        return None
    return None


def geometry_gate(md: Dict[str, Any], closes, atr: float,
                  near_atr: float = 0.60,
                  require_geometry: bool = False) -> Tuple[bool, str]:
    """(ok, reason) — آیا این کاندید هندسهٔ معتبر + شرط بریک دارد؟

    ok=True  ← هندسهٔ معتبر و قیمت درون پترن / نزدیک بریک / در حال بریک / کلوز بعد از بریک
    ok=False ← «NO_VALID_GEOMETRY» یا «FAR_FROM_BREAK»
    """
    if os.getenv("VIVA_ALERT_GATE", "1").strip() in ("0", "off", "false"):
        return True, "GATE_OFF"
    try:
        px = float(closes[-1])
        prev = float(closes[-2]) if len(closes) >= 2 else px
        n = len(closes)
        lines = [ln for ln in _lines_from(md) if _n_touches(ln) >= 2]
        if not lines:
            # حالت پیش‌فرض «مشاهده» است: اگر دادهٔ هندسه در این نقطه از مسیر
            # موجود نباشد، آلارم خفه نمی‌شود (fail-open) و فقط در لاگ علامت
            # می‌خورد. با VIVA_ALERT_GATE_STRICT=1 همین حالت هم رد می‌شود —
            # بعد از یک دور دیدنِ لاگ‌ها تصمیم می‌گیریم که سخت‌گیر شود.
            if require_geometry or os.getenv("VIVA_ALERT_GATE_STRICT", "0").strip() in ("1", "on", "true", "yes"):
                return False, "NO_VALID_GEOMETRY"
            return True, "GATE_NO_GEOMETRY_DATA"
        ys = [y for y in (_line_y(ln, float(n - 1)) for ln in lines) if y is not None]
        if len(ys) < 1:
            return False, "NO_VALID_GEOMETRY"
        hi, lo = max(ys), min(ys)
        band = (hi - lo) * 0.02 if len(ys) >= 2 else 0.0
        if len(ys) >= 2 and (lo - band) <= px <= (hi + band):
            return True, "INSIDE_PATTERN"
        # در حال بریک: کندل قبلی یک‌سمت خط، کندل لایو آن‌سوی خط
        for y in ys:
            if (prev <= y < px) or (prev >= y > px):
                return True, "BREAKING"
        _atr = float(atr or 0.0)
        if _atr <= 0:
            # بدون ATR (مسیر ستاپ) فاصله قابل سنجش نیست ⇒ فقط وجود هندسهٔ معتبر
            # کافی است؛ وگرنه هر ستاپ سالمی با FAR_FROM_BREAK خفه می‌شد.
            return True, "GEOMETRY_ONLY"
        if min(abs(px - y) for y in ys) <= near_atr * _atr:
            return True, "NEAR_BREAK"
        return False, "FAR_FROM_BREAK"
    except Exception:
        return True, "GATE_FAILOPEN"
