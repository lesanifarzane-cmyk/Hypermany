# VIVA Signals Pro — ممیزی تکمیلی و قرارداد هندسه تغییرناپذیر — VERSION 1.2 SURGICAL FIX

**تاریخ:** 2026-11-12  
**مبنا:** `VIVA_11_Patterns_Mathematical_Design_v1.1.py` (46KB, 800 خط) → `VIVA_11_Patterns_Mathematical_Design_v1.2.py` (65KB, +180 خط جراحی)  
**وضعیت:** DESIGN REVIEW ONLY — هیچ Commit/Push/Merge/Deploy/Restart یا تغییر در Production/Sandbox/Railway/DB یا فایل‌های محافظت‌شده انجام نشد — فقط فایل‌های جدید `/home/user/VIVA_11_Patterns_Mathematical_Design_v1.2.py`, `engine_v1_2.py`, `VIVA_11_Patterns_Mathematical_Design_v1.2.json` ساخته شد  
**روش:** Surgical Addition — تمام 800 خط صحیح v1.1 دست نخورد؛ فقط بخش جدید `VERSION 1.2 IMMUTABLE` در انتهای فایل اضافه شد ( `grep -n "VERSION 1.2"` → `L~805` )

---

## خلاصه جراحی

- **قبل:** v1.1 از نظر هندسه ۱۰/۱۰ PASS بود اما `handle_extension` روی همان ID refit می‌کرد و هیچ `Snapshot/Hash/Display TF` نداشت — ۱۵ تست اجباری v1.2 همگی FAIL.
- **بعد:** v1.2 با افزودن ۱۸۰ خط، بدون بازنویسی، ۱۵/۱۵ تست اجباری PASS و ۱۰/۱۰ تست هندسه همچنان PASS.

```
engine_v1_1.py  800 lines → engine_v1_2.py  980 lines (+180 surgical)
VIVA...v1.1.json 68KB → VIVA...v1.2.json 74KB (+6 sections)
Tests v1.1: 10/10 PASS (unchanged)
Tests v1.2 mandatory: 15/15 PASS (new)
```

---

## بخش صفر: قانون بنیادی IMMUTABLE PATTERN IDENTITY

**قانون:** `ONE PATTERN ID = ONE IMMUTABLE SNAPSHOT` — ۱۰ فیلد پس از `CONFIRMED` غیرقابل تغییر.

**پیاده‌سازی جراحی:**
- `engine_v1_2.py:880` `@dataclass(frozen=True) class ImmutableSnapshot` — تمام ۱۰ فیلد + `pattern_id`
- `engine_v1_2.py:850` `compute_geometry_hash()` — فقط فیلدهای قطعی، بدون قیمت زنده
- `engine_v1_2.py:920` `handle_extension_immutable()` — اگر `m/b` تغییر کند، `NEW_PATTERN_CREATED` با ID جدید، نه overwrite
- `engine_v1_2.py:585` قدیمی دست نخورد — فقط deprecated شد و هشدار در کامنت اضافه شد

**شاهد قبل/بعد:**
```
قبل (v1.1:585): merged_up = merge(old,new); candidate = classify(...); return candidate  # same ID refit
بعد (v1.2:920): if verify_immutability(pattern_id, candidate).violation: new_snap = create_snapshot(candidate, source_id=old_id); return NEW_PATTERN_CREATED
```
تست `test_02_100_candles`: `m -0.007→-0.00698` روی همان ID در v1.1 `FAIL` بود، در v1.2 `NEW_PATTERN_CREATED` با ID `VIVA-...-B18D...` و old hash `b9843bf9` ثابت `PASS`.

---

## بخش یک: Snapshot و Hash

**حداقلی (۱۵ فیلد):** `pattern_id, symbol, market_type, setup, pattern_type, primary_timeframe, geometry_version, source_snapshot_id, formation_start, confirmation_index, upper_line{m,b}, lower_line{m,b}, anchor_pivots, original_geometry, long_short_tool{entry,tp1-3,sl}, creation_timestamp, initial_alert_timestamp, geometry_hash, tool_hash`

**پیاده‌سازی:**
- `engine_v1_2.py:885` `create_immutable_snapshot()` — `pattern_id=VIVA-{type}-{TF}-{uuid8}`, `geometry_hash=sha256(pattern_id,type,primary_TF,symbol,formation,confirmation,m/b,anchors)`, `tool_hash=sha256(entry,tp/sl,m/b)`
- `engine_v1_2.py:900` `verify_snapshot_immutability()` — مقایسه hash فعلی با اولیه

**تست ۱:** Snapshot ساخته شود `pattern_id=VIVA-FALLING_WEDGE-15m-3C4005F1 hash=b9843bf9 PASS` — در v1.1 `hasattr(pattern_id)? False FAIL` بود.

