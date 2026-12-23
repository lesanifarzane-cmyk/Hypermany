# 🧭 هندآف سشن ۲۰۲۶-۱۲-۱۸ (فاز ۲ — Smart Money: money block + bypass + charts + zones + junk-block)

> **مالک:** وحید لسانی — پروژه VIVA SIGNALS PRO / Hypermany
> **شاخه:** `arena/8a0420c2-hypermany` (از `7ea0047` مبنا)
> **فایل قوانین:** `docs/RULES_VIVA_HYPERMANY_FA.md` (§۶۵ ضمیمه‌ی ۲۰۲۶-۱۲-۲۴)

---

## ۱. کاری که در این سشن انجام شد (Phase 2)

### ۱.۱ money block (مدیریت سرمایه) — ۲۰۲۶-۱۲-۲۴
- `smart_money/position_money.py` **بازنویسی شد**:
  - ورود به دو ناحیه: **۶۰٪ ناحیه‌ی زنده + ۴۰٪ ناحیه‌ی امن/e2** (ورود ۶۰٪ + ۴۰٪)
  - خروج به سه هدف: **۶۰٪ در TP1 / ۲۰٪ در TP2 / ۲۰٪ در TP3** (فرمت تازه، پیش از آن
    ۵۰/۳۰/۲۰ بود)
  - بخش مدیریت سرمایه **فقط فارسی** (Persian-only money section)
  - `money_block_section` در کارت (VSM + spot) حفظ می‌شود (حذف نشده)
  - exit_plan / total_pnl / hit_money_line / close_money_lines — تست‌شده
- نتیجه: `tests/test_position_money_20261222.py` — سبز

### ۱.۲ 60-scan bypass (volume-ignite) — ۲۰۲۶-۱۲-۲۴
- `smart_money/volume_ignite.py`: وقتی رشد ۵m + تراز (net_buy.close + depth alignment)
  → **confirming مستقیم** (`bypass`) بدون label، بدون ۶۰ اسکن، با کد تازه
- **Suppression window**: هر نماد فقط یک بار در پنجره تأیید می‌شود (`bypass_confirmed_ms`) —
  tick‌های بعدی داخل همان پنجره label/burst/double-confirm ندهد
- `set_label_chart_id` + `set_label_msg_id` — برای نگهداری label و chart
- تست: `tests/test_volume_ignite.py` — 39 پاس

### ۱.۳ charts-first برای کارت‌های غیر-اسپات — ۲۰۲۶-۱۲-۲۳/۲۴
- `smart_money/simple_chart.py` (جدید): `render_candlestick_png` — رندر ۵m candlestick
  تاریک + live price dashed line + right-axis tag — **بدون متن روی کندل‌ها** — با
  Matplotlib Agg — استوار (هر خطا → None صادق)
- `smart_money/volume_ignite.py`: `chart_publish` kwarg + `_make_chart` + `_publish_card`
  — چارت بعنوان **پیام ریشه**، متن کارت به‌عنوان **reply زیر چارت**؛ on success:
  `label_chart_id` + `label_msg_id` از همان چارت؛ سقوط → text-only fallback
- `smart_money/runtime.py`: `_chart_publish` lambda — `publisher.send_chart(png, caption)`
  (chart) → `publisher.send(text, reply_to_message_id=chart_id)` (text) — chart-first برای
  Volume-ignite **فقط** — **نه Spot** (قانون مالک)
- `_confirm` قبل از publish، هر دو label_chart_id + label_msg_id را delete می‌کند
- `_post_review_card` نیز از `_publish_card` می‌گذرد (چارت-first)
- ChartRenderer برای VSM — **پیش‌تأیید‌شده**
- Spot **text-only** (قانون مالک) — هیچ چارت/پُتو‌ای — تغییرات chart-first در
  `spot_hunter.py` **اعمال و سپس لغو شد** (2026-12-23 برگشت به text-only)

### ۱.۴ حجم تکمیل‌شده 5m+1m فقط — ۲۰۲۶-۱۲-۲۴
- `transparency_section(sym)` در `volume_ignite.py` — در **راس هر کارت** (VSM + spot
  + innovation) — فقط ۵m + ۱m (از burst/registry)؛ absence صادقانه (هیچ‌گا همواره
  ریاکاری نشده)
- innovation card: خطوط `حجم موتورش تقوں` داخلی (حجم ۲ ساعته/میانه حجم قبلی (۲ ساعته))
  از سِکشن حجم تکمیل‌شده حذف شدند؛ خودش ۲ ساعته به عنوان label خودش نگه‌داری شد
- **Spot card**: خط `حجم کل ۲ ساعته` حذف شد — ساختاری‌های ۲ ساعته باقی ماند
- innovation card: EARLY_IGNITION (۵m) / BOTTOM_ACCUM/VOLUME_IGNITION/TOP_DUMP (۱۵m)
  نگه‌دارنده شدند — حذف فقط 2h

### ۱.۵ zone module (انباشت/توزیع) — ۲۰۲۶-۱۲-۲۴
- `smart_money/zone_module.py` (جدید): `detect_zones(bars, price, direction)` —
  هندسه خالص — swing points، نواحی وزن‌دار؛ فقط پشتیبانی و مقاومت (support/resistance)،
  نواحی انباشت/توزیع — بدون جعل‌سازی؛ هم‌حضور برای همیشه (EMPTY → NEUTRAL)
- `flow_engine.py`: زون انباشت/توزیع در کارت futures (VSM) — عنوان/support/resistance/اطمینان/
  volume_share
- `spot_hunter.py`: زون در کارت اسپات (بستر LONG، چون اسپات فقط LONG) — اطمینان + حمایت/مقاومت
- تست: `tests/test_zone_module_20261224.py` — ۵ پاس

