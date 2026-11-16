# مأموریت ۰۵ (الحاقیه) — Single Trendline مستقل
**تاریخ:** 2026-11-16 | **Status:** ✅ انجام شد | **وابستگی:** هیچ — مستقل از ۱۱ پترن

## ۱) خلاصه برای شما

گاهی چارت فقط یک خط روند تمیز دارد (صعودی، نزولی یا افقی) بدون پترن کامل — این را به‌عنوان ساختار مستقل تشخیص می‌دهیم، با ۲ پیوت برای کاندید و ۳ برای تایید، خط‌کشی مستقل (`MIN_DIST=5`)، بدون رد شدن بدنه از خط (`<=12%` عبور مجاز نیست)، بدون refit، بدون ابزار Long/Short، با مقیاس `ln` و جدایی اسپات/پرپ و هر تایم‌فریم.

## ۲) فایل‌ها

| فایل | سایز | نقش |
|---|---|---|
| `analysis/single_trendline.py` | 247 خط | `TrendlinePivot` (frozen) + `TrendlineSnapshot` (frozen) + `_filter_independent` + `_fit_line` (ln) + `validate_no_body_cross` + `stable_trendline_id` |
| `tests/test_single_trendline.py` | 194 خط | 30 تست (10 صعودی + 10 نزولی + 10 افقی) |

## ۳) ریاضی (برای GPT)

```python
# Pivot filter: |x_i - x_j| >= 5  (مستقل)
# Regression: ln(price) ~ x → m_ln, b_ln, RMS_NORM <= 0.35, R2 check
# Body cross: برای هر کندل بین پیوت‌ها، اگر بدنه (open/close) از خط عبور کند به‌طول >12% ارتفاع کندل → REJECT
# Stable ID: tl-{asc,desc,flat}-{sha1(market+TF+timestamps@prices)[:8]}
# Touch/Break: touch = |close - line| <= 0.8*ATR؛ break = close آن‌طرف خط + 0.5*ATR
# Engine parity: engine_hash = sha1(m_ln,b_ln,pivots) — رندر همان را exp می‌کند
# Isolation: (SPOT vs PERP) و (TF 1h vs 4h) هرگز یک trendline_id مشترک ندارند
```

## ۴) تست

```bash
PYTHONPATH=/tmp/Zaramonad1 pytest tests/test_single_trendline.py -v
# 30 passed:
# - asc: valid 2/3, duplicate reject, body_cross, touch vs break, immutable, new ID, engine parity, ln, spot/perp, TF
# - desc: 10 مشابه
# - flat: 10 مشابه
```

## ۵) آدرس دقیق برای GPT

```
Local module: /tmp/Zaramonad1/analysis/single_trendline.py — L1-247 (TrendlinePivot, Snapshot, _filter_independent, _fit_line, validate_no_body_cross, stable_trendline_id)
GitHub module: https://github.com/lesanifarzane-cmyk/Zaramonad1/blob/work/viva-final-integration-2026-11-16/analysis/single_trendline.py
Local test: /tmp/Zaramonad1/tests/test_single_trendline.py — 30 cases
GitHub test: https://github.com/lesanifarzane-cmyk/Zaramonad1/blob/work/viva-final-integration-2026-11-16/tests/test_single_trendline.py
گزارش: /tmp/Zaramonad1/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/ADDENDUM_SINGLE_TRENDLINE_2026_11_16.md
GitHub گزارش: https://github.com/lesanifarzane-cmyk/Zaramonad1/blob/work/viva-final-integration-2026-11-16/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/ADDENDUM_SINGLE_TRENDLINE_2026_11_16.md
JSON: .../ADDENDUM_SINGLE_TRENDLINE_2026_11_16.json
Spec مرجع: VIVA_11_Patterns_Mathematical_Design_v1.2.json — بخش Single Trendline
```

---
*INDEX:* `https://github.com/lesanifarzane-cmyk/Zaramonad1/tree/work/viva-final-integration-2026-11-16/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16`
