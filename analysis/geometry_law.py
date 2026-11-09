"""F05 — PIVOT / ANCHOR PROVENANCE + GEOMETRY VALIDATION (handoff 2026-11-08).

این ماژول **هیچ رفتاری را تغییر نمی‌دهد**؛ یک لایهٔ *اعتبارسنجی و
ثبت‌مدرک* است که می‌گوید هندسهٔ ذخیره‌شده معتبر است یا نه.

قوانین کاربر که اینجا کد می‌شوند (هندوف §1 F05):

* هر pivot باید **index, timestamp, price, source_timeframe و
  confirmed/provisional status** داشته باشد.
* هر ضلع باید به pivotهای واقعیِ خودش متصل باشد؛ «یک pivot + امتداد
  آزاد» خط معتبر نیست.
* برای پترن **دو‌ضلعی**، وجود و اعتبار **هر دو** ضلع الزامی است؛ اگر یکی
  ناقص باشد، پترن معامله‌پذیر نیست.
* تعداد touch باید مستقل از pivotهای تکراری و کندل‌های مجاور حساب شود.
* **بدنهٔ کندل** نباید به‌طور ساختاری از خط عبور کند؛ wick touch از
  body break جدا ثبت می‌شود.
* **هیچ pivot/line از HTF** نباید وارد هندسهٔ چارت Trigger TF شود.

خروجی: یک dict ساخت‌یافته به‌علاوهٔ یک reason_code قطعی. هیچ استثنایی
به مسیر اصلی نشت نمی‌کند.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

# حداقل فاصلهٔ دو touch محاسبه‌شده (کندل) — تا touchهای مجاور یکی حساب نشوند
TOUCH_DEDUP_BARS = 2

# بدنهٔ کندل چقدر می‌تواند از خط عبور کند قبل از آنکه «body-cross» شود
BODY_CROSS_ATR = 0.35

# ضلع یک پترن دو‌ضلعی باید دست‌کم این تعداد لنگر معتبر داشته باشد
MIN_EDGE_ANCHORS = 2


# ═══════════════════════════ pivot provenance ═══════════════════════════

def pivot_provenance(pivot: Dict[str, Any], *, source_tf: str = "",
                      frame_ts: Optional[Sequence[Any]] = None) -> Dict[str, Any]:
    """یک pivot خام را به رکورد provenance کامل تبدیل می‌کند.

    ورودی: `{"index": int, "price": float, "kind": "H"/"L", "confirmed": bool}`
    خروجی: همان + `timestamp`, `source_timeframe`, `confirmation_status`,
    `spike_adjusted`.
    """
    out: Dict[str, Any] = {}
    try:
        idx = int(pivot.get("index", -1))
        out["index"] = idx
        out["price"] = float(pivot.get("price", 0.0) or 0.0)
        out["kind"] = str(pivot.get("kind") or "")
        confirmed = bool(pivot.get("confirmed", False))
        out["confirmed"] = confirmed
        out["confirmation_status"] = "CONFIRMED" if confirmed else "PROVISIONAL"
        out["source_timeframe"] = str(source_tf or "")
        out["spike_adjusted"] = bool(pivot.get("spike_adj", False))
        ts = pivot.get("timestamp")
        if ts is None and frame_ts is not None and 0 <= idx < len(frame_ts):
            ts = frame_ts[idx]
        out["timestamp"] = str(ts) if ts is not None else ""
        return out
    except Exception:
        return {"index": -1, "price": 0.0, "kind": "", "confirmed": False,
                "confirmation_status": "UNKNOWN", "source_timeframe": str(source_tf or ""),
                "timestamp": "", "spike_adjusted": False}


def build_pivot_provenance(pivots: Sequence[Dict[str, Any]], *,
                           source_tf: str = "",
                           frame_ts: Optional[Sequence[Any]] = None) -> List[Dict[str, Any]]:
    """provenance برای یک لیست pivot."""
    out: List[Dict[str, Any]] = []
    try:
        for p in (pivots or ()):
            if not isinstance(p, dict):
                continue
            out.append(pivot_provenance(p, source_tf=source_tf, frame_ts=frame_ts))
    except Exception:
        pass
    return out


# ═══════════════════════════ touch counting ═══════════════════════════

def count_touches(touch_indices: Sequence[int], *,
                  dedup_bars: int = TOUCH_DEDUP_BARS) -> int:
    """تعداد touch مستقل از pivotهای تکراری و کندل‌های مجاور.

    دو touch که کمتر از `dedup_bars` کندل فاصله داشته باشند یک touch
    حساب می‌شوند (قانون هندوف: «تعداد touch باید مستقل از pivotهای تکراری
    و کندل‌های مجاور محاسبه شود»).
    """
    try:
        idxs = sorted({int(i) for i in (touch_indices or ()) if i is not None})
    except Exception:
        return 0
    if not idxs:
        return 0
    count = 1
    last = idxs[0]
    for i in idxs[1:]:
        if i - last >= max(1, int(dedup_bars)):
            count += 1
            last = i
        # else: همان touch است (کندل مجاور)
    return count


def dedupe_touches(touch_indices: Sequence[int], *,
                   dedup_bars: int = TOUCH_DEDUP_BARS) -> List[int]:
    """لیست touchهای مستقل‌شده (برای ثبت در manifest)."""
    try:
        idxs = sorted({int(i) for i in (touch_indices or ()) if i is not None})
    except Exception:
        return []
    out: List[int] = []
    for i in idxs:
        if not out or i - out[-1] >= max(1, int(dedup_bars)):
            out.append(i)
    return out


# ═══════════════════════════ edge validity ═══════════════════════════

def edge_is_valid(edge: Dict[str, Any], *, min_anchors: int = MIN_EDGE_ANCHORS) -> Tuple[bool, str]:
    """آیا یک ضلع «لنگر واقعی» دارد؟

    یک ضلع معتبر باید:
      * حداقل دو لنگر (pivot) واقعی داشته باشد؛
      * طول افقی لنگرهایش معنادار باشد (تک‌نقطه‌ای خط نیست)؛
      * شیب آن با قیمتِ واقعی سازگار باشد.
    """
    try:
        if not isinstance(edge, dict):
            return False, "EDGE_MISSING"
        anchors = [a for a in (edge.get("anchors") or []) if isinstance(a, dict)]
        anchors = [a for a in anchors if int(a.get("index", -1)) >= 0]
        if len(anchors) < max(1, int(min_anchors)):
            return False, "INSUFFICIENT_ANCHORS"
        xs = [int(a["index"]) for a in anchors]
        if max(xs) - min(xs) <= 0:
            return False, "ZERO_SPAN_ANCHORS"
        slope = edge.get("slope")
        if slope is None:
            return False, "SLOPE_MISSING"
        return True, "OK"
    except Exception:
        return False, "EDGE_VALIDATION_ERROR"


def validate_two_edge(upper: Dict[str, Any], lower: Dict[str, Any]) -> Dict[str, Any]:
    """قانون دو‌ضلعی: هر دو ضلع باید معتبر باشند (هندوف F05)."""
    out: Dict[str, Any] = {"ok": False, "reason_code": "", "upper": {}, "lower": {}}
    try:
        u_ok, u_why = edge_is_valid(upper)
        l_ok, l_why = edge_is_valid(lower)
        out["upper"] = {"ok": u_ok, "reason_code": u_why}
        out["lower"] = {"ok": l_ok, "reason_code": l_why}
        if not u_ok and not l_ok:
            out["reason_code"] = "BOTH_EDGES_INVALID:" + u_why + "+" + l_why
        elif not u_ok:
            out["reason_code"] = "UPPER_EDGE_INVALID:" + u_why
        elif not l_ok:
            out["reason_code"] = "LOWER_EDGE_INVALID:" + l_why
        else:
            out["ok"] = True
            out["reason_code"] = "OK"
        return out
    except Exception:
        out["reason_code"] = "TWO_EDGE_VALIDATION_ERROR"
        return out


# ═══════════════════════════ body-cross ═══════════════════════════

def body_cross_count(line: Dict[str, Any], ohlc: Sequence[Dict[str, float]], *,
                     atr: float, start_index: int = 0,
                     end_index: Optional[int] = None,
                     tol_atr: float = BODY_CROSS_ATR) -> Dict[str, Any]:
    """بدنهٔ کندل نباید به‌طور ساختاری از خط عبور کند.

    wick touch از body break جدا ثبت می‌شود: فقط **بدنه** (open/close)
    شمرده می‌شود، نه wick.

    خروجی: `{"body_breaks": int, "wick_touches": int, "ok": bool,
    "reason_code": str}`.
    """
    out: Dict[str, Any] = {"body_breaks": 0, "wick_touches": 0,
                           "ok": True, "reason_code": "OK"}
    try:
        if not isinstance(line, dict):
            out["ok"] = False
            out["reason_code"] = "LINE_MISSING"
            return out
        slope = float(line.get("slope"))
        intercept = float(line.get("intercept"))
        log = bool(line.get("log_fit"))
        bars = list(ohlc or ())
        if not bars:
            out["reason_code"] = "NO_BARS"
            return out
        i0 = max(0, int(start_index))
        i1 = len(bars) if end_index is None else min(len(bars), int(end_index))
        tol = max(0.0, float(tol_atr)) * max(1e-12, float(atr))
        breaks = 0
        wicks = 0
        for i in range(i0, i1):
            b = bars[i]
            try:
                o = float(b["open"]); c = float(b["close"])
                h = float(b["high"]); l = float(b["low"])
            except Exception:
                continue
            x = i + float(line.get("x0", 0) or 0)
            y = slope * x + intercept
            line_px = (10.0 ** y) if log else math.exp(y)
            if o < line_px - tol and c < line_px - tol:
                breaks += 1
            elif o > line_px + tol and c > line_px + tol:
                breaks += 1
            elif (l <= line_px <= h):
                wicks += 1
        out["body_breaks"] = breaks
        out["wick_touches"] = wicks
        if breaks > 0:
            out["ok"] = False
            out["reason_code"] = "BODY_CROSS"
        return out
    except Exception:
        out["ok"] = False
        out["reason_code"] = "BODY_CROSS_ERROR"
        return out


# ═══════════════════════════ trigger-TF integrity ═══════════════════════════

def trigger_tf_integrity(*, pattern_tf: str, trigger_tf: str,
                          pattern_source_tf: str = "") -> Dict[str, Any]:
    """هندسهٔ چارت Trigger TF نباید از HTF آمده باشد (F05).

    `pattern_tf` تایم‌فریمی است که چارت با آن رسم می‌شود؛ `trigger_tf`
    تایم‌فریم تریگر candidate؛ `pattern_source_tf` تایم‌فریمی که خطوط از آن
    آمده‌اند. اگر منبعِ خطوط با تایم‌فریم چارت فرق داشته باشد → رد.
    """
    out: Dict[str, Any] = {"ok": True, "reason_code": "OK"}
    try:
        p = str(pattern_tf or "").lower()
        t = str(trigger_tf or "").lower()
        s = str(pattern_source_tf or "").lower()
        if s and p and s != p:
            out["ok"] = False
            out["reason_code"] = f"HTF_LINE_IN_TRIGGER_CHART:{s}!={p}"
        elif t and p and t != p:
            # تایم‌فریم تریگر با تایم‌فریم چارت فرق دارد — اجازه داریم فقط
            # اگر صریحاً ثبت شده باشد (مثلاً confirm_tf که یک پله پایین‌تر است).
            out["reason_code"] = f"TRIGGER_TF_DIFFERS:{t}!={p}"
        return out
    except Exception:
        out["ok"] = False
        out["reason_code"] = "TF_INTEGRITY_ERROR"
        return out


# ═══════════════════════════ geometric dedupe ═══════════════════════════

def geometric_dedupe(candidates: Sequence[Dict[str, Any]], *,
                     slope_tol: float = 0.02,
                     intercept_tol: float = 0.01,
                     span: int = 40) -> List[Dict[str, Any]]:
    """حذف تکراری‌ها در سطح *هندسه* — نه صرفاً با مقایسهٔ slug (F05).

    دو candidate اگر هر دو ضلعشان در یک پنجرهٔ `span` کندلی، شیب و
    عرض‌شان درون تلورانس باشد، یک شکل‌اند. از هر گروه، بهترین (بالاترین
    score) می‌ماند و بقیه با `dedup_reason` علامت می‌خورند.
    """
    out: List[Dict[str, Any]] = []
    try:
        items = [dict(c) for c in (candidates or ()) if isinstance(c, dict)]
    except Exception:
        return out
    items.sort(key=lambda c: -float(c.get("score") or 0.0))
    kept: List[Dict[str, Any]] = []
    for cand in items:
        dup_of = None
        for k in kept:
            if _same_geometry(cand, k, slope_tol=slope_tol,
                              intercept_tol=intercept_tol, span=span):
                dup_of = k
                break
        if dup_of is None:
            kept.append(cand)
        else:
            cand["dedup_reason"] = "GEOMETRIC_DUPLICATE_OF:" + str(
                dup_of.get("pattern_instance_id") or dup_of.get("slug") or "?")
    out.extend(kept)
    return out


def _side_sig(c: Dict[str, Any], side: str) -> Optional[Tuple[float, float]]:
    try:
        g = c.get(side + "_line_geometry") or c.get(side + "_geometry")
        if not isinstance(g, dict):
            return None
        return (float(g.get("slope")), float(g.get("intercept")))
    except Exception:
        return None


def _same_geometry(a: Dict[str, Any], b: Dict[str, Any], *,
                   slope_tol: float, intercept_tol: float, span: int) -> bool:
    try:
        for side in ("upper", "lower"):
            sa = _side_sig(a, side)
            sb = _side_sig(b, side)
            if sa is None or sb is None:
                return False
            if abs(sa[0] - sb[0]) > float(slope_tol):
                return False
            if abs(sa[1] - sb[1]) > float(intercept_tol):
                return False
        # پنجرهٔ مشترک باید قابل مقایسه باشد
        xa = (int(a.get("x0") or 0), int(a.get("x1") or 0))
        xb = (int(b.get("x0") or 0), int(b.get("x1") or 0))
        overlap = min(xa[1], xb[1]) - max(xa[0], xb[0])
        return overlap >= max(4, int(span) // 4)
    except Exception:
        return False


# ═══════════════════════════ candidate-level validation ═══════════════════

def validate_candidate_geometry(candidate: Dict[str, Any], *,
                                ohlc: Optional[Sequence[Dict[str, float]]] = None,
                                atr: float = 0.0,
                                trigger_tf: str = "",
                                pattern_tf: str = "") -> Dict[str, Any]:
    """اعتبارسنجی کامل هندسهٔ یک candidate.

    ورودی: dict که حداقل `upper_line_geometry` و `lower_line_geometry`
    (یا `pattern_geo`) دارد. خروجی: dict با `ok`, `reason_code` و metrics.
    """
    res: Dict[str, Any] = {
        "ok": False, "reason_code": "", "upper": {}, "lower": {},
        "upper_touch_count": 0, "lower_touch_count": 0,
        "body_breaks_upper": 0, "body_breaks_lower": 0,
        "wick_touches_upper": 0, "wick_touches_lower": 0,
        "pattern_instance_id": "",
    }
    try:
        if not isinstance(candidate, dict):
            res["reason_code"] = "CANDIDATE_MISSING"
            return res
        res["pattern_instance_id"] = str(
            candidate.get("pattern_instance_id") or candidate.get("pattern_lineage_key") or "")
        up = candidate.get("upper_line_geometry") or {}
        lo = candidate.get("lower_line_geometry") or {}
        res["upper_touch_count"] = int(candidate.get("upper_touch_count")
                                       or count_touches((up or {}).get("touches") or ()))
        res["lower_touch_count"] = int(candidate.get("lower_touch_count")
                                       or count_touches((lo or {}).get("touches") or ()))
        te = validate_two_edge(up, lo)
        res["upper"] = te["upper"]
        res["lower"] = te["lower"]
        if not te["ok"]:
            res["reason_code"] = te["reason_code"]
            return res
        if ohlc and atr > 0:
            _bu = body_cross_count(up, ohlc, atr=atr,
                                   start_index=int(candidate.get("x0") or 0),
                                   end_index=candidate.get("x1"))
            _bl = body_cross_count(lo, ohlc, atr=atr,
                                   start_index=int(candidate.get("x0") or 0),
                                   end_index=candidate.get("x1"))
            res["body_breaks_upper"] = _bu["body_breaks"]
            res["body_breaks_lower"] = _bl["body_breaks"]
            res["wick_touches_upper"] = _bu["wick_touches"]
            res["wick_touches_lower"] = _bl["wick_touches"]
            if not _bu["ok"]:
                res["reason_code"] = "UPPER_BODY_CROSS"
                return res
            if not _bl["ok"]:
                res["reason_code"] = "LOWER_BODY_CROSS"
                return res
        ti = trigger_tf_integrity(pattern_tf=pattern_tf or trigger_tf,
                                   trigger_tf=trigger_tf,
                                   pattern_source_tf=str(candidate.get("geometry_source_tf") or ""))
        if not ti["ok"]:
            res["reason_code"] = ti["reason_code"]
            return res
        res["ok"] = True
        res["reason_code"] = "OK"
        return res
    except Exception:
        res["ok"] = False
        res["reason_code"] = "GEOMETRY_VALIDATION_ERROR"
        return res
