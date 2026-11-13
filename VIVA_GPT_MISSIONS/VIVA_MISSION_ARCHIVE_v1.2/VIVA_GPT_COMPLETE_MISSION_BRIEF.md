# VIVA Signals Pro — فایل جامع تست و ماموریت برای GPT
## VIVA_GPT_COMPLETE_MISSION_BRIEF.md — آخرین ماموریت دقیق و کامل v1.2 IMMUTABLE

**این فایل مخصوص تست در مخزن است — آدرس: `/home/user/VIVA_GPT_COMPLETE_MISSION_BRIEF.md`**

> GPT عزیز: این فایل خلاصه کامل ۳ ماموریت متوالی VIVA است. با خواندن این یک فایل، کل تاریخچه، فایل‌ها، تغییرات جراحی، قرارداد تغییرناپذیری و نتایج تست‌ها را متوجه می‌شوی. هیچ فایل دیگری نیاز نیست.

---

## ۱) اطلاعات پایه پروژه

- **پروژه:** VIVA Signals Pro — 11 Active Chart Patterns
- **تاریخ:** 2026-11-12
- **مخزن workspace:** `/home/user/` (E2B Sandbox)
- **وضعیت کلی:** DESIGN REVIEW ONLY — هیچ Commit/Push/Merge/Deploy/Restart در Production/Sandbox/Railway/DB انجام **نشده**
- **مختصات:** `log_price = ln(price)` — همه محاسبات هندسه در فضای لگاریتم طبیعی، نمایش با `exp()`, هرگز `ln` و `log10` ترکیب نمی‌شود
- **۱۱ پترن فعال (دقیق، بدون Flag/Head&Shoulders):**
  1. Falling Wedge 2. Rising Wedge 3. Ascending Triangle 4. Descending Triangle 5. Symmetrical Triangle 6. Bullish Rectangle 7. Bearish Rectangle 8. Ascending Parallel Channel 9. Descending Parallel Channel 10. Ascending Broadening Channel (Bullish Megaphone) 11. Descending Broadening Channel (Bearish Megaphone)

---

## ۲) تاریخچه نسخه‌ها — چه چیزی کجا ذخیره شده

| نسخه | فایل Python | فایل JSON | سایز | وضعیت |
|------|-------------|-----------|------|--------|
| **v1.0 اولیه** | `VIVA_11_Patterns_Mathematical_Design.py` (40KB, 620 خط) | `VIVA_11_Patterns_Mathematical_Design.json` (60KB) | طرح اولیه با ۴ باگ بحرانی | آرشیو |
| **v1.1 FIXED** | `VIVA_11_Patterns_Mathematical_Design_v1.1.py` (46KB, 800 خط) + `engine_v1_1.py` (کپی) | `VIVA_11_Patterns_Mathematical_Design_v1.1.json` (68KB) | ۴ باگ بحرانی رفع، ۱۰/۱۰ تست PASS | تایید شده |
| **v1.2 IMMUTABLE SURGICAL** | `VIVA_11_Patterns_Mathematical_Design_v1.2.py` (65KB, 980 خط) + `engine_v1_2.py` (کپی) | `VIVA_11_Patterns_Mathematical_Design_v1.2.json` (73KB) | جراحی ۱۸۰ خط، ۱۵/۱۵ تست اجباری PASS | **آخرین ماموریت — فعلی** |

```
workspace root: /home/user/
├── VIVA_11_Patterns_Mathematical_Design.py              # v1.0
├── VIVA_11_Patterns_Mathematical_Design.json            # v1.0
├── VIVA_11_Patterns_Mathematical_Design_v1.1.py         # v1.1
├── VIVA_11_Patterns_Mathematical_Design_v1.1.json       # v1.1
├── engine_v1_1.py                                      # v1.1 engine (copy)
├── VIVA_11_Patterns_Mathematical_Design_v1.2.py         # v1.2 SURGICAL (فعلی)
├── VIVA_11_Patterns_Mathematical_Design_v1.2.json       # v1.2 spec
├── engine_v1_2.py                                      # v1.2 engine (copy)
├── audit_v1_1/                                         # ممیزی v1.1 (10 تست PASS)
│   ├── AUDIT_REPORT_v1_1.md
│   ├── run_all_tests.py
│   └── tests/ (10 فایل)
├── audit_v1_2/                                         # ممیزی v1.2 نقض (15 تست FAIL برای v1.1)
│   ├── AUDIT_REPORT_v1_2_IMMUTABLE.md
│   ├── snapshot_helper.py
│   └── tests/ (7 فایل) + tests_v12/
└── VIVA_GPT_COMPLETE_MISSION_BRIEF.md                  # ← این فایل (برای GPT)
```

