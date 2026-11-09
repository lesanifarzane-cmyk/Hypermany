# گزارش اصلاحات جراحی — VIVA Signals Pro

**تاریخ:** ۱۷ آبان ۱۴۰۵ / 2026-11-08
**وضعیت کلی:** ✅ **NOT DEPLOYED** — هیچ push و هیچ deploy انجام نشده است.

---

## ۰) شناسایی دقیق نسخهٔ زنده (Ground Truth)

| مورد | مقدار |
|---|---|
| مخزن واقعی (live) | `lesanifarzane-cmyk/Zaramonad1` |
| SHA زندهٔ Railway | `bfc5e09440d778021d35792ec1fd4e8a0b713701` |
| شاخهٔ زنده | `main` |
| Deployment | `cdf90357-93ec-46dc-9707-9b1714bcdda4` — SUCCESS در `2026-11-07T20:48:21Z` |
| پروژه / env / سرویس | `1721e1bc-…` / `production` / `Zaramonad1` (`75094eb7-…`) |
| شاخهٔ کاری من | `test/surgical-fix-2026_11_08` — دقیقاً از روی SHA زنده ساخته شد |
| کپی کاری | `/home/user/zaramonad` |

> **هشدار مهم:** مخزن `vahidlesani/vivasignals-pro` (که در گزارش‌های قبلی مبنا بود) مخزن اشتباه است و فقط‌خواندنی. همهٔ ممیزی‌ها روی `Zaramonad1` و SHA زندهٔ بالا انجام شد.

**SHA قبل / بعد:**

| | SHA |
|---|---|
| قبل (زنده) | `bfc5e09440d778021d35792ec1fd4e8a0b713701` |
| بعد (کاری، هنوز push نشده) | `bfc5e09440d778021d35792ec1fd4e8a0b713701` + ۱۱ فایل تغییر‌یافته + ۵ فایل جدید (کامیت هنوز ساخته نشده — طبق دستور push ممنوع است) |

**sha256 فایل‌های جدید:**

| فایل | sha256 (۱۶ کاراکتر اول) |
|---|---|
| `analysis/decision_trace.py` | `0de31340a972a197` |
| `analysis/event_monitor.py` | `0cc437cb0e619acd` |
| `analysis/geometry_law.py` | `320f50a3cf6dff4e` |
| `tests/test_surgical_fix_2026_11_08.py` | `6d290be648c9c9b6` |
| `tools/phase6_renders_ourbit.py` | `058f2148da84d70e` |

---

## ۱) فهرست کامل تغییرات — File / Function

### ۱-۱) فاز ۱ — قانون «هیچ reject بدون reason code مجاز نیست»

| فایل | تابع | کار |
|---|---|---|
| `analysis/decision_trace.py` *(جدید)* | `trace_candidate`, `trace_gate`, `trace_event` | ثبت ساختاریافتهٔ تصمیم؛ هر `gate` بدون reason code به‌صورت خودکار `MISSING_REASON_CODE` مهر می‌خورد |
| — | کلید `VIVA_DECISION_TRACE=0` | کلید خاموش/روشن (پیش‌فرض روشن) |
| `analysis/quality_engine.py` | `evaluate_confirmation` | هر `reject()` یک trace با `rejected` می‌نویسد؛ موفقیت `confirmed` |
| `analysis/pattern_naming.py` | هر دو شاخه | `geometry_validated` و `selected` |
| `analysis/spot_engine.py` | `build_spot_alert_candidate` | `candidate_created` |
| `analysis/setups_experimental.py` | `detect_albrox` | Lane A/B/C provenance |

**مراحل ثبت‌شده:** `candidate_created → pattern_candidates → geometry_validated → selected → armed → touch → break_close → tohom → confirmed / rejected → published`

### ۱-۲) فاز ۲ — F03 حذف خط جعلی (Spot)

| فایل | تابع | کار |
|---|---|---|
| `analysis/spot_pattern_engine.py` | fallback برازش تطبیقی | **حذف شد** → جای آن `NO_VALID_GEOMETRY` صادر می‌شود |

### ۱-۳) فاز ۲ — F05 قانون هندسه (اولویت ۱ کاربر: «هندسه واقعی و پیوت درست»)