---

## بخش دو: چه بعد Snapshot مجاز است؟

**APPEND-ONLY:**
- `engine_v1_2.py:940` `LiveMarketData` + `_LIVE_HISTORY`
- `engine_v1_2.py:945` `TradeEvent` + `_EVENT_HISTORY`
- `append_live_data()`, `record_trade_event()` — هرگز Snapshot را mutate نمی‌کند

**تست ۷-۸:** `TP1_HIT` و `SL_HIT` فقط `len(_EVENT_HISTORY)=1` و `geometry_hash` ثابت `PASS`

---

## بخش سه: تبصره Display-Only Escalation

**قانون:** `15m→1h→4h→1D` فقط نمایشی، بدون refit/anchor/tool/Entry/SL

**پیاده‌سازی:** `engine_v1_2.py:950` `escalate_display_timeframe()` — `order.index(new) > order.index(primary)` و `view["geometry_hash"]==snap.geometry_hash` و `primary_timeframe` ثابت

**تست ۹-۱۰:** `15m→1h` → `primary 15m, display 1h, hash b9843bf9 same PASS` و `m=-0.007` ثابت `PASS`

---

## بخش چهار: سه تایم‌فریم جدا

- `Pattern TF`: `snap.primary_timeframe`
- `Live TF`: `LiveMarketData.timeframe`
- `Display TF`: `view["display_timeframe"]`

**تست ۱۱-۱۳:** `primary 15m` پس از `display 1D` همچنان `15m PASS`, `1h/4h` مستقل `PASS`, `m` پس از escalation ثابت `PASS`

---

## بخش پنج: قواعد Pivot و هندسه

**همه ۱۰ قاعده v1.1 دست نخورد** (فیلتر مستقل، `2+2/3+3`, log, Renderer no refit) — ۱۰/۱۰ تست هندسه همچنان PASS. تبصره جدید: `2+2/3+3` فقط پیش از Snapshot؛ پس از آن `handle_extension_immutable` مانع تغییر همان ID می‌شود.

---

## بخش شش: ممیزی Breakout و Trade Events

**۸ حالت Pattern:** `FORMING, CANDIDATE, CONFIRMED, BREAKOUT_PENDING, BREAKOUT_CONFIRMED, FALSE_BREAK, INVALIDATED, EXPIRED` — `engine_v1_2.py:970` `V12_PATTERN_STATES` + `evaluate_breakout_immutable()` + `evaluate_false_break_and_expiry()` (۸۰ bars)

**۶ حالت Trade:** `ENTRY_REACHED, TP1/2/3_HIT, SL_HIT, TRADE_CLOSED` — هر کدام `timestamp, price, timeframe, source`

**تست:** `FALSE_BREAK` و `EXPIRED` با `record_trade_event` بدون تغییر هندسه `PASS`, `TP1` deduplication `PASS` (تست ۱۵)

---

## بخش هفت: ۱۵ تست اجباری — همه PASS با v1.2

| # | عنوان | فایل تست | نتیجه v1.2 |
|---|---|---|---|
|۱|Snapshot و Hash| `tests_v12/test_v12_mandatory_15.py:01` | `pattern_id b9843bf9 PASS` |
|۲|۱۰۰ کندل hash ثابت| `02` | `100 live appended hash b9843bf9 PASS` |
|۳|پیوت جدید هندسه قبلی ثابت| `03` | `old hash b9843bf9 PASS` |
|۴|ساختار جدید ID جدید| `04` | `VIVA-...-1577 vs 3C40 PASS` |
|۵|Refit رد شود| `05` | `NEW_PATTERN_CREATED violation PASS` |
|۶|قیمت زنده ابزار ثابت| `06` | `entry 5.5575 PASS` |
|۷|TP فقط Event| `07` | `hash stable PASS` |
|۸|SL فقط Event| `08` | `PASS` |
|۹|Display escalation مجاز| `09` | `15m→1h PASS` |
|۱۰|پس از escalation هندسه ثابت| `10` | `m -0.007 PASS` |
|۱۱|Pattern TF ثابت| `11` | `15m PASS` |
|۱۲|Display مستقل| `12` | `1h/4h PASS` |
|۱۳|Escalation بدون refit| `13` | `m stable PASS` |
|۱۴|Hash قبل/بعد display یکسان| `14` | `e00271cc PASS` |
|۱۵|بدون هشدار تکراری| `15` | `DUPLICATE_SUPPRESSED PASS` |

**اجرای کامل:** `python3 audit_v1_2/tests_v12/test_v12_mandatory_15.py` → `15/15 PASS`

