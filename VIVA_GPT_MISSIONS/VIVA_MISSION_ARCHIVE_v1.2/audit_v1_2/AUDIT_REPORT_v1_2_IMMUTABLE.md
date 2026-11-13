# ممیزی تکمیلی VIVA Signals Pro — VERSION 1.2 IMMUTABLE PATTERN IDENTITY & SNAPSHOT CONTRACT

**تاریخ:** 2026-11-12  
**مبنای ممیزی:** طراحی v1.1 آرنا (`VIVA_11_Patterns_Mathematical_Design_v1_1.py` / `engine_v1_1.py` + `VIVA_11_Patterns_Mathematical_Design_v1_1.json`)  
**وضعیت:** DESIGN REVIEW ONLY — هیچ Commit/Push/Merge/Deploy/Restart یا تغییر در Production/Sandbox/Railway/DB یا فایل‌های محافظت‌شده انجام نشد  
**مجری:** تست‌های مستقل در `audit_v1_2/tests/` با helper `snapshot_helper.py` (پیاده‌سازی مرجع Snapshot بدون دستکاری انجین)

---

## بخش صفر: قانون بنیادی غیرقابل مذاکره — IMMUTABLE PATTERN IDENTITY

**قانون:** `ONE PATTERN ID = ONE IMMUTABLE SNAPSHOT`

> هر پترن پس از `CONFIRMED` + صدور هشدار اولیه (`initial_alert_timestamp`) به Snapshot تغییرناپذیر تبدیل می‌شود. از آن لحظه ۱۰ فیلد زیر برای همان `pattern_id` مطلقاً غیرقابل تغییر است:

1. `pattern_type` 2. `primary_timeframe` 3. `formation_start/confirmation_index` 4. `anchor_pivots` 5. `upper_line m/b` 6. `lower_line m/b` 7. ابعاد هندسه 8. مختصات ابزار Long/Short 9. `Entry/TP/SL` 10. `pattern_id` خود

**ممنوعیت Refit:** هرگونه `handle_extension` که `m/b` یا `anchors` همان ID را تغییر دهد، `ADAPTIVE_FIT/POLYFIT`، جابه‌جایی تایم‌فریم اصلی، و تولید نسخه اصلاح‌شده با همان شناسه **ممنوع**.

**تفاوت مجاز:** تشخیص پترن *جدید* با `pattern_id` جدید مجاز است؛ بازنویسی Snapshot قبلی ممنوع.

**وضعیت v1.1:**
- `engine_v1_1.py` **هیچ مفهوم `pattern_id` ندارد** — `grep -n pattern_id` خالی.
- `CanonicalGeometry` فقط `pattern_type/timeframe/upper_line/lower_line/anchors/formation_start/confirmation_index` دارد، بدون `geometry_hash/tool_hash`.
- `handle_extension` در `engine_v1_1.py:585` مستقیماً `union(old∪new) → refit → return updated` روی *همان مفهوم ID* انجام می‌دهد → **نقض صریح قانون**.

**شاهد:**
```
engine_v1_1.py:585 def handle_extension(existing, new_upper, ...)
  merged_upper = merge_pivots(existing.upper_anchor_pivots, new_upper)
  updated = classify_pattern(merged_upper, ...) # refit same ID
```
تست `test_02_hash_100_candles` نشان داد `m -0.007 → -0.0068` پس از یک پیوت جدید، در حالی که `pattern_id` اگر وجود داشت باید ثابت می‌ماند.

---

## بخش یک: Snapshot و Hash

**حداقلی Snapshot (spec):**
`pattern_id, symbol, market_type, setup, pattern_type, primary_timeframe, geometry_version, source_snapshot_id, formation_start, confirmation_index, upper_line{m,b}, lower_line{m,b}, anchor_pivots, original_geometry, Long/Short tool{entry,tp1-3,sl,x,width}, creation_timestamp, initial_alert_timestamp, geometry_hash, tool_hash`

**پیاده‌سازی مرجع ممیزی:** `audit_v1_2/snapshot_helper.py:14` `compute_geometry_hash` فقط از فیلدهای قطعی (بدون قیمت زنده) + `compute_tool_hash`.