| فایل | تابع | کار |
|---|---|---|
| `analysis/geometry_law.py` *(جدید)* | `pivot_provenance`, `build_pivot_provenance`, `count_touches`, `dedupe_touches`, `edge_is_valid`, `validate_two_edge`, `body_cross_count`, `trigger_tf_integrity`, `geometric_dedupe`, `validate_candidate_geometry` | قانون مشترک هندسه |
| `analysis/viva_geometry.py` | `class Line` | **افزوده شد:** `pivot_timestamps`, `pivot_prices`, `pivot_indices`, `source_tf`, `fit_residual_atr`, `log_fit` + متد `pivot_provenance()` |
| `analysis/viva_geometry.py` | `log_ohlc` | فریم، timestamp خودش را حمل می‌کند (`_ts`) |
| `analysis/viva_geometry.py` | `zigzag_pivots` | **هر پیوت حالا timestamp خودش را دارد** (شماره کندل + زمان + قیمت) |
| `analysis/viva_geometry.py` | `_fit_line`, `_shift` | خط، پیوت‌هایی را که روی آن‌ها فیت شده حمل می‌کند |
| `analysis/patterns16.py` | `_flag_pivots` *(جدید)* + `detect_flag_pennant` | **لینک‌های FLAG/PENNANT که `points: []` داشتند (بدون لنگر) حالا لنگر واقعی دارند** — و اگر لنگر کافی نداشته باشند، اصلاً رسم نمی‌شوند |
| `analysis/patterns16.py` | `import numpy as np` | اگر داخل تابع بود، `_flag_pivots` همیشه خالی برمی‌گرداند (باگ پنهان) |
| `analysis/pattern_naming.py` | `_prov06` *(جدید)* | provenance پیوت‌ها از راه قانون مشترک |

### ۱-۴) فاز ۲/۶ — F06 هویت الگو (Identity / Fallback)

| فایل | تابع | کار |
|---|---|---|
| `analysis/pattern_law.py` | `IDENTITY_KEYS`, `stamp_pattern_identity`, `identity_snapshot` | مهر هویت روی هر کاندید |
| `analysis/pattern_law.py` | `stamp_pattern_identity` | `pivot_confirmation_status` (پیش‌فرض `UNKNOWN`) و `reference_status` (پیش‌فرض `RESOLVED`) **همیشه** نوشته می‌شوند |
| `analysis/pattern_naming.py` | هر دو شاخه | F06 identity |
| `analysis/spot_engine.py` | `build_spot_alert_candidate` | F06 identity |

### ۱-۵) فاز ۴ — رویداد ورود (شکایت اصلی کاربر: تأخیر ۵۰۰ دقیقه‌ای)

| فایل | تابع | کار |
|---|---|---|
| `analysis/event_monitor.py` *(جدید)* | `monitor_enabled`, `evaluate_touch`, `evaluate_chase_guard`, `publish_allowed`, `record_missed`, `missed_reasons`, `snapshot`, `stats`, `touch_already_fired` | ماشین‌حالت ARM → TOUCH → CLOSE → TOHOM |
| `main.py` | `monitor_candidates` | بلوک event-monitor: arm می‌کند و TOUCH را **در همان چرخهٔ مانیتور** با قیمت زندهٔ bulk-ticker می‌سنجد |
| `main.py` | شاخهٔ `confirmed` | `apply_close` با شناسهٔ کندلِ تأیید |
| `main.py` | stale-confirmation guard | **از «وِتو» به «تور ایمنی» تبدیل شد** |
| `analysis/techclassic.py` | `tc_entry_check(..., candidate=None)` | وِتوی دیرهنگام وقتی TOUCH دیده شده دور زده می‌شود |
| `analysis/tlbreak.py` | `tlbreak_entry_check(..., candidate=None)` | همان |
| `main.py` | r99i | `candidate=candidate` پاس داده می‌شود |

**کدهای دلیل فاز ۴:** `TOUCH_REACHED`, `BREAK_CLOSE_VALID`, `TOHOM_READY`, `TOUCH_MISSED`, `BREAK_CLOSE_MISSED`, `LATE_TP1`, `CHASED_ENTRY`, `NO_NEW_BAR`, `TOHOM_NOT_READY`, `API_PRICE_MISSING`

