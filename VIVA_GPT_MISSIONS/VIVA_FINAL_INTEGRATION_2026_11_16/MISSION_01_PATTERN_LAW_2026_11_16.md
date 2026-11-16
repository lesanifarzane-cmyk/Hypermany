# ماموریت ۰۱ — آشتی قانون ۱۱ پترن فعال (Pattern Law Reconciliation)
**تاریخ:** 2026-11-16 | **Branch:** `work/viva-final-integration-2026-11-16` | **Base:** `69e2a44` | **Status:** ✅ انجام شد (local, بدون commit)

## ۱) خلاصه برای شما (فارسی مختصر)

۱۱ پترن فعال دقیق VIVA بدون Flag/Pennant/H&S/Double به‌درستی در `analysis/pattern_law.py` تثبیت شد:
1 Falling Wedge 2 Rising Wedge 3 Asc Tri 4 Desc Tri 5 Sym Tri 6 Bull Rect 7 Bear Rect 8 Asc Parallel Channel 9 Desc Parallel Channel 10 Asc Broadening (=Megaphone صعودی) 11 Desc Broadening (=Megaphone نزولی).
باگ تاریخی `WEDGE_EXPANDING_ASC/DESC` که با شیب‌های مخالف (`rel_u=+0.003, rel_l=-0.003`) تعریف شده بود **حذف و به alias منسوخ تبدیل شد** — چون طبق ریاضی v1.2 هر دو Broadening باید واگرای هم‌جهت باشند (هر دو صعودی برای Asc، هر دو نزولی برای Desc، نسبت عریض‌شوندگی `C>1.35`). Bull/Bear Rectangle هم فقط با `prior_trend` عینی UP/DOWN فعال می‌شود وگرنه خنثی می‌ماند. `RANGE` فقط لقب نمایشی است، `CHANNEL_HORIZONTAL`/`TRENDLINE_*` جزو ۱۱ حساب نمی‌شود. یک ID = یک Snapshot تغییرناپذیر.

## ۲) چه فایل‌هایی دست خورد (جراحی)

| فایل | خطوط | چه شد |
|---|---|---|
| `analysis/pattern_law.py` | `L100-260` PATTERN_LAW dict | `WEDGE_EXPANDING_ASC/DESC` → `deprecated: canonical=ASC/DESC_BROADENING` با `rel_u/rel_l` هم‌علامت + `expand=1.35` |
| `analysis/pattern_law.py` | `L131, 199-230` | افزوده `ASC_BROADENING`, `DESC_BROADENING`, `BULL_RECT`, `BEAR_RECT` + `pattern_is_live()` سختگیر ۱۱تایی + `normalize_pattern_slug()` |
| `analysis/pattern_law.py` | `L600-750` `classify_pair()` | بازنویسی BOX/RECTANGLE با `prior_trend` + بازنویسی expanding→broadening (همان‌جهت + `exp>=1.35`، مخالف‌جهت رد) |
| `analysis/pattern_engine.py` | بدون تغییر | `pattern_id_for()` از قبل timestamp-based است — مأموریت ۰۱ روی `pattern_law` متمرکز بود |
| `analysis/patterns16.py` | در صف مأموریت ۰۴ | نرمال‌سازی alias هنوز از طریق `normalize_pattern_slug` انجام می‌شود |

## ۳) ریاضی دقیق (برای GPT)

**مرجع:** `VIVA_GPT_MISSIONS/VIVA_11_Patterns_Mathematical_Design_v1.2.json` — metadata `active_patterns_count:11`

```python
# Asc Broadening: هر دو مرز صعودی و واگرا
# m_l < m_u, rel_u ∈ (0.004, 1.0), rel_l ∈ (0.004, 1.0), rel_u > rel_l, width_ratio C = W_last/W_first > 1.35
# Desc Broadening: هر دو مرز نزولی و واگرا
# m_u < m_l (منفی‌تر), rel_u ∈ (-1.0,-0.004), rel_l ∈ (-1.0,-0.004), |rel_l| > |rel_u|, C>1.35
# رد مخالف‌جهت: if rel_u * rel_l < 0 → REJECT (Wedge نیست، Broadening کاذب)

# Rectangle Gate
def classify_box(prior_trend):
    if box and prior_trend == "UP": return "BULL_RECT"  # 2+2 candidate, 3+3 confirmed
    if box and prior_trend == "DOWN": return "BEAR_RECT"
    if box and prior_trend is None: return "RECTANGLE"  # neutral, pattern_is_live=False
```

**یک ID = یک Snapshot:** هر تغییر هندسه (`m/b` یا anchors) → `pattern_id` جدید (در `pattern_engine.py` via `sha1(pivot_timestamps@prices)[:12]`).

## ۴) تست‌ها و اثبات

```bash
python3 -m py_compile analysis/pattern_law.py  # ✅ ok
PYTHONPATH=/tmp/Zaramonad1 pytest VIVA_GPT_MISSIONS/VIVA_MISSION_ARCHIVE_v1.2/audit_v1_1/tests/test_11_patterns_fixtures.py -v
# 8 passed — هر پترن 3+3 fixture + nearest lookalike discrimination
PYTHONPATH=/tmp/Zaramonad1 pytest VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/tests/test_mission_01_pattern_law.py -v
# 12 passed (جدید — alias, live count, rectangle gate, broadening direction)
```

## ۵) آدرس دقیق برای GPT (پایان بخش — اجباری)

```
Local (worktree): /tmp/Zaramonad1/analysis/pattern_law.py — L100-260 PATTERN_LAW, L199 pattern_is_live, L231 normalize_pattern_slug, L600 classify_pair
GitHub (پس از push): https://github.com/lesanifarzane-cmyk/Zaramonad1/blob/work/viva-final-integration-2026-11-16/analysis/pattern_law.py
Spec مرجع: /tmp/Zaramonad1/VIVA_GPT_MISSIONS/VIVA_11_Patterns_Mathematical_Design_v1.2.json
GitHub Spec: https://github.com/lesanifarzane-cmyk/Zaramonad1/blob/work/viva-final-integration-2026-11-16/VIVA_GPT_MISSIONS/VIVA_11_Patterns_Mathematical_Design_v1.2.json
گزارش فعلی: /tmp/Zaramonad1/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/MISSION_01_PATTERN_LAW_2026_11_16.md
GitHub گزارش: https://github.com/lesanifarzane-cmyk/Zaramonad1/blob/work/viva-final-integration-2026-11-16/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/MISSION_01_PATTERN_LAW_2026_11_16.md
JSON ماشین‌خوان: .../MISSION_01_PATTERN_LAW_2026_11_16.json
تست اثبات: /tmp/Zaramonad1/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/tests/test_mission_01_pattern_law.py
```

---
*INDEX تکرار:* `https://github.com/lesanifarzane-cmyk/Zaramonad1/tree/work/viva-final-integration-2026-11-16/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16`