**وضعیت v1.1:**
- **هیچ Snapshot ذخیره نمی‌شود** — `test_01_snapshot_creation` → `hasattr(g, pattern_id)=False` → `FAIL` (اثبات NOT FIXED).
- **هیچ Hash تولید نمی‌شود** — `grep geometry_hash` خالی.
- **مقایسه Hash در مراحل بعدی وجود ندارد** — هیچ `verify_immutability` در کد نیست.

**تست ۱:**
```
Input: FALLING_WEDGE CONFIRMED
v1.1 has pattern_id? False
Reference snapshot: VIVA-FALLING_WEDGE-15m-XXXX hash=80d19ca...
=> FAIL: v1.1 MISSING Snapshot fields — IMMUTABILITY VIOLATION
```
**تست ۲:** ۱۰۰ کندل جدید بدون پیوت جدید باید hash ثابت بماند — در v1.1 با `handle_extension([],[])` به‌صورت اتفاقی ثابت ماند اما با یک پیوت جدید `m -0.007→-0.0068` تغییر کرد و همان ID را بازنویسی کرد → `FAIL`.

---

## بخش دو: چه چیزهایی بعد از Snapshot مجاز به تغییر هستند؟

**مجاز (APPEND-ONLY):** کندل/قیمت جدید، Close، ارزیابی breakout/false-break، Hit Entry/TP/SL، `State History`.

**ممنوع:** تغییر Snapshot، `m/b`, `anchors`, `pattern_id`, ابزار.

**وضعیت v1.1:**
- دو لایه `IMMUTABLE SNAPSHOT` و `LIVE MARKET DATA` **وجود ندارد** — همه چیز در یک `CanonicalGeometry` مخلوط است.
- `Trade Event History` جدا نیست.

**تست ۷-۸:** افزودن `TP1_HIT/SL_HIT` به `snapshot["trade_event_history"]` نباید `geometry_hash` را تغییر دهد — در helper درست است اما v1.1 لایه جدا ندارد → `FAIL` (تست `has_event_layer=False`).

---

## بخش سه: تبصره افزایش تایم‌فریم نمایشی (DISPLAY-ONLY)

**قانون:** `15m→1h→4h→1D` فقط برای دیدن Hit خارج از ابزار، **بدون** refit، جابه‌جایی Entry/TP/SL، تغییر ابعاد، یا تغییر `primary_timeframe`.

**وضعیت v1.1:**
- مفهوم `Display Timeframe` اصلاً وجود ندارد — `grep display` خالی.
- `Pattern Timeframe` تنها فیلد `timeframe` است.

**تست ۹-۱۰:** `has_display_escalation=False` → `FAIL`; پس از `display_timeframe=1h` هندسه باید ثابت بماند — helper ثابت ماند اما v1.1 نه `FAIL`.

---

## بخش چهار: تفکیک سه تایم‌فریم

1. `Pattern Timeframe` (ساخت)
2. `Live Evaluation Timeframe` (داده جدید)
3. `Display Timeframe` (نمایش)

**وضعیت v1.1:** فقط یک `timeframe` دارد؛ هیچ تمایزی نیست → ۳ تست ۱۱-۱۳ `FAIL`.

**نقض نمونه:** اگر `Pattern=15m` و `Display=4h` شود، v1.1 هرگز `primary_timeframe` را از `display` جدا نمی‌کند (چون دومی وجود ندارد) — در عمل اگر کسی تایم‌فریم را عوض کند، `classify_pattern` را با تایم‌فریم جدید صدا می‌زند و هندسه را دوباره می‌سازد → بازنویسی.

---

## بخش پنج: قواعد Pivot و هندسه (حمل از v1.1)

تمام قواعد قبلی برقرار و در v1.1 **رفع شد** (گزارش قبلی ۱۰/۱۰ PASS):

- هر مرز مستقل، ۱ پیوت کافی نیست، `2+2 Candidate / 3+3 Confirmed`, تماس مستقل نه کندل متوالی, `pivot_index vs confirmed_at=W`, log طبیعی, Renderer حق refit ندارد.