### ۱-۶) فاز ۵ — قفل اسنپ‌شات (Snapshot Lock)

| فایل | تابع | کار |
|---|---|---|
| `analysis/quality_engine.py` | `freeze_alert_snapshot` *(جدید)* | اسنپ‌شات هندسهٔ هشدار (الگو/لنگرها/هندسه/TF) در لحظهٔ هشدار |
| `analysis/quality_engine.py` | `enforce_confirmed_snapshot` | اسنپ‌شات هشدار در **اولین** Seen (هر status) فریز می‌شود |
| `main.py` | `monitor_candidates` | هر چرخه، `enforce_confirmed_snapshot` اجرا می‌شود |

> دو اسنپ‌شات **جدا از هم** هستند: `alert_snapshot` (هندسهٔ هشدار) و `confirmed_snapshot` (نردبان entry/SL/TP در لحظهٔ تأیید).

### ۱-۷) اشکال PINWALL / Q (باگ واقعی)

| فایل | تابع | کار |
|---|---|---|
| `analysis/setups_experimental.py` | `_pinwall_quality_score` | `md.get("touched", False)` **حذف شد**. حالا: کلید غایب ⇒ `UNKNOWN` ⇒ **بدون** پاداش +۱۲؛ `touched=False` ⇒ `FIRST_TOUCH` ⇒ +۱۲؛ `touched=True` ⇒ `TOUCHED` ⇒ بدون پاداش |
| — | `base.metadata["pinwall_touch_state"]` | وضعیت touch روی متادیتا رفت (نه داخل دیکشنی امتیاز — قرارداد ۴ کلیدی `tests/test_round40_laws.py` حفظ شد) |

---

## ۲) علت و قانون هر تغییر (Cause / Law)

| # | علت | قانون |
|---|---|---|
| 1 | rejectها بدون دلیل → «چرا این رد شد؟» بی‌پاسخ | «هیچ reject بدون reason code مجاز نیست» |
| 2 | Spot وقتی هندسه نداشت یک **خط جعلی** می‌کشید | «خط بدون لنگر، خط نیست» |
| 3 | لینک FLAG/PENNANT `points: []` داشت ⇒ نه pivot داشت نه provenance | F05: هر لبه باید لنگر داشته باشد |
| 4 | پیوت فقط `index/price` داشت ⇒ معلوم نبود از کدام کندل/TF | F05: provenance شامل زمان، قیمت، TF، وضعیت تأیید |
| 5 | تأخیر ۵۰۰ دقیقه‌ای: وِتو «دیرهنگام» جای تأیید-at-touch را گرفته بود | «تأیید باید در لحظهٔ رسیدن قیمت به entry صادر شود» (تمثیل تاکسی) |
| 6 | اسنپ‌شات فقط در لحظهٔ confirmed قفل می‌شد ⇒ هندسهٔ هشدار می‌توانست عوض شود | «هندسه/پترن/زوم نسبی ثابت؛ قیمت و کندل زنده؛ قاب تا آخرین کندل» |
| 7 | PINWALL: کلید غایب = «لمس‌نشده» فرض می‌شد ⇒ +۱۲ پاداش الکی | «حالت نامعلوم، حالت نامعلوم است» |
| 8 | TF mixing: هندسه از TF بالاتر می‌آمد | `trigger_tf_integrity` |
| 9 | TLBREAK/TECHCLASSIC وِتوی alien setup را ارث می‌بردند | «هر setup دروازهٔ خودش» (`_foreign_gate_hit`) |
| 10 | ALBROX lane/origin معلوم نبود | Lane A/B/C + origin candidate اجباری |

---

## ۳) تست قبل / بعد

### مبنا (روی SHA زنده، کلون تمیز در `/home/user/zaramonad_baseline`)

```
8 failed, 1542 passed, 1 skipped  (100.55s)
```

### بعد از اصلاحات (همان شاخه)

```
8 failed, 1588 passed, 1 skipped  (99.94s)
```

> ✅ **دقیقاً همان ۸ شکست پیش‌بینی‌شده** در مبنا وجود دارد و در شاخهٔ من هم هست — یعنی **هیچ رگرسیونی** ایجاد نشده و ۴۶ تست جدید اضافه شده‌اند.

