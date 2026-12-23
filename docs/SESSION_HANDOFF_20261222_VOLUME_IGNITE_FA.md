# 🧭 هندآف سشن ۲۰۲۶-۱۲-۲۲ (حجم تکمیل‌شده — یک‌کد + سه‌سطح هدف + فیلتر خلوص + purge)

> این هندآف جدا و جدید است؛ هندآف ۲۰۲۶-۱۲-۱۹ دست‌نخورده می‌ماند.
> فایل قوانین: **`docs/RULES_VIVA_HYPERMANY_FA.md`** (بخش ۶۲ ۲۰۲۶-۱۲-۲۲ افزوده شد).
> مالک: وحید لسانی — پروژه VIVA SIGNALS PRO / Hypermany.

---

## ۱. کاری که امروز انجام شد

### ۱.۱ موتور حجم تکمیل‌شده (`smart_money/volume_ignite.py`)
- **یک کد / پنجره ۶۰ دقیقه‌ای:** پنجرهٔ یک کد — `_sym state` دارای `burst_seq` و
  `label_msg_id`؛ تا پایان پنجره هیچ کد تازه/کارت تکراری ساخته نمی‌شود (کد سرایی
  `VIVA-HYMY-I{base[:3]}{seq:03d}` — فرمت تازه).
- **confirm secondary threshold:** `burst_tick` secondary = `5.0 * quiet_1m`
  (همتای راست‌دست `CONFIRM_RATIO_1M = 5.0`).
- **تأیید ۵ دقیقه‌ای:** `mark_burst_confirmed_5m` (تأیید همان پنجرهٔ یک‌کد —
  نه کد تازه) در مسیر ARM ۵ دقیقه‌ای (`_scan_5m` → payload با `burst_active=True`).
- **کارت تأیید با سه سطح هدف:** `targets(ratio)` + `target_price` + `target_lines`؛
  `_tier_for(ratio)` → (BASE/GOLDEN/HIGH, درصد کل, golden_badge)؛
  `_format_confirm` به‌صورت واقعی (قیمت لایو + 🎯 TP1/2/3) ساخته می‌شود.
- **delete/replace کارت:** تأیید با همان کانال/ترد — کارت label حذف و کارت تأیید
  با همان کد/شناسه در همان کانال قرار می‌گیرد (`_confirm` + `delete_message` در
  `SimpleChannelPublisher`).

### ۱.۲ فیلتر خلوص (قانون ۵۷) سفت‌شده برای موتور حجم تکمیل‌شده
- `_scan_5m` گیت `is_pure_crypto_spot_asset(base, exclude_megacaps=True)` بر هر رد
  اعمال می‌کند (جی/فان‌توکن/استیبل/سهام/NFT/RWA/… همیشه رد).
- **HOMEUSDT / AIOZUSDT:** استثناء صریح مالک — پروژه‌نیمی کریپتویی خالص‌اند؛
  **فیلتر خلوص نمی‌گیرند**.
- هم‌زمان در `flow_engine.py` / `ourbit_innovation.py` / `spot_hunter.py` گیت
  `is_pure_crypto_spot_asset` سفت است؛ همان انتظار در حجم تکمیل‌شده اعمال شد.

### ۱.۳ سیم‌کشی runtime (`smart_money/runtime.py` + `smart_money/telegram.py`)
- `SimpleChannelPublisher.delete_message` برای حذف MESSAGE زنده (کتابخانه
  `SimpleChannelPublisher` = همان کانال؛ بدون تغییر قنوات CHANNELS).
- `IgnitionEngine` حالا `delete=` دریافت می‌کند و runtime آن را می‌سازد
  (DELETE شد، SEND و RECREATE: `send_text` مقدار msg_id می‌دهد؛ `delete` با همان
  lane حذف می‌کند).

### ۱.۴ doc/قوانین به‌روز (قانون ۵۷ + قانون ۶۰/۶۱/۶۲)
- قانون ۵۷: top-۱۲۰۰ (`flow_engine.py` / `spot_hunter.py` / `ourbit_innovation.py`)؛
  قانون ۱۵ همیشه فعلی top-۱۲۰۰ است.
- §۶۲ RULES: پنجرهٔ یک‌کد + سه سطح هدف + فیلتر خلوص + HOME/AIOZ استثناء +
  پاک‌سازی کانال زنده.

## ۲. پس از ادغام/استقرار باید انجام شود

- **حذف پیام‌های غیرکریپتو از کانال‌های زنده** (Google/SOLAX/Nvidia و امثال آن‌ها) —
  نیاز به توکن تولید در زمان عملیات؛ این هندآف اعلام می‌کند که توکن در ENV است و
  عملیات باید با مالک/کامیوننت انجام شود. کد دیگر هیچ سطر غیرکریپتو به کانال
  نمی‌فرستد.
- **بازهٔ «۱۰–۱۵×»** (ضمیمه ۶۲): اگر مالک بازهٔ «۱۰–۱۵×» را تغییر دهد، فقط دو
  ثابت (`GOLDEN_TIER_MIN_RATIO` و `HIGH_TIER_MIN_RATIO` — فعلاً ۷.۰ و ۱۰.۰)
  کافی است.

## ۳. وضعیت تست‌ها

- `tests/test_volume_ignite.py`: **۲۵ سبز** (پنجرهٔ یک‌کد، کد منحصربه‌فرد
  per-symbol، delete/replace، سه سطح target).
- تست‌های شبکه زنده: در این سشن اجرا نمی‌شوند ( offline gates).

---

---