**تبصره v1.2:** قانون `2+2/3+3` فقط *پیش* از Snapshot است؛ پس از آن هیچ تماس جدیدی هندسه همان ID را تغییر نمی‌دهد — v1.1 این تبصره را نقض می‌کند چون `handle_extension` پس از `CONFIRMED` هم تماس جدید را وارد refit می‌کند.

---

## بخش شش: ممیزی Breakout و Trade Events

**حالت‌های مورد نیاز:**
```
Pattern: FORMING, CANDIDATE, CONFIRMED, BREAKOUT_PENDING, BREAKOUT_CONFIRMED, FALSE_BREAK, INVALIDATED, EXPIRED
Trade: ENTRY_REACHED, TP1/2/3_HIT, SL_HIT, TRADE_CLOSED
```
هر رخداد با `timestamp, price, timeframe, source`.

**وضعیت v1.1:**
- پیاده‌سازی: `FORMING, CANDIDATE, CONFIRMED, BREAKOUT_PENDING, BREAKOUT_CONFIRMED, INVALIDATED` موجود؛ `FALSE_BREAK` به‌صورت `BREAKOUT_PENDING` ضمنی، `EXPIRED` **پیاده‌سازی نشده** (گزارش قبلی PARTIALLY FIXED).
- `ENTRY_REACHED` و `TP/SL` جداگانه اصلاً نیست — `grep ENTRY_REACHED` خالی.

**تست ۱۵:** چند Hit نباید هشدار تکراری برای همان ID بدهد — `has_dedup=False` → `FAIL`.

---

## بخش هفت: تست‌های اجباری Immutable Snapshot (۱۵ مورد)

| # | عنوان | وضعیت v1.1 | فایل تست | خروجی واقعی |
|---|---|---|---|---|
| ۱ | Snapshot و Hash پس از هشدار | ❌ NOT FIXED | `test_01` | `has pattern_id? False → FAIL` |
| ۲ | ۱۰۰ کندل جدید hash ثابت | ❌ NOT FIXED | `test_02` | `m -0.007→-0.0068 change on same ID → FAIL` |
| ۳ | پیوت جدید هندسه قبلی را تغییر ندهد | ❌ NOT FIXED | `test_03` | `old m  -0.007 new -0.0068 → violation` |
| ۴ | ساختار جدید ID جدید | ❌ NOT FIXED | `test_04` | `v1.1 has no ID generation → FAIL` |
| ۵ | Refit روی ID قبلی رد شود | ❌ NOT FIXED | `test_05` | `violation True but no guard → FAIL` |
| ۶ | قیمت زنده ابزار را تغییر ندهد | ❌ NOT FIXED | `test_06` | `has guard False → FAIL` |
| ۷ | TP1-3 فقط Event | ❌ NOT FIXED | `test_07_15` | `has_event_layer False → FAIL` |
| ۸ | SL فقط Event | ❌ NOT FIXED | `test_07_15` | `FAIL` |
| ۹ | Display escalation مجاز | ❌ NOT FIXED | `test_07_15` | `FAIL` |
|۱۰| پس از escalation هندسه ثابت | ❌ NOT FIXED | `test_07_15` | `FAIL` |
|۱۱| Pattern TF ثابت | ❌ NOT FIXED | `test_07_15` | `FAIL` |
|۱۲| Display TF مستقل | ❌ NOT FIXED | `test_07_15` | `FAIL` |
|۱۳| Escalation بدون refit | ❌ NOT FIXED | `test_07_15` | `FAIL` |
|۱۴| Hash قبل/بعد display یکسان | ❌ NOT FIXED | `test_07_15` | `FAIL` |
|۱۵| Hit تکراری هشدار تکراری ندهد | ❌ NOT FIXED | `test_07_15` | `FAIL` |

**همه ۱۵ تست assertion واقعی دارند و `exit 1` در شکست تولید می‌کنند** — اجرای `audit_v1_2/tests/test_01...` هر کدام `FAIL` با پیام `IMMUTABILITY VIOLATION`.

---

## بخش هشت: تطبیق JSON و Python — با مفاهیم جدید