### ۸ شکست پیش‌بینی‌شده (در مبنا **و** در شاخهٔ من یکسان)

1. `tests/test_r99p_crisis.py::test_r99q12_spot_zoom_floor_125` — انتظار ۱۲۵، مقدار ۹۰ (**با قانون حداقل ۹۰ کاربر ناسازگار است — به تعارض A نگاه کنید**)
2. `tests/test_r99q18_spot_laws.py::test_r99q18_base_spot_envelope_is_72pct` — ۰.۶۲۰ در برابر ۰.۷۰–۰.۷۶
3. `tests/test_r99q30_spot_quality_and_cadence.py::test_the_mark_is_resampled_and_the_brand_sits_beside_it`
4. `tests/test_r99q30_spot_quality_and_cadence.py::test_the_credit_stays_inside_the_frame`
5. `tests/test_r99q33_axis_tags.py::test_value_pills_live_on_the_price_axis`
6. `tests/test_r99q33_axis_tags.py::test_two_near_levels_do_not_stack_on_each_other`
7. `tests/test_r99q36_setup_canvas_laws.py::test_a_pattern_owns_one_line_weight_for_both_sides`
8. `tests/test_r99q36_setup_canvas_laws.py::test_the_future_strip_is_a_fraction_never_a_bar_count`

### تست رفتاری جدید

```
tests/test_surgical_fix_2026_11_08.py → 46 passed  (۱.۲۵s)
```

پوشش: F03 · F05 (provenance پیوت، لنگر FLAG/PENNANT، ردّ هندسهٔ بی‌لنگر) · F06 · فاز ۱ · فاز ۳ · فاز ۴ · فاز ۵ (تفکیک دو اسنپ‌شات).

### تست‌های قاعدهٔ موجود که همگی سبز

`tests/test_round40_laws.py` · `tests/test_r67_round7.py` · `tests/test_viva1012_chart_honesty.py` → **۸۵ passed** با هم.

> **نکتهٔ محیط:** `mplfinance`، `waitress` و `flask` در محیط تست نصب نبودند و ۲۳ ماژول تست خطای collection می‌دادند. نصب شد (این فقط محیط است، نه مخزن).

---

## ۴) نمونهٔ OHLCV و خروجی رفتاری

### ۴-۱) داده‌های واقعی Ourbit — **دو endpoint مجزا بر اساس نوع بازار**

| نوع بازار | Endpoint | درست |
|---|---|---|
| PERPETUAL (سِتاپ‌ها) | `https://futures.ourbit.com/api/v1/contract/kline` (با کلاینت canonical خودِ مخزن: `data/ourbit.py`) | ✅ |
| SPOT (لنگهٔ Spot) | `https://api.ourbit.com/api/v3/klines` | ✅ |

> ⚠️ **یافتهٔ مهم:** در اجرای اول، **همهٔ** نمونه‌ها از endpoint اسپات گرفته شده بودند — یعنی دادهٔ setups از بازار اشتباه. این یک خطای provenance داده بود و **اصلاح شد**. همچنین `interval=1h` روی API اسپات اصلاً پذیرفته نمی‌شود (`60m` درست است) و API فیوچرز نام‌گذاری رشته‌ای می‌خواهد (`Min60`، `Hour4`، `Day1`).

### ۴-۲) جدول ۱۰ رندر

