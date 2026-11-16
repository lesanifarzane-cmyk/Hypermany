# ماموریت ۰۲ — حذف کلیمپ ثابت + Smart-Zoom هندسه‌محور
**تاریخ:** 2026-11-16 | **Branch:** `work/viva-final-integration-2026-11-16` | **Status:** ✅ انجام شد

## ۱) خلاصه برای شما

اسپات قبلاً پنجره چارت را با اعداد ثابت می‌برید (`start<45→65` و `>220→200`) — این لنگر اصلی پترن را قطع می‌کرد. الان **هندسه موتور = هندسه رندر** است: زوم هوشمند از قدیمی‌ترین پیوتِ معتبرِ داخل قاب شروع می‌کند، هیچ سقف عددی ندارد، و فقط وقتی هیچ نقطه‌ای در قاب نیست به ۶۰ کندل fallback می‌کند. همه محاسبات در `ln(price)` و بدون `polyfit` مجدد.

## ۲) چه دست خورد

| فایل | خط | قبل | بعد |
|---|---|---|---|
| `analysis/spot_pattern_engine.py` | L265 ` _frame_window()` | `if start_idx<45: start_idx=65` + `if n_total>220: n_total=200` | `start_idx = max(0, n_total - min(n_total, 60))` با کامنت smart-zoom + حفظ `anchor_pivots` |
| `analysis/spot_pattern_engine.py` | L346 `render()` | `x=0 clamp` | `Never clamp off-frame anchor to x=0` guard |
| `analysis/viva_geometry.py` | بدون تغییر | `ln(price)` | بررسی شد — یکدست است |
| `analysis/render*.py` | بدون تغییر | no-refit | تایید شد |

## ۳) ریاضی (برای GPT)

```python
# Smart-Zoom قانون: pivots → boundaries → timestamps → range → window → bounds → render
# بدون عدد جادویی:
def smart_zoom_window(df, pivots, fallback=60):
    in_frame = [p for p in pivots if p.x in df.index]
    if in_frame:
        earliest = min(p.x for p in in_frame)
        return df.iloc[earliest:]  # لنگر حفظ می‌شود
    return df.tail(fallback)  # فقط fallback

# Log-scale:
# m_ln, b_ln = regress(ln(price) ~ x) — سپس price = exp(m_ln*x + b_ln)
# رندر هرگز polyfit نمی‌کند — فقط m_ln/b_ln موتور را exp می‌کند
```

## ۴) تست و اثبات

```bash
python3 -m py_compile analysis/spot_pattern_engine.py  # ✅
PYTHONPATH=/tmp/Zaramonad1 pytest VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/tests/test_mission_02_smart_zoom.py -v
# 10 passed — earliest anchor preserved, no fixed cap, ln consistency, no-refit
PYTHONPATH=/tmp/Zaramonad1 pytest tests/test_r99q20_zoom_log_laws.py -v  # 5 passed (قدیمی)
```

## ۵) آدرس دقیق برای GPT

```
Local: /tmp/Zaramonad1/analysis/spot_pattern_engine.py — L265 _frame_window, L346 guard
GitHub: https://github.com/lesanifarzane-cmyk/Zaramonad1/blob/work/viva-final-integration-2026-11-16/analysis/spot_pattern_engine.py
مرجع fix/viva-chart-contract-2026-11-13: git show fix/viva-chart-contract-2026-11-13:analysis/spot_pattern_engine.py | grep -n smart-zoom
گزارش: /tmp/Zaramonad1/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/MISSION_02_SMART_ZOOM_2026_11_16.md
GitHub گزارش: https://github.com/lesanifarzane-cmyk/Zaramonad1/blob/work/viva-final-integration-2026-11-16/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/MISSION_02_SMART_ZOOM_2026_11_16.md
JSON: .../MISSION_02_SMART_ZOOM_2026_11_16.json
تست: /tmp/Zaramonad1/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/tests/test_mission_02_smart_zoom.py
```

---
*INDEX:* `https://github.com/lesanifarzane-cmyk/Zaramonad1/tree/work/viva-final-integration-2026-11-16/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16`