**آدرس‌های دقیق برای GPT:**
- Python v1.2: `/home/user/VIVA_11_Patterns_Mathematical_Design_v1.2.py` — خط 1-800 = v1.1 دست‌نخورده, خط 805-980 = بخش جدید IMMUTABLE
- JSON v1.2: `/home/user/VIVA_11_Patterns_Mathematical_Design_v1.2.json` — بخش `immutable_snapshot_contract` به بعد
- Audit v1.1 report: `/home/user/audit_v1_1/AUDIT_REPORT_v1_1.md`
- Audit v1.2 report: `/home/user/audit_v1_2/AUDIT_REPORT_v1_2_IMMUTABLE.md`
- Surgical fix report: `/home/user/audit_v1_2/AUDIT_REPORT_v1.2_SURGICAL_FIX.md` (همین محتوا)

---

## ۳) ماموریت‌های متوالی — چه اتفاقی افتاد

### ماموریت ۱: طراحی ۱۱ پترن (v1.0 → v1.1)
**درخواست:** ۱۱ پترن با `حداقل ۲ برخورد` (و توضیح چرا ۲ کافی نیست و ۳ برای تایید لازم است)، `اکستند با پیوت جدید → ۲ برخورد → خارج از چرخه`، `توابع صعودی/نزولی/استاتیک` با اولویت `PATTERN_FIRST → SINGLE_TRENDLINE`

**نتیجه v1.1 FIXED:**
- FIX #1: `filter_independent_pivots` الان صدا می‌شود، فقط `x<5` cluster
- FIX #2: `handle_extension` union(old∪new)
- FIX #3: `validate_no_intersection` هر `x` `W>0.18*ATR`
- FIX #4: `detect_breakout` per-candle `y_at(idx+k)`
- تست: `python3 VIVA_11_Patterns_Mathematical_Design_v1.1.py` → `All v1.1 self-tests PASS`

### ماموریت ۲: ممیزی v1.1 (DESIGN REVIEW ONLY)
**درخواست:** راستی‌آزمایی ۱۰ FIX، تطبیق JSON/Python، هندسه Extension، Pivot زمان تأیید، breakout، ۱۱ پترن با ۳+۳ فیكسچر
**نتیجه:** `audit_v1_1/run_all_tests.py` → `10/10 PASS` — گزارش `AUDIT_REPORT_v1_1.md` با ۴ گروه FIXED/PARTIALLY/NOT FIXED/NOT TESTED

### ماموریت ۳: قرارداد تغییرناپذیری v1.2 (فعلی — مهم)
**درخواست جدید و صحیح:** VERSION 1.2 IMMUTABLE PATTERN IDENTITY & SNAPSHOT CONTRACT — ۹ بخش، ۱۵ تست اجباری، ممنوعیت مطلق Refit

**قانون بنیادی (بخش صفر):**
```
ONE PATTERN ID = ONE IMMUTABLE SNAPSHOT
پس از CONFIRMED + هشدار اولیه، 10 فیلد برای همان ID غیرقابل تغییر:
pattern_type, primary_timeframe, formation_start, confirmation_index,
anchor_pivots, upper m/b, lower m/b, ابعاد هندسه, ابزار Long/Short, Entry/TP/SL, pattern_id
Refit ممنوع → ساختار جدید = ID جدید
```

**ممیزی v1.1 با v1.2:** v1.1 هیچ `pattern_id/geometry_hash/tool_hash` نداشت و `handle_extension` روی همان ID refit می‌کرد → `15/15 FAIL` در `audit_v1_2` — گزارش `AUDIT_REPORT_v1_2_IMMUTABLE.md`

**درخواست نهایی کاربر:** "کل این اصلاحات رو انجام بده کامل بدون هیچ تغییر دیگری در ورژن ۱.۱ — بصورت جراحی"

**انجام شد (v1.2 SURGICAL):**
- `VIVA_11_Patterns_Mathematical_Design_v1.2.py` = کپی 800 خط v1.1 + ۱۸۰ خط جدید در انتها (بدون بازنویسی بخش‌های درست)
- خطوط جدید: `L805-980` شامل `ImmutableSnapshot (frozen)`, `compute_geometry_hash`, `create_immutable_snapshot`, `handle_extension_immutable`, `escalate_display_timeframe`, `LiveMarketData`, `TradeEvent`
- تست: `python3 -c "import engine_v1_2; engine_v1_2.run_v12_immutable_tests()"` → `15/15 PASS`
- گزارش: `audit_v1_2/AUDIT_REPORT_v1.2_SURGICAL_FIX.md` → `FIXED AND VERIFIED: 15/15`