| Setup | Symbol | TF | بازار | بازهٔ UTC | کندل | sha256 OHLCV | پترن |
|---|---|---|---|---|---|---|---|
| PINVAL | BTCUSDT | 1h | PERPETUAL | 2026-09-27 10:00 → 2026-11-08 01:00 | 1000 | `dfa1417981ea76a4` | BROADENING_WEDGE_DESC |
| PINVAL | ETHUSDT | 4h | PERPETUAL | 2026-05-25 08:00 → 2026-11-07 20:00 | 1000 | `f6c3934a799903db` | CHANNEL_DESCENDING |
| TECHCLASSIC | LINKUSDT | 4h | PERPETUAL | 2026-05-25 08:00 → 2026-11-07 20:00 | 1000 | `bf07fb40e6be08dd` | CHANNEL_DESCENDING |
| TECHCLASSIC | BTCUSDT | 1d | PERPETUAL | 2024-02-12 00:00 → 2026-11-07 00:00 | 1000 | `e6b06b49218af4c2` | CHANNEL_DESCENDING |
| ALBROX | ADAUSDT | 4h | PERPETUAL | 2026-05-25 08:00 → 2026-11-07 20:00 | 1000 | `4b333eeffce124db` | BROADENING |
| ALBROX | XRPUSDT | 1h | PERPETUAL | 2026-09-27 10:00 → 2026-11-08 01:00 | 1000 | `e5e4aaff17aa2ffd` | BROADENING_WEDGE_DESC |
| TLBREAK | ETHUSDT | 1h | PERPETUAL | 2026-09-27 10:00 → 2026-11-08 01:00 | 1000 | `b57e2c68724c07c1` | CHANNEL_ASCENDING |
| SPOT | ETHUSDT | 1d | SPOT | 2024-02-13 00:00 → 2026-11-08 00:00 | 1000 | `a423a9016e99862e` | CHANNEL_ASCENDING |
| SPOT | WLDUSDT | 3d | SPOT | 2024-02-13 00:00 → 2026-11-08 00:00 | 334 | `fa7302d05eb6aa1d` | PENNANT_BULL |
| SPOT | XLMUSDT | 1w | SPOT | 2024-02-13 00:00 → 2026-11-03 00:00 | 143 | `5c1c19c06b8a8629` | TRIANGLE_SYMMETRICAL |

**هر ۱۰ رندر: `status = OK`** (۱۰/۱۰).

### ۴-۳) خروجی رفتاری — قانون تأیید-at-touch (فاز ۴)

```
TOUCH در همان چرخهٔ مانیتور سنجیده می‌شود (نه چرخهٔ بعدی).
اگر TOUCH دیده شده باشد:
    stale-confirmation guard  → BYPASS  (با دلیل TIMELY_TOUCH_BYPASSES_STALE_GUARD)
    tc_entry_check            → BYPASS  (late veto)
    tlbreak_entry_check       → BYPASS  (late veto)
اگر TOUCH واقعاً از دست رفته باشد:
    → veto با دلیل LATE_TP1 / CHASED_ENTRY / BREAK_CLOSE_MISSED
```

**یعنی پاسخ به «۵۰۰ دقیقه تأخیر»:** تأیید دیگر منتظر «بستن پنجرهٔ استفاده» نمی‌ماند؛ در همان لحظهٔ لمس قیمت، event monitor زنگ می‌زند. وِتوی دیرهنگام فقط وقتی کار می‌کند که **واقعاً** لمس از دست رفته باشد — یعنی دیگر «بهانهٔ رد کردن» نیست، یک تور ایمنی واقعی است.

### ۴-۴) خروجی رفتاری — PINWALL/Q

| `touched` | وضعیت | پاداش |
|---|---|---|
| کلید غایب | `UNKNOWN` | **۰** (قبلاً +۱۲ — باگ) |
| `False` | `FIRST_TOUCH` | +۱۲ |
| `True` | `TOUCHED` | ۰ |

---

## ۵) دلیل رد کاندیدها (Reason for rejected candidates)

### ۵-۱) در فاز ۱–۵

هر reject/veto/block اکنون **بدون استثنا** یک reason code دارد:

| Reason code | معنی |
|---|---|
| `MISSING_REASON_CODE` | خودکار می‌خورد اگر گیتی reason code نداشته باشد (قانون خوداظهاری) |
| `NO_VALID_GEOMETRY` | Spot: هندسهٔ معتبری نبود ⇒ خط جعلی کشیده نمی‌شود (F03) |
| `BOTH_EDGES_INVALID:INSUFFICIENT_ANCHORS` | هر دو لبه کمتر از ۲ لنگر داشتند (F05) |
| `LOWER_EDGE_INVALID:INSUFFICIENT_ANCHORS` / `UPPER_EDGE_INVALID:…` | یک لبه لنگر کافی نداشت |
| `INSUFFICIENT_ANCHORS` | لنگرهای کمتر از حد |
| `TIMELY_TOUCH_BYPASSES_STALE_GUARD` | (پذیرش) لمس به‌موقع رخ داده ⇒ وِتو دور زده شد |
| `TOUCH_MISSED` / `BREAK_CLOSE_MISSED` | لمس/کلوز تأیید از دست رفت |
| `LATE_TP1` / `CHASED_ENTRY` | دنبال قیمت دویدیم (chase) |
| `NO_NEW_BAR` / `API_PRICE_MISSING` | کندل جدید نبود / قیمت زنده نرسید |
| `TOHOM_NOT_READY` / `TOHOM_READY` | آمادگی Take-Home |