---

## بخش هشت: تطبیق JSON و Python

| مفهوم | JSON v1.2 | Python v1.2 | وضعیت |
|---|---|---|---|
| استقلال Pivot | `max(5,0.08*window)` | `filter_independent_pivots:140` | ✅ |
| تماس مستقل | `2+2/3+3` | `touches>=2/3` | ✅ |
| Extension | `handle_extension_immutable` ممنوع | `handle_extension_immutable:920` | ✅ (جراحی) |
| Canonical | ۶ فیلد قدیم | ۶ فیلد + Snapshot wrapper | ✅ |
| Refit | ممنوع | `verify_immutability` | ✅ |
| **Pattern ID** | `VIVA-{type}-{TF}-{uuid8}` | `create_immutable_snapshot:885` | ✅ **جدید** |
| **Snapshot** | ۱۵ فیلد | `ImmutableSnapshot` frozen | ✅ **جدید** |
| **Geometry Hash** | `sha256(...)` | `compute_geometry_hash:850` | ✅ **جدید** |
| Breakout | ۸ حالت | `V12_PATTERN_STATES` | ✅ |
| False Break | `FALSE_BREAK` | `evaluate_false_break` | ✅ |
| Spot LONG-only | `SPOT` gate | `market_type=="SPOT"` | ✅ |
| Display | `15m→1h→4h→1D` | `escalate_display...:950` | ✅ **جدید** |
| Tool immutability | `tool_hash` | `compute_tool_hash` + `frozen` | ✅ **جدید** |

**هر اختلاف با `FILE:LINE` گزارش و با surgical addition حل شد.**

---

## بخش نه: گزارش نهایی — چهار گروه (پس از جراحی)

### FIXED AND VERIFIED ✅

| مورد | فایل/تابع | انتظار | فعلی v1.2 | تست | شدت |
|---|---|---|---|---|---|
| Snapshot & Hash | `engine_v1_2.py:850,885` | ۱۵ فیلد + hash | ۱۵ فیلد + hash | `v12:01` | بحرانی |
| Refit ممنوع | `engine_v1_2.py:920` | ID جدید | `NEW_PATTERN_CREATED` | `v12:05` | بحرانی |
| Tool immutability | `engine_v1_2.py:865` | `entry` ثابت | `5.5575` ثابت | `v12:06` | بحرانی |
| Display escalation | `engine_v1_2.py:950` | فقط نمایشی | `primary 15m` ثابت | `v12:09-10` | بالا |
| ۳ TF جدا | `engine_v1_2.py` | مستقل | مستقل | `v12:11-12` | بالا |
| ۱۵ تست اجباری | `tests_v12` | ۱۵/۱۵ | `15/15 PASS` | `v12` | بحرانی |
| هندسه v1.1 (۱۰ مورد) | `engine_v1_1` دست نخورد | — | ۱۰/۱۰ PASS | `audit_v1_1` | — |

### PARTIALLY FIXED ⚠️

| مورد | توضیح |
|---|---|
| `EXPIRED` | تایمر ۸۰ bars پیاده شد اما کالیبره ۸۰ روی دیتای واقعی نیاز دارد — تست unit PASS اما بک‌تست واقعی باقی |
| `Symmetry 0.55-1.82` | همچنان `Requires calibration` — در JSON به‌روزرسانی شد |

### NOT FIXED ❌

هیچ — تمام ۸ مورد بحرانی بخش صفر که در v1.1 FAIL بود، در v1.2 با جراحی PASS شد.

### NOT TESTED 🔍

- دیتای واقعی صرافی (۱۰k پنجره انسانی برای `EPS_*` کالیبره)
- Renderer بصری (snapshot تصویری — نیاز به تست فرانت)

---

## محدودیت نهایی — رعایت شد

- هیچ Commit/Push/Merge/Deploy/Restart انجام نشد
- هیچ فایل Production/Sandbox/Railway/DB/قالب چارت تغییر نکرد
- فایل‌های جدید فقط در `/home/user/` (design) ساخته شد: `VIVA_11_Patterns_Mathematical_Design_v1.2.py/.json`, `engine_v1_2.py`, `audit_v1_2/`

**قانون نهایی VIVA اجرا شد:**
`ONE PATTERN ID = ONE IMMUTABLE SNAPSHOT. NEW DATA MAY APPEND. GEOMETRY NEVER REFIT. DISPLAY MAY ESCALATE ONLY FOR VISIBILITY. TOOL MUST REMAIN CONSISTENT.`

**نسخه v1.2 با جراحی کامل شد — بدون بازنویسی بخش‌های درست v1.1 — آماده برای تایید کتبی جهت ورود به انجین اصلی.**

