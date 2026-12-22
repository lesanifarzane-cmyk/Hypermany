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