### ۱.۶ junk-block + قطع کامل موتور volume-ignite — ۲۰۲۶-۱۲-۱۸
- **ریشه‌ی مشکل (>۴۰۰۰ کارت مزخرف $35–$28K):**
  ۱) کف دلاری ۵m قابل دور زدن بود (`quiet_usd` خیلی کم → escape hatch — حذف شد)
  ۲) فیلتر خلوص کم‌بازده (meme/leveraged/low-credibility از دست می‌رفت)
- `observe_5m`: `usd_vol < min_window_usd` → رد بدون escape hatch ($۳۰K floor همیشه)
- `_scan_5m` فیلتر سفت: `_LOW_CREDIBILITY_SPOT_BASES` (میم/tap-to-earn/collapsed) → رد
  + plates meme/fan/assess/airdrop/tappable → رد + بقیه قانون خلوص ۵۷
- **۱.۶.۰ قطع کامل موتور volume-ignite (حکم مالک ۲۰۲۶-۱۲-۱۸):** موتور Volume-Ignite
  **کامل و دقیق قطع** شد — نه فقط SPOT lane بلکه INNOV هم:
  - `smart_money/runtime.py`: starter `_maybe_start_volume_ignite()` **حذف** شد
    (از حلقه‌ی workers)؛ روش نگه‌داری شده `_maybe_start_volume_ignite()` فقط سخت‌ترین
    guard است — هیچ lane، هیچ آلارم، هیچ burst، هیچ launcher دیگر آن را اجرا نمی‌کند.
  - innovation zone (`smart_money/ourbit_innovation.py`) یک موتور **مستقل** است
    (OurbitInnovationWorker)؛ دست‌نخورده و زنده است — کارت‌های نوآوری/فهرست-آنونس
    آن جریان جدید را می‌بازد، مستقل از volume-ignite.
  - `smart_money/volume_ignite.py` فایل باقی می‌ماند (تست‌ها و helpers کامل باقی‌اند) ولی
    **هیچ lane یا فعال‌سازی آن را اجرا نمی‌کند**.
  - ZEC unit fix: `_row_token_24h` token-only keys فقط، `_row_usd_24h` USD-only keys فقط
    (fallback توکن↔USD ممنوع) — کد 651K tokens/78K$ اصلاح شد.

## ۲. سیم‌کشی (fixes در runtime)
- `smart_money/runtime.py`: **volume-ignite کاملاً قطع شد** (starter حذف + guard سخت)
- `smart_money/volume_ignite.py`: unit fix + تست unit separation
- `smart_money/spot_hunter.py`: text-only + zones + live + (5m/1m completed-volume از
  موتور volume-ignite که دیگر زنده نیست → خالی/absence صادقانه)

## ۳. تست‌ها و کامیت
- 40 تست volume-ignite + 45 spot-hunter + 5 zone + position_money + futures_flow
  + live_price + golden + innovation (all green — ~330 total)
- Commits: `f07ff9b` (phase-2) + `91db4d5` (junk-block) + این هندآف

## ۴. چه اتفاقی افتاده و چه نباید فراموش شود
- **تولید از release نمی‌آید** — Railway فقط روی برنچ `release` + dispatch صریح
  `DEPLOY` deploy می‌کند؛ اصلاحات در شاخه نشانی‌دهی `arena/8a0420c2-hypermany`؛
  بدون release deploy، production هنوز با قدیمی/بالغ اجرا می‌شود
- **SPOT channel دیگر فقط Spot Hunter است** (فرمت جدید، zone در ENTRY ZONE،
  زنده/قیمت/امتیاز انباشت) — **موتور volume-ignite کاملاً قطع شده**؛ هیچ کارت
  volume-ignite‌ای نباید از SPOT یا INNOV بیاید
- **Innovation zone** (`ourbit_innovation.py` — OurbitInnovationWorker) مستقل از
  volume-ignite و همچنان زنده است (کارت‌های نوآوری/فهرست-آنونس — نه volume-ignite)؛
  **حجم تکمیل‌شده volume-ignite وابسته به موتور کشته‌شده** — هر اوراق سنتی مستقیماً
  از helpers موجود در volume_ignite (absence) خالی است
- **Charts**: چارت فقط برای VSM — spot text-only؛ volume-ignite (چارت‌مسدل موتور
  قطع شده) دیگر چارت نمی‌فرستد

## ۵. اندازه‌گیری و دقیقاً چه باید نگریسته شود در جلسه‌ی آینده
- تست‌ها: `tests/test_volume_ignite.py tests/test_phase2_spot_hunter.py tests/test_zone_module_20261224.py tests/test_position_money_20261222.py tests/test_futures_flow_engine.py tests/test_golden_signal_and_dedup.py tests/test_live_price_render_contract.py tests/test_runtime_futures_flow_restore_20261223.py tests/test_phase3_ourbit_innovation.py`
- اجرا: `python3 -m pytest tests/... -q` (سبز)
- بررسی live: کانال اسپات باید **فقط** کارت‌های Spot Hunter (فرمت جدید) ببیند؛
  Innovation zone (OurbitInnovationWorker) مستقل زنده است؛ **volume-ignite** هیچ ردی
  در production ندارد
- **دستور مالک ۲۰۲۶-۱۲-۱۸ (اجباری):** اگر production همچنان کارت volume-ignite ارسال کند
  (نباید — کد قطع شده است)، بررسی کنید که **deployment** به شاخه‌ی این سشن رسیده باشد
  (release/dispatch صریح). در آن شرایط کانال Production قدیمی است؛ این اصلاحات عملاً
  در Production فعال نمی‌شوند مگر با release؛ به مالک اطلاع دهید.