| مفهوم | JSON v1.1 | Python v1.1 | وضعیت v1.2 |
|---|---|---|---|
| استقلال Pivot | `MIN_DIST max(5,0.08*window)` + `y_sep` (قدیم) | `x<5` فقط (اصلاح‌شده) | ✅ تطابق پس از اصلاح |
| تماس مستقل | `2+2/3+3` | `2+2 candidate 3+3 confirmed` | ✅ |
| Extension (قدیم) | `handle_extension` مجاز | `handle_extension` مجاز | ❌ **ناقض v1.2** — JSON و Python هر دو refit را مجاز می‌دانند، در حالی که v1.2 آن را ممنوع می‌کند |
| Canonical Geometry | `pattern_type, timeframe, m/b, anchors, width, formation_start, confirmation_index, state` | همان | ⚠️ فاقد `pattern_id, geometry_version, source_snapshot_id, geometry_hash, tool_hash` |
| Refit | مجاز پس از `CONFIRMED` | مجاز | ❌ باید ممنوع شود |
| **Pattern ID** | هیچ | هیچ | ❌ NOT FIXED — `grep` خالی |
| **Snapshot** | هیچ | هیچ | ❌ NOT FIXED |
| **Geometry Hash** | هیچ | هیچ | ❌ NOT FIXED |
| **Tool Hash** | هیچ | هیچ | ❌ NOT FIXED |
| Breakout State | ۶ حالت | ۶ حالت | ⚠️ فاقد `FALSE_BREAK` صریح و `ENTRY_REACHED/TP/SL` |
| False Break | ضمنی | ضمنی | ⚠️ PARTIALLY |
| Spot LONG-only | `spot_only_long` flag | پیاده | ✅ |
| Perpetual LONG/SHORT | هر دو | هر دو | ✅ |
| **Display Escalation** | هیچ | هیچ | ❌ NOT FIXED |
| **Tool immutability** | هیچ | هیچ | ❌ NOT FIXED |

**هر اختلاف با `FILE:LINE` گزارش شد:**
- `engine_v1_1.py:585` `handle_extension` vs spec بخش صفر ممنوعیت — باید به `create_new_pattern_id` تغییر کند
- `engine_v1_1.py:362` `CanonicalGeometry` — فاقد ۱۰ فیلد Snapshot → باید `Snapshot dataclass` جدید اضافه شود
- `VIVA_11_Patterns_Mathematical_Design_v1_1.json` — فاقد `pattern_id/geometry_hash/tool_hash` → باید spec به‌روزرسانی شود

هیچ اختلافی با توضیح شفاهی حل نشد.

---

## بخش نه: گزارش نهایی — چهار گروه

### FIXED AND VERIFIED ✅

| مورد | فایل/تابع | انتظار | فعلی | تست | نتیجه |
|---|---|---|---|---|---|
| استقلال تماس | `engine_v1_1.py:140,420` | ۳ نزدیک→۱ | ۳→۱ | `test_fix_1 4/4` | PASS |
| Extension merge (قدیم) | `engine_v1_1.py:585` | union | union | `test_fix_2 4/4` | PASS (اما نقض v1.2) |
| عرض | `engine_v1_1.py:272` | `W>0.18*ATR` | `W>0.18*ATR` | `test_fix_3 6/6` | PASS |
| Breakout per-candle | `engine_v1_1.py:608` | `y_at(idx+k)` | `y_at(idx+k)` | `test_fix_4 4/4` | PASS |
| شیب unified | `engine_v1_1.py:316` | `0.0003/0.01→STATIC` | `STATIC` | `test_fix_5` | PASS |
| Rectangle بی‌طرف | `engine_v1_1.py:503` | `neutral RECTANGLE` | `RECTANGLE` | `test_fix_5` | PASS |
| Pivot مساوی | `engine_v1_1.py:107` | `x=3,5` | `x=3,5` | `test_fix_5` | PASS |
| ATR guard | `engine_v1_1.py:82` | no crash | no crash | `test_fix_5` | PASS |
| Trendline روی مستقل | `engine_v1_1.py:348` | فیت روی مستقل | فیت روی مستقل | `test_fix_5` | PASS |
| Lookahead Bias | `engine_v1_1.py:131` | `x=8` نه در `0..9` | نه در `0..9` | `test_pivot_lookahead` | PASS |