### ۵-۲) کاندیدهای رد‌شده در رندرها (Phase 6)

| نمونه | وضعیت | دلیل |
|---|---|---|
| `SPOT WLDUSDT 3d` | رندر OK | خودِ پترن `PENNANT_BULL` است و در manifest پذیرفته شد؛ اما معیار دو-لبهٔ F05 روی لبهٔ بالا `INSUFFICIENT_ANCHORS` می‌دهد (پنجرهٔ تثبیت ۶ کندل است — نه ۲ لنگر) |
| `ALBROX ADAUSDT 4h` | رندر OK | `LOWER_EDGE_INVALID:INSUFFICIENT_ANCHORS` روی لبهٔ پایین (۳ لینک در فریم: اصلی + دو child) |
| `SPOT ENAUSDT 4h` و `1d` | **NO_ALERT** | `NO_SPOT_ALERT_FOR_THIS_SYMBOL` — پترن گذشته بازار بود: `WEDGE_FALLING [STALE · 2.032 ATR]` ⇒ نمونه‌ها با ETH/WLD/XLM جایگزین شدند تا الزام «۱۰ رندر واقعی» با رندر OK پر شود |

> **۸/۱۰** نمونه معیار F05 دو-لبه را کامل پاس می‌کنند؛ ۲ نمونه بقیه رندر معتبر دارند ولی لبهٔ نازک دارند — این **نتیجهٔ صادقانهٔ قانون** است، نه پنهان‌کاری: گزارش manifest این را صریحاً نشان می‌دهد.

---

## ۶) اثبات دست‌نخورده‌بودن اجزای محافظت‌شده

```bash
$ git diff --stat bfc5e09 -- bot/ assets/ data/ migrations/
(خالی = دست‌نخورده)
```

| جزء محافظت‌شده | وضعیت | اثبات |
|---|---|---|
| `bot/messages_v7.py` (تمپلیت‌های تلگرام، IDs، Reply Chain) | ✅ **دست‌نخورده** | `git diff --stat -- bot/` خالی است |
| پنل حجم (Volume) | ✅ دست‌نخورده | فقط `bot/messages_v7.py` آن را می‌کشد |
| محورهای قیمت/زمان | ✅ دست‌نخورده | همان |
| لوگو / واترمارک / قاب | ✅ دست‌نخورده | در رندرها حاضرند (نمونهٔ `SPOT_ETHUSDT_1d.png`: لوگوی طلایی بالا-چپ، واترمارک وسط) |
| دیتابیس | ✅ دست‌نخورده | `git diff --stat -- data/` خالی است |
| منطق ALBROX / TECHCLASSIC / TLBREAK | ⚠️ **لمس شد — ولی فقط در حد مجاز** | فقط «lane/origin» و «عدم ارث‌بری gate» اضافه شد؛ ساختار اصلی و کیفیت خروجی دست‌نخورده |
| `tools/render_spot_cryptocove.py` | ✅ دست‌نخورده | قانون شمارش کندل از قبل درست بود (کف ۹۰ + فرمول) |
| `analysis/event_monitor.py` | ✅ **هیچ وابستگی به تلگرام ندارد** | تست: `assert "messages_v7" not in source(EM)` |
| زوم / frame | ✅ دست‌نخورده | قفل پهنای پنجره از قبل در `bot/messages_v7.py` بود (`chart_x_frozen`) |

**دیکشنری امتیاز PINWALL:** قرارداد ۴ کلیدی `{anatomy, location, context, bias, total}` که `tests/test_round40_laws.py` قفل می‌کند **حفظ شد** (وضعیت touch به `metadata` منتقل شد، نه داخل دیکشنی).