## ۴. ضمیمهٔ ۲۰۲۶-۱۲-۱۸ — بلاک کارت‌های مزخرفه (Owner complaint: بیش از ۴۰۰۰ کارت)

### ریشه‌ی رخداد
کارت‌های «مزخرف» با حجم‌های $35–$22,767 (meme، leveraged، collapsed، wrapped،
کم‌اعتبار ــ DOGELONMARS، LUNC، ETHW، SOXLG، VON، ZHIPUG، GNO، NAKA) به کانال اسپات
می‌رسیدند. دو شکاف زمینه‌ای وجود داشت:

1. **کف دلاری ۵m قابل دور زدن بود:** «اگر میانهٔ آرام خیلی کم باشد، کف اعمال نشود» —
   باعث می‌شد $35 یا $451 با ×٣٠٠×ِ نسبت به میانهٔ $15 با هم به label عبور کند.
   **حذف شد.** کف $30K **همیشه** اعمال می‌شود.
2. **فیلتر خلوص کم‌بازده بود:** `is_pure_crypto_spot_asset` فقط لیست‌های explicit را
   می‌شناخت؛ نوع داده‌ای venue (meme/fan/assess/airdrop، کم‌اعتبار) از دست می‌رفت
   و میم‌ها (LUNC) هم از رد نمی‌شد.

### تغییرات اعمال شده (`smart_money/volume_ignite.py`)
- `observe_5m`: `usd_vol < min_window_usd` → رد (بدون escape hatch)
- `_scan_5m`: پیش از کلید‌گذاری، (۱) base در `_LOW_CREDIBILITY_SPOT_BASES` → رد،
  (۲) plates meme/fan_token/fan-token/fantoken/assess/tap_to_earn/tappable/airdrop → رد،
  (۳) بعداً همان قانون خلوص ۵۷ + min_window_usd.
- Innovation zone (`ourbit_innovation.py`) **دست‌نخورده** — آن فقط برای نوآوری، می‌تواند
  میم/نوآوری را ببیند (قانون مالک).

### تست‌ها
- `tests/test_volume_ignite.py::test_junk_tokens_never_label`
- `tests/test_volume_ignite.py::test_unconditional_dollar_floor_blocks_tiny_quiet_baseline`
- `tests/test_volume_ignite.py::test_junk_plates_never_label`

### نکته‌ی عملیاتی مهم
این اصلاحات در **شاخه arena/8a0420c2-hypermany** هستند. تولید (Railway) فقط در **برنچ
release** + dispatch صریح deploy منتشر می‌شود (workflow `railway-deploy.yml`).
تا استقرار به release نرسد، کانال‌های production هنوز با کم‌بازده/قدیمی کار می‌کنند؛
در فاز کنونی نمی‌توان بدون dispatch صریح مالک، deploy را فعال کرد.

---

## ۵. ضمیمهٔ ۲۰۲۶-۱۲-۱۸ (مالک اُِرِژ>) — قطع کامل موتور Volume-Ignite + ZEC unit fix

> **حکم مالک ۲۰۲۶-۱۲-۱۸ (بالاترین اولویت، اجباری):** موتور **Volume-Ignite**
> **کامل و دقیق قطع** شود؛ فقط فرمت و قوانین جدید اجرا شود. دلیل: کانال SPOT
> (حجم تکمیل‌شده) کارت‌های اشتباهی می‌فرستاد (حجم‌های سرسام‌آور برای توکن‌های
> مزخرف، واحدهای tokens/USD متناقض، بدون منبع از Ourbit، و مصرف سنگین CPU در
> Railway).

### چه چیزی قطع شد
- `smart_money/runtime.py`: `_maybe_start_volume_ignite` **حذف کامل** شد —
  نسخه‌ی بدون هیچ راهی از starterها؛ روش نگه‌داری شده فقط یک guard سخت است
  («owner kill») و تابعی اجرا نمی‌شود.
- دیگر lane SPOT روی volume-ignite وجود ندارد — کانال اسپات فقط کارت‌های
  **Spot Hunter** (فرمت جدید: 5m/1m/زون/قیمت زنده/امتیاز انباشت/USD) می‌بیند.
- Innovation Zone (`ourbit_innovation.py` — OurbitInnovationWorker) همچنان زنده است
  (نسخه مستقل، غیر از volume-ignite).
- `smart_money/volume_ignite.py` هنوز فایل است (برای تست‌ها و helpers) ولی **کار اجرا نمی‌کند**.

### ZEC unit fix (`smart_money/volume_ignite.py`)
- **ریشه‌ی suspected mismatch:** `_row_token_24h` زمانی token را از «تاولی توکن» و
  USD را از کلید `quote_volume`/`turnover_24h` تشخیص می‌داد — یعنی عدد توکن ممکن بود
  از یک کلید USD برگردانده شود (651K tokens نمایش داده می‌شد در حالی که حجم واقعی
  USD جایش بود / بالعکس).
- **رفع:** token فقط از کلیدهای token-only (volume_base/volume_24h/volume24h/
  base_volume/...) و USD فقط از کلیدهای USD-only (volume_quote/quote_volume/
  turnover_24h/turnover24h/...) خوانده می‌شوند؛ fallback از توکن → USD ممنوع.
- **تست جدید:** `tests/test_volume_ignite.py::test_token_usd_unit_separation_yec_regression`

### نتیجه‌ی تست‌ها
- `tests/test_volume_ignite.py`: 40 passed
- مجموعه کامل card renderers: 170 passed (volume_ignite + phase2 + zone +
  position_money + golden + live_price + runtime_futures + innovation + futures)