*این موارد از ممیزی v1.1 به ارث رسیده و همچنان معتبرند.*

### PARTIALLY FIXED ⚠️

| مورد | فایل/تابع | انتظار | فعلی | تست | شدت |
|---|---|---|---|---|---|
| Breakout `EXPIRED` | `engine_v1_1.py:608` | `80 bars → EXPIRED` | پیاده نشده | `test_breakout_state_machine` | متوسط |
| `FALSE_BREAK` صریح | `engine_v1_1.py` | `FALSE_BREAK` جدا | ضمنی `BREAKOUT_PENDING` | `test_breakout` | کم |
| `Symmetry 0.6-1.66` | `json` vs `python 0.55-1.82` | یکسان | بازه متفاوت (هر دو کالیبره) | `test_json_vs_python` | کم |

### NOT FIXED ❌ (ناقض قانون تغییرناپذیری)

| مورد | فایل/تابع دقیق | انتظار v1.2 | فعلی v1.1 | تست واقعی | نتیجه | شدت |
|---|---|---|---|---|---|---|
| **Refit روی همان ID** | `engine_v1_1.py:585 handle_extension` | ممنوع، باید `IMMOVABILITY VIOLATION` و ID جدید | مجاز، `m -0.007→-0.0068` روی همان مفهوم ID | `test_02,03,05` | `FAIL m changed` | **بحرانی** |
| **Snapshot** | `engine_v1_1.py:362 CanonicalGeometry` و `json` | ۱۰ فیلد + `pattern_id` | هیچ کدام | `test_01` | `FAIL has pattern_id? False` | **بحرانی** |
| **Geometry Hash** | `engine_v1_1.py` | `sha256(m/b/anchors)` | هیچ | `test_01-02` | `FAIL` | **بحرانی** |
| **Tool Hash & immutability** | `engine_v1_1.py` | `entry/tp/sl` ثابت | هیچ ابزار ثابتی | `test_06` | `FAIL has guard False` | **بحرانی** |
| **Display Escalation** | `engine_v1_1.py` | `15m→1h→4h` فقط نمایشی | هیچ مفهومی | `test_09` | `FAIL` | بالا |
| **۳ تایم‌فریم جدا** | `engine_v1_1.py` | `Pattern/Live/Display` | یک `timeframe` | `test_11-12` | `FAIL` | بالا |
| **Event History جدا** | `engine_v1_1.py` | `live_market_data + trade_event_history` | هیچ | `test_07-08` | `FAIL` | متوسط |
| **Dedup هشدار** | `engine_v1_1.py` | بدون تکرار برای یک ID | هیچ | `test_15` | `FAIL` | متوسط |

*هر ادعا با `FILE:LINE`, رفتار مورد انتظار/فعلی، تست اجرایی و خروجی واقعی مستند است.*

### NOT TESTED 🔍

- دیتای واقعی بازار (۱۰k پنجره انسانی برای کالیبره `EPS_*`)
- Renderer بصری (عدم refit در فرانت — نیاز به snapshot تصویری)
- Multi-symbol concurrent (BTC/ETH همزمان)

---

## محدودیت نهایی — رعایت شد

- هیچ `Commit/Push/Merge/Deploy/Restart` انجام نشد
- هیچ فایل Production/Sandbox/Railway/DB/قالب چارت/لوگو/واترمارک تغییر نکرد
- این گزارش فقط ممیزی است — **منتظر تأیید کتبی** برای هرگونه پیاده‌سازی v1.2

**قانون نهایی VIVA تأیید شد:**
`ONE PATTERN ID = ONE IMMUTABLE SNAPSHOT. NEW MARKET DATA MAY APPEND. PATTERN GEOMETRY MUST NEVER REFIT. DISPLAY TIMEFRAME MAY ESCALATE ONLY FOR VISIBILITY. LONG/SHORT TOOL MUST REMAIN PIXEL-AND-PRICE CONSISTENT.`

**نسخه v1.1 از نظر هندسه دقیق است اما از نظر قرارداد تغییرناپذیری v1.2 آماده ورود نیست — باید لایه Snapshot/Hash و ممنوعیت Refit پیاده شود.**