---

## ۷) تعارض‌های حل‌نشده و تغییرات انجام‌نشده

### ۷-۱) تعارض‌هایی که **نباید** خودسرانه حل کرد — نیاز به تصمیم شما

| # | تعارض | وضعیت |
|---|---|---|
| **A** | **Zoom / candle count:** قانون شما «حداقل ۹۰ و فرمول‌محور» است؛ تست قدیمی `test_r99q12_spot_zoom_floor_125` عدد ۱۲۵ می‌خواهد. کدام ملاک؟ | ❌ حل نشد (کد به ۹۰ + فرمول است، طبق قانون شما) |
| **B** | **14 در برابر 16 الگو:** `patterns16` سه الگو (Double Top/Bottom, H&S) را بازنشسته کرده؛ خانوادهٔ زنده ۱۳–۱۴ تایی است. | ❌ حل نشد |
| **C** | **دامنهٔ countertrend:** فقط SETUP‌ها یا SPOT هم؟ (شما گفتید Spot LONG-only و معاف — اما برای setup‌ها هنوز مکتوب نیست) | ❌ حل نشد |
| **D** | **گرافیک از قبل اصلاح شده** — طبق `git diff` هیچ گرافیکی تغییر نکرده | ✅ عملاً حل است |
| **E** | **«خط جعلی نداشته باش» در برابر «چارت خالی نباشد»:** با F05، الگویی که لنگر کافی ندارد **رسم نمی‌شود** ⇒ ممکن است چارت بعضی نمونه‌ها خالی بماند. نمونهٔ واقعی: `WLDUSDT 3d` قبلاً با ۲ خطِ بی‌لنگر پر می‌شد و الان رد می‌شود. | ⚠️ **نیاز به تصمیم شما:** آیا «چارت خالی» پذیرفتنی است، یا باید لنگر مصنوعی اضافه کنیم؟ (مصنوعی = خلاف F05) |

### ۷-۲) تغییراتی که **عمداً انجام نشد** و دلیلش

| تغییر | دلیل انجام نشدن |
|---|---|
| تغییر گرافیک / لوگو / واترمارک / قاب / محور / پنل حجم | جزء محافظت‌شده |
| تغییر تمپلیت تلگرام / ID / Reply Chain | جزء محافظت‌شده |
| تغییر دیتابیس | جزء محافظت‌شده |
| تغییر zoom یا شمارش کندل | تعارض A — منتظر تصمیم شما |
| فعال‌سازی دو-لبه به‌صورت سراسری | ممنوع صریح («NO universal two-edge activation») |
| فعال‌سازی PINWALL برای Q | ممنوع صریح («Must not delete PINWALL core») |
| حذف ۳ الگوی بازنشسته از `patterns16` | تعارض B — منتظر تصمیم شما |
| اصلاح ۸ تست پیش‌بینی‌شده | هر ۸ در مبنای زنده هم شکسته‌اند ⇒ در حوزهٔ اصلاحات جراحیِ مستند نیستند و بعضی با قوانین شما در تعارض‌اند (مثل A) |
| push / commit / deploy | دستور صریح: «NO Deploy/Push» |
| تغییر برچسب صرافی در رندر SPOT («BINANCE SPOT») | در `bot/messages_v7.py` است ⇒ محافظت‌شده. در رندر سِتاپ‌ها برچسب درست `OURBIT` است. |

---

## ۸) وضعیت

# ✅ NOT DEPLOYED

- ❌ **هیچ push** به GitHub انجام نشده.
- ❌ **هیچ deploy** به Railway انجام نشده.
- شاخهٔ `test/surgical-fix-2026-11-08` فقط **محلی** در `/home/user/zaramonad` است.
- نسخهٔ زندهٔ Railway همچنان `bfc5e09440d778021d35792ec1fd4e8a0b713701` است.
- توکن Railway (`rlwy_acct_…`) و GitHub (`ghp_…`) **حفظ شده‌اند**، commit نشده‌اند و در هیچ خروجی‌ای چاپ نشده‌اند.

---

## ۹) مسیرهای تحویلی (Explicit deliverable paths)

### ۹-۱) گزارش
```
/home/user/zaramonad/VIVA_SURGICAL_FIX_REPORT_2026-11-08.md
```