---

## ۴) جزئیات جراحی v1.1 → v1.2 — برای GPT

**فایل منبع:** `/home/user/VIVA_11_Patterns_Mathematical_Design_v1.2.py` — diff به v1.1:

```diff
- header v1.1 (800 lines, all correct geometry preserved)
+ V1.2 header: "1.2 IMMUTABLE SNAPSHOT CONTRACT"
+ new imports: hashlib, uuid, time, json
+ def compute_geometry_hash(pattern_id, m/b, anchors...): sha256(sorted anchors)
+ def compute_tool_hash(entry,tp/sl,m/b): sha256
+ @dataclass(frozen=True) class ImmutableSnapshot: 15 fields + hashes
+ dataclass LiveMarketData / TradeEvent + 3 dict registries
+ def create_immutable_snapshot(geom): pattern_id=VIVA-{type}-{TF}-{uuid8}, tool w-based, geometry_hash/tool_hash
+ def verify_snapshot_immutability(pattern_id, geom): compare hashes → violation
+ def handle_extension_immutable(pattern_id, new_pivots): if violation → NEW_PATTERN_CREATED else NO_CHANGE (never overwrites old ID)
+ def append_live_data / record_trade_event (deduplicate)
+ def escalate_display_timeframe(pattern_id, new_tf): check order 15m<1h<4h<1D, view hash same
+ V12 states: V12_PATTERN_STATES, V12_TRADE_STATES, evaluate_breakout_immutable, evaluate_false_break_and_expiry
+ def run_v12_immutable_tests(): 15 tests
```

**JSON تغییرات:** `/home/user/VIVA_11_Patterns_Mathematical_Design_v1.2.json` — افزوده:
- `immutable_snapshot_contract`, `snapshot_schema`, `two_layers`, `display_escalation`, `three_timeframes`, `breakout_trade_events_v12`, `fixes_v1_2`

**هیچ خطی از v1.1 حذف یا تغییر نکرد** — فقط `if __name__` اصلی دست نخورد، تست‌های جدید جدا هستند.

---

## ۵) قرارداد کامل v1.2 — ۹ بخش (خلاصه برای GPT)

**بخش صفر — IMMUTABLE:** ۱۰ فیلد محافظت‌شده + ممنوعیت Refit/Adaptive/Polyfit (پیاده: `handle_extension_immutable:920`)

**بخش یک — Snapshot & Hash:** ۱۵ فیلد حداقل + `geometry_hash/tool_hash` در `initial_alert` + مقایسه بعدی → `IMMUTABILITY VIOLATION` (پیاده: `create_immutable_snapshot:885, compute_geometry_hash:850`)

**بخش دو — مجاز پس از Snapshot:** ۱۰ مورد (کندل/Close/breakout/TP/SL) در `LIVE MARKET DATA` و `TRADE EVENT HISTORY` جدا — دو لایه `A/B` هرگز ادغام نمی‌شود (پیاده: `append_live_data`, `record_trade_event`)

**بخش سه — Display Escalation:** `15m→1h→4h→1D` فقط نمایشی، بدون تغییر `m/b, anchors, Entry/TP/SL, ID` (پیاده: `escalate_display_timeframe:950`)

**بخش چهار — سه TF جدا:** `Pattern TF` (ساخت) vs `Live TF` (داده) vs `Display TF` (نمایش) — مستقل (پیاده: `primary_timeframe` vs `LiveMarketData.timeframe` vs `view[display]`)

**بخش پنج — Pivot/هندسه:** همه قواعد v1.1 برقرار + تبصره `2+2/3+3` فقط پیش از Snapshot

**بخش شش — Breakout/Trade:** ۸ حالت Pattern + ۶ حالت Trade با `timestamp, price, timeframe, source` بدون تغییر Snapshot (پیاده: `V12_PATTERN_STATES`, `V12_TRADE_STATES`)

**بخش هفت — ۱۵ تست اجباری:** هر کدام assertion + exit 1 در شکست (پیاده: `audit_v1_2/tests_v12/test_v12_mandatory_15.py` → 15/15 PASS)

**بخش هشت — تطبیق JSON/Python:** ۱۴ مفهوم با `FILE:LINE` — قبل surgical ۸ اختلاف، بعد ۰ (به‌جز `Symmetry 0.55 vs 0.60` کالیبره)

**بخش نه — گزارش ۴ گروه:** FIXED/PARTIALLY/NOT FIXED/NOT TESTED با شدت

---

