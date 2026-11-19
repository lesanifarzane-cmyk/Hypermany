"""Canonical pattern library — every shape carries its OWN name, bias, rule and
drawing geometry (Viva 09-21/22: «هر الگویی اسم داره، قوانین خودش رو داره و
باید دقیقاً شکل خودش در چارت رسم بشه … دقیقا مثل چارتهای کریپتوکاو»).

One place defines the vocabulary so the detector, the confirmation engine, the
message text and the chart renderer can never disagree about what a shape is
called or which way it leans:

    pattern_type            canonical slug (WEDGE_FALLING …)
    pattern_fa              Persian name
    pattern_bias            BULL / BEAR / NEUTRAL (Edwards & Magee / Brooks)
    pattern_shape           how the geometry must be DRAWN:
                              "converging" — two sides meeting (wedge/triangle)
                              "parallel"   — channel/flag, constant width
                              "box"        — rectangle / range
                              "single"     — one trendline only
    pattern_rule_fa         the rule in one Persian line (what breaks it)
    break_edge / confirm    which edge confirms which direction
    measured_target()       the measured move of the shape (CryptoCove style)

Nothing here decides a trade; it only names and draws what the validated
geometry actually is.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

PATTERN_LIBRARY: Dict[str, Dict] = {
    "WEDGE_FALLING": {
        "fa": "گوه نزولی (فالینگ‌وج)", "bias": "BULL", "shape": "converging",
        "rule_fa": "دو ضلع همگرا با شیب نزولی؛ شکست و کلوز بالای ضلع بالا = برگشت صعودی، شکست زیر ضلع پایین = ادامهٔ نزولی (BREAKDOWN).",
    },
    "WEDGE_RISING": {
        "fa": "گوه صعودی (رایزینگ‌وج)", "bias": "BEAR", "shape": "converging",
        "rule_fa": "دو ضلع همگرا با شیب صعودی که قیمت از پایین وارد آن شده؛ شکست و کلوز زیر ضلع پایین = برگشت نزولی، شکست بالای ضلع بالا = ادامهٔ صعودی (BREAKOUT_UP).",
    },
    "TRIANGLE_ASCENDING": {
        "fa": "مثلث صعودی", "bias": "BULL", "shape": "converging",
        "rule_fa": "ضلع بالا افقی (مقاومت) و ضلع پایین صعودی؛ کلوز بالای ضلع افقی = تأیید صعودی.",
    },
    "TRIANGLE_DESCENDING": {
        "fa": "مثلث نزولی", "bias": "BEAR", "shape": "converging",
        "rule_fa": "ضلع پایین افقی (حمایت) و ضلع بالا نزولی؛ کلوز زیر ضلع افقی = تأیید نزولی.",
    },
    "TRIANGLE_SYMMETRICAL": {
        "fa": "مثلث متقارن", "bias": "NEUTRAL", "shape": "converging",
        "rule_fa": "دو ضلع همگرای متقارن؛ جهت با همان ضلعی که اول شکسته و کلوز می‌شود تعیین می‌شود — نه با پیش‌بینی.",
    },
    "TRIANGLE": {
        "fa": "مثلث", "bias": "NEUTRAL", "shape": "converging",
        "rule_fa": "هندسهٔ همگرا بدون تقارن کامل؛ جهت = جهت ضلع شکسته‌شده با کلوز.",
    },
    "BROADENING_ASCENDING": {
        "fa": "کانال واگرای صعودی", "bias": "BULL", "shape": "diverging",
        "rule_fa": "دو مرز صعودی با عرض افزایشی؛ جهت واقعی فقط با ضلع شکسته‌شده تعیین می‌شود.",
    },
    "BROADENING_DESCENDING": {
        "fa": "کانال واگرای نزولی", "bias": "BEAR", "shape": "diverging",
        "rule_fa": "دو مرز نزولی با عرض افزایشی؛ جهت واقعی فقط با ضلع شکسته‌شده تعیین می‌شود.",
    },
    "BROADENING": {
        "fa": "مگافون قدیمی", "bias": "NEUTRAL", "shape": "legacy",
        "rule_fa": "برچسب تاریخی؛ برای هندسهٔ جدید منتشر نمی‌شود.",
    },
    "CHANNEL_ASCENDING": {
        "fa": "کانال صعودی", "bias": "BULL", "shape": "parallel",
        "rule_fa": "دو ضلع موازی صعودی؛ کلوز بالای سقف کانال = ادامهٔ صعودی، کلوز زیر کف = شکست کانال.",
    },
    "CHANNEL_DESCENDING": {
        "fa": "کانال نزولی", "bias": "BEAR", "shape": "parallel",
        "rule_fa": "دو ضلع موازی نزولی؛ کلوز زیر کف کانال = ادامهٔ نزولی، کلوز بالای سقف = شکست کانال.",
    },
    "CHANNEL_FLAT": {
        "fa": "کانال افقی", "bias": "NEUTRAL", "shape": "parallel",
        "rule_fa": "کانال افقی: معامله فقط از لبه‌ها با کلوز بیرونِ لبه.",
    },
    "CHANNEL": {
        "fa": "کانال", "bias": "NEUTRAL", "shape": "parallel",
        "rule_fa": "دو ضلع موازی؛ جهت = جهت ضلع شکسته‌شده با کلوز.",
    },
    "FLAG_BULL": {
        "fa": "پرچم صعودی", "bias": "BULL", "shape": "parallel",
        "rule_fa": "پرچم کوچک نزولیِ موازی پس از یک پایهٔ صعودی؛ کلوز بالای پرچم = ادامهٔ صعودی.",
    },
    "FLAG_BEAR": {
        "fa": "پرچم نزولی", "bias": "BEAR", "shape": "parallel",
        "rule_fa": "پرچم کوچک صعودیِ موازی پس از یک پایهٔ نزولی؛ کلوز زیر پرچم = ادامهٔ نزولی.",
    },
    "RECTANGLE_BULLISH": {
        "fa": "مستطیل صعودی", "bias": "BULL", "shape": "box",
        "rule_fa": "دو مرز افقی ۳+۳ پس از روند صعودی؛ جهت واقعی با ضلع شکسته تعیین می‌شود.",
    },
    "RECTANGLE_BEARISH": {
        "fa": "مستطیل نزولی", "bias": "BEAR", "shape": "box",
        "rule_fa": "دو مرز افقی ۳+۳ پس از روند نزولی؛ جهت واقعی با ضلع شکسته تعیین می‌شود.",
    },
    "RECTANGLE": {
        "fa": "مستطیل قدیمی", "bias": "NEUTRAL", "shape": "legacy",
        "rule_fa": "برچسب تاریخی بدون کانتکست روند؛ برای هندسهٔ جدید منتشر نمی‌شود.",
    },
    "RANGE": {
        "fa": "رنج", "bias": "NEUTRAL", "shape": "box",
        "rule_fa": "بازهٔ افقی؛ معامله از لبه‌ها با کلوز.",
    },
    "DYNAMIC_ASCENDING": {
        "fa": "خط روند صعودی", "bias": "NEUTRAL", "shape": "single",
        "rule_fa": "دو برخورد مستقل کاندید؛ سه برخورد مستقل خط نهایی است.",
    },
    "DYNAMIC_DESCENDING": {
        "fa": "خط روند نزولی", "bias": "NEUTRAL", "shape": "single",
        "rule_fa": "دو برخورد مستقل کاندید؛ سه برخورد مستقل خط نهایی است.",
    },
    "STATIC_HORIZONTAL": {
        "fa": "خط افقی حمایت/مقاومت", "bias": "NEUTRAL", "shape": "single",
        "rule_fa": "دو برخورد مستقل کاندید؛ سه برخورد مستقل خط نهایی است.",
    },
    "TRENDLINE": {
        "fa": "خط روند قدیمی", "bias": "NEUTRAL", "shape": "legacy",
        "rule_fa": "فقط برای نمایش رکورد تاریخی.",
    },
    "HORIZONTAL_SR": {
        "fa": "سطح افقی قدیمی", "bias": "NEUTRAL", "shape": "legacy",
        "rule_fa": "فقط برای نمایش رکورد تاریخی.",
    },
    "NONE": {
        "fa": "—", "bias": "NEUTRAL", "shape": "single", "rule_fa": "هندسهٔ معتبری شناسایی نشد.",
    },
}


def pattern_info(kind: str) -> Dict:
    """Name / bias / shape / rule for a slug — unknown slugs degrade to NONE.

    r61: the patterns16 library (his 16-pattern poster law, E&M/Bulkowski
    rules + entry side) is the SOURCE OF TRUTH; this older dict only fills
    slugs the new law does not define."""
    k = str(kind or "").upper()
    info = PATTERN_LIBRARY.get(k)
    if info is not None:
        return dict(info, key=k)
    # Read-only compatibility for historical snapshots; new detection never
    # calls the retired patterns16 classifiers.
    try:
        from analysis.patterns16 import info16
        legacy = info16(k)
        if legacy.get("key") != "NONE":
            return legacy
    except Exception:
        pass
    return dict(PATTERN_LIBRARY["NONE"], key="NONE")


def pattern_fa(kind: str) -> str:
    return pattern_info(kind)["fa"]


def pattern_bias(kind: str) -> str:
    return pattern_info(kind)["bias"]


def pattern_shape(kind: str) -> str:
    return pattern_info(kind)["shape"]


def classify(upper, lower, n: int, atr: float = 0.0,
             width_history: Optional[Tuple[float, float]] = None) -> str:
    """Compatibility adapter to the sole canonical evidence classifier.

    ``atr`` and ``width_history`` remain in the public signature for old
    callers, but they cannot create an alternate classification route.
    """
    _ = atr, width_history
    try:
        from analysis.pattern_law import pair_metrics, classify_pair
        return classify_pair(pair_metrics(upper, lower, int(n)), {})
    except Exception:
        return "NONE"

def measured_target(kind: str, price: float, upper=None, lower=None,
                    n: int = 0, direction: str = "LONG") -> float:
    """The shape's own measured move (height projected from the live price)."""
    try:
        height = 0.0
        if upper is not None and lower is not None:
            height = abs(float(upper.price_at(n)) - float(lower.price_at(n)))
        if height <= 0:
            return float(price)
        return float(price) + height if str(direction).upper() == "LONG" else float(price) - height
    except Exception:
        return float(price)


def state_label(kind: str, break_direction: str = "") -> str:
    """«الگوی صعودی که به پایین شکسته» is not a bullish reversal — it is a
    BREAKDOWN of that pattern and must say so (Viva 09-21 rule)."""
    k = str(kind or "").upper() or "NONE"
    b = str(break_direction or "").upper()
    if not b:
        return k
    bias = pattern_bias(k)
    if b == "DOWN" and bias == "BULL":
        return f"{k} · BREAKDOWN"
    if b == "UP" and bias == "BEAR":
        return f"{k} · BREAKOUT_UP"
    return k


def describe_fa(kind: str, break_direction: str = "") -> str:
    """One message-ready Persian line: name + the rule it obeys."""
    info = pattern_info(kind)
    _state = state_label(kind, break_direction)
    if _state != info["key"]:
        return f"{info['fa']} — {info['rule_fa']} (وضعیت فعلی: {_state})"
    return f"{info['fa']} — {info['rule_fa']}"