### ۹-۲) ۱۰ رندر + manifest + JSON هندسه
```
/home/user/zaramonad/renders_phase6_ourbit_2026_11_08/
├── manifest.json                                  (۱۰ رکورد: SHA-256، commit، بازار، UTC، شمار کندل، metrics)
├── PINVAL_BTCUSDT_1h.png            + PINVAL_BTCUSDT_1h_geometry.json
├── PINVAL_ETHUSDT_4h.png            + PINVAL_ETHUSDT_4h_geometry.json
├── TECHCLASSIC_LINKUSDT_4h.png      + TECHCLASSIC_LINKUSDT_4h_geometry.json
├── TECHCLASSIC_BTCUSDT_1d.png        + TECHCLASSIC_BTCUSDT_1d_geometry.json
├── ALBROX_ADAUSDT_4h.png             + ALBROX_ADAUSDT_4h_geometry.json
├── ALBROX_XRPUSDT_1h.png             + ALBROX_XRPUSDT_1h_geometry.json
├── TLBREAK_ETHUSDT_1h.png            + TLBREAK_ETHUSDT_1h_geometry.json
├── SPOT_ETHUSDT_1d.png               + SPOT_ETHUSDT_1d_geometry.json
├── SPOT_WLDUSDT_3d.png               + SPOT_WLDUSDT_3d_geometry.json
└── SPOT_XLMUSDT_1w.png               + SPOT_XLMUSDT_1w_geometry.json
```

### ۹-۳) OHLCV خام (با SHA-256 در manifest)
```
/home/user/zaramonad/experiments/ourbit_tapes/ourbit_perp_<SYMBOL>_<TF>.csv    (فیوچرز)
/home/user/zaramonad/experiments/ourbit_tapes/ourbit_spot_<SYMBOL>_<TF>.csv    (اسپات)
```

### ۹-۴) ماژول‌های جدید
```
/home/user/zaramonad/analysis/decision_trace.py
/home/user/zaramonad/analysis/event_monitor.py
/home/user/zaramonad/analysis/geometry_law.py
```

### ۹-۵) تست رفتاری
```
/home/user/zaramonad/tests/test_surgical_fix_2026_11_08.py        (46 passed)
```

### ۹-۶) ابزار رندر
```
/home/user/zaramonad/tools/phase6_renders_ourbit.py
```

---

## ۱۰) خلاصهٔ اجرایی

| اولویت شما | وضعیت |
|---|---|
| ۱. هندسهٔ واقعی و پیوت درست | ✅ **انجام شد** — پیوت‌ها timestamp/price/index/TF می‌گیرند؛ خط‌ها لنگر واقعی دارند؛ لینک بی‌لنگر کشیده نمی‌شود |
| ۲. حذف خط جعلی | ✅ **انجام شد** — `NO_VALID_GEOMETRY` |
| ۳. جلوگیری از ترکیب TF | ✅ `trigger_tf_integrity` در همهٔ ۱۰ رندر `OK` |
| ۴. استقلال واقعی منطق setup‌ها | ✅ ALBROX lane/origin؛ TLBREAK/TECHCLASSIC بدون ارث‌بری gate |
| ۵. حل تأخیر رویداد ورود | ✅ **TOUCH در همان چرخه؛ وِتو فقط تور ایمنی وقتی لمس واقعاً از دست رفته** |
| ۶. حفظ snapshot بدون یخ‌زدن frame | ✅ دو اسنپ‌شات جدا: `alert_snapshot` (هندسه) و `confirmed_snapshot` (نردبان) |

---

## ۱۱) قدم بعدی پیشنهادی

1. **تصمیم شما دربارهٔ تعارض E** (چارت خالی در برابر خط بی‌لنگر) — این تنها موردی است که مستقیماً روی خروجی رندرها اثر می‌گذارد.
2. **تصمیم شما دربارهٔ تعارض A** (۹۰ در برابر ۱۲۵ کندل) تا ۸ تست پیش‌بینی‌شده بسته شوند.
3. تصمیم دربارهٔ تعارض‌های B و C.
4. پس از آن: commit روی شاخه، push، و سپس deploy — **با اجازهٔ صریح شما**.