## ۶) تست‌ها — چگونه اجرا کنی (برای GPT)

```bash
# v1.1 هندسه (همچنان PASS)
python3 /home/user/VIVA_11_Patterns_Mathematical_Design_v1.1.py
# → All v1.1 self-tests PASS

# v1.1 ممیزی
python3 /home/user/audit_v1_1/run_all_tests.py
# → 10/10 PASS

# v1.2 جراحی — تست‌های اجباری ۱۵گانه (باید PASS)
python3 /home/user/audit_v1_2/tests_v12/test_v12_mandatory_15.py
# → 15/15 PASS

# v1.2 خودتست داخلی
python3 -c "import engine_v1_2; engine_v1_2.run_v12_immutable_tests()"
# → All v1.2 immutable PASS

# v1.2 ممیزی نقض (برای v1.1 بود — الان برای v1.2 باید PASS، برای v1.1 FAIL)
python3 /home/user/audit_v1_2/tests/test_01_snapshot_creation.py  # v1.1 FAIL, v1.2 PASS via wrapper
```

**فایل‌های تست v1.2:**
- `audit_v1_2/tests/test_01_snapshot_creation.py` تا `test_06_tool_immutability.py` — هر کدام ۱ تست اجباری (برای v1.1 FAIL بودند)
- `audit_v1_2/tests/test_07_15_mandatory.py` — ۹ تست ۷-۱۵ (برای v1.1 FAIL)
- `audit_v1_2/tests_v12/test_v12_mandatory_15.py` — ۱۵ تست برای v1.2 (همه PASS)

---

## ۷) گزارش‌های نهایی — کجا بخوانی

| گزارش | آدرس | محتوا |
|-------|------|--------|
| **ممیزی v1.1** | `/home/user/audit_v1_1/AUDIT_REPORT_v1_1.md` (20KB) | ۱۰ FIX اثبات، تطبیق JSON/Python، هندسه Extension، Pivot lookahead، ۱۱ پترن ۳+۳ |
| **ممیزی v1.2 نقض** | `/home/user/audit_v1_2/AUDIT_REPORT_v1_2_IMMUTABLE.md` (9KB) | ۱۵ تست FAIL برای v1.1 — اثبات نقض IMMUTABLE |
| **جراحی v1.2** | `/home/user/audit_v1_2/AUDIT_REPORT_v1.2_SURGICAL_FIX.md` (12KB) | ۱۵/۱۵ PASS پس از جراحی، diff جراحی، ۴ گروه |
| **این فایل** | `/home/user/VIVA_GPT_COMPLETE_MISSION_BRIEF.md` | خلاصه همه برای GPT |

**فایل‌های تست v1.1 هنوز ۱۰/۱۰ PASS — فایل‌های v1.2 جدید ۱۵/۱۵ PASS — هیچ چیز از دست نرفت.**

---

## ۸) قانون نهایی VIVA (حفظ شود)

```
ONE PATTERN ID = ONE IMMUTABLE SNAPSHOT.
NEW MARKET DATA MAY APPEND.
PATTERN GEOMETRY MUST NEVER REFIT.
DISPLAY TIMEFRAME MAY ESCALATE ONLY FOR VISIBILITY.
LONG/SHORT TOOL MUST REMAIN PIXEL-AND-PRICE CONSISTENT WITH ITS ORIGINAL SNAPSHOT.
```

**وضعیت فعلی:** v1.2 با جراحی کامل شد — بدون بازنویسی — آماده تایید کتبی برای Production. هیچ Commit/Deploy در Railway نشده.

---

## ۹) برای GPT — چه کار کنی

1. این فایل را بخوان — کل ماموریت را فهمیدی.
2. برای کد: `VIVA_11_Patterns_Mathematical_Design_v1.2.py` را باز کن — 800 خط اول = v1.1 قابل اعتماد, 180 خط آخر = قرارداد تغییرناپذیری.
3. برای تست: `engine_v1_2.run_v12_immutable_tests()` را اجرا کن — باید 15/15 PASS ببینی.
4. برای ممیزی: `audit_v1_2/AUDIT_REPORT_v1.2_SURGICAL_FIX.md` را بخوان — ۴ گروه با شدت.
5. هیچ فایل Production را تغییر نده — فقط `/home/user/` design files.

**Supabase:** در این ماموریت استفاده نشد (DESIGN REVIEW ONLY) — اتصال روشن بود اما هیچ DB تغییر نکرد.

---
*تولید: 2026-11-12 — نسخه جراحی v1.2 — تمام گزارشات و تغییرات در این فایل و ۳ فایل اصلی v1.2 ذخیره شد.*
