# دستور دائمی و دست‌به‌دست‌شدن پروژه VIVA — بسته GPT

**شناسه:** `GPT_20261111T181230Z`؛ **زمان ایجاد:** 2026-11-11 18:12:30 UTC؛ **مخزن:** `lesanifarzane-cmyk/Zaramonad1`؛ **مبنای محلی:** `6b31e607921a50673d77c3bc3dd6f0d86737a514`؛ **شاخه آماده ارسال:** `agent/handoff-gpt-20261111-181230`.

## دستور با اهمیت بالا به تمام عامل‌های انسانی و AI

۱. **پیش از شروع هر کار و پس از دریافت هر دستور جدید**، ابتدا تمام قوانین، دستورات مالک، handoffهای قبلی، گزارش‌های لازم، مستندات، فایل‌های منبع و تصاویر مرجع مربوط را از ابتدا تا انتها بخوان و با وضعیت واقعی repo، شاخه‌ها، worktreeها، staged/unstaged و سرویس‌ها تطبیق بده. آن‌ها را در تمام مراحل کار رعایت و تعارض/کمبود را صریح ثبت کن. صرف وجود این سند یا خلاصه حافظه جای خواندن منابع را نمی‌گیرد. تصمیم جدید و صریح مالک را با حدود اختیار و ثبت تاریخ نسبت به قوانین قبلی بررسی کن؛ در تعارض مبهم سؤال بپرس.

۲. قبل از هر اصلاح repo، code یا patch، SHA، شاخه و تغییرات همه worktreeهای قابل دسترس را ثبت و از کار دیگران حفاظت کن؛ هیچ فایل را کورکورانه overwrite/reset/revert نکن. برای تغییرات محیط ایزوله و تست بازتولیدپذیر بساز. بعد از هر تغییر قبل از commit/push، diff کامل، تست‌ها، عوارض و ریسک را بررسی و گزارش کن. **Commit، Push، Merge، Deploy و اقدامات Railway نیازمند مجوز صریح و جداگانه مالک برای همان اقدام و مقصد هستند**؛ مجوز یک عملیات، مجوز بقیه نیست.

۳. بعد از هر مرحله، گزارش، دستورات، تست‌ها، فایل‌های شواهد، فایل‌های ضروری بعدی و patchها را در یک بسته با شناسه، ساعت UTC، manifest و hash آماده کن. انتقال بسته به remote فقط با مجوز صریح همان عملیات؛ پس از Push، SHA commit، نام branch و path آن را در handoff ثبت و با read-back مستقل بررسی کن. محتوای محرمانه، token، password، environment value یا URL حاوی credential هرگز در گزارش، بسته، Git config یا لاگ قرار نگیرد.

۴. پس از اینکه مالک فایل‌ها را دریافت کرد و *نسخه سالم و قابل بازیابی از همه موارد مهم* وجودش با hash تأیید شد، از مالک برای دامنه پاک‌سازی مجوز بگیر و فقط موارد موقت مشخص‌شده و متعلق به خودت را پاک کن. نه فایل کاربر، نه تغییرات سایر agentها، نه Git/worktree و نه تنها نسخه شواهد را خودسرانه حذف نکن. موفقیت download کاربر یا آزاد شدن فضای رابط Arena را بدون تأیید و ابزار مناسب ادعا نکن. بعد از دستور جدید، پیش از عملیات در صورت دسترسی و مجوز، فضای موقت را بررسی و پاک‌سازی ایمن را برنامه‌ریزی کن؛ پاک‌سازی نباید باعث از دست رفتن شواهد یا توقف کار قابل انجام شود.

۵. استنتاج استاتیک با رفتار runtime فرق دارد؛ تست اجرا نشده PASS نیست؛ اعداد و هزینه و علت Crash بدون شواهد ادعا نشود. هر agent باید محدودیت ابزار، عدم دسترسی و میزان انجام مأموریت را صریح اعلام کند. این فایل دستور داخلی پروژه برای جلسات بعدی است؛ فقط پس از دسترسی و خواندن آن در جلسه بعد اثر عملی دارد و جایگزین کنترل دسترسی یا تضمین خودکار حافظه نیست.

## ترتیب خواندن الزامی برای ادامه این پروژه

1. `rules/VIVA_AGENT_HANDOFF_RULES_v1.3.0_2026-11-10.md`، `rules/VIVA_SIGNAL_RULES_CHECKLIST_v1.2.0_2026-11-09.json`، `rules/VIVA_TEST_HANDOFF_v1.2.0_2026-11-09.md`، `rules/report (1).md` و `rules/دستور عالی GPT برای ۱۶هندسه شماتیک با منبع TMGM.txt` را کامل بخوان.
2. `reports/DEEP_AUDIT_REPORT_FA.md` و سپس **مکمل تصحیح‌شده** `reports/GOLDEN_REAL_DATA_ADDENDUM_FA.md` را بخوان؛ مکمل، بخش Golden گزارش اصلی را اصلاح می‌کند چون آرشیو عمومی Binance بعدها پیدا شد.
3. `reports/PATTERN_17_CARDS_FA.md`, `reports/UNIT_TEST_REPORT_FA.md`, `reports/probe_*_results.json`, `reports/targeted_pytest.log`, `reports/static_call_inventory.json` و scripts مربوط را بخوان. AST inventory فهرست نام است، نه اثبات runtime.
4. همه شش تصویر مستقل `reference_images/` را با `reports/image_sha256.txt` تطبیق بده؛ تصویر PNG هفتم نمای تجمیعی همان شش تصویر است. `reports/binance_replay_results_raw.txt`, `reports/binance_public/manifest.json`, داده CSV، فایل‌های OKX و اسکریپت replay را بررسی کن. SHA256 هر فایل این بسته در `SHA256SUMS.txt` ثبت شده است.
5. اسناد Crash و بازیابی `reports/STARTUP_TIMELINE_FORENSICS_FA.md`, `reports/CRASH_FORENSICS_20261110_FA.md`, `reports/SANDBOX_RECOVERY_PLAN_FA.md`, `reports/RAILWAY_SUPPORT_DRAFT.md` را همراه `archives/crash_archive_20261110.zip` مطالعه کن. علت Crash اثبات نشده؛ Draft Support ارسال نشده؛ Production را بدون مجوز عملیاتی دست نزن.
6. `reports/ACCEPTANCE_REPORT_20261110_FA.md`, `reports/ENGINEERING_STATUS_FA.md` و `archives/pattern_mission_evidence.zip` را برای تاریخچه، نسخه قوانین، reference library و scope کامل بازبینی کن. `patches/complete_changes.diff` مربوط به تغییرات محلی قبلی و شامل patch هندسه **ردشده** است؛ `patches/MISSION_FINAL_DIFF.patch` مستندسازی مأموریت قبلی است. هیچ کدام را به معنی پچ پذیرفته‌شده تلقی یا خودسرانه اعمال نکن.
7. `archives/DEEP_AUDIT_01_EVIDENCE.zip` کپی اصلی بسته گزارش Deep Audit است. فایل‌های آن در `reports/` نیز برای مطالعه مستقیم استخراج شده‌اند. `reports/repo_baseline.txt` و `repo_final_status.txt` وضعیت گذشته‌اند نه وضعیت امروز؛ gitdir worktree گذشته در snapshot آن زمان ناموجود بوده است.

## نقاط بحرانی و gateها

- Deep Audit وضعیت `NOT READY` دارد. پروب‌های قطعی به ناسازگاری موضعی در `geometry_law.body_cross_count` و شمارش dictionary points در `pattern_law.pair_metrics` رسیده‌اند؛ اثر Production هنوز اثبات نشده. تست گروهی baseline: 61 passed, 1 failed با توقف پس از اولین شکست؛ تمام تست‌ها پاس نشده‌اند.
- ۱۶ خانواده با DOUBLE TOP و DOUBLE BOTTOM جدا یعنی ۱۷ کارت. شواهد Spot و common detector یکسان نیستند؛ برخی مسیرهای pivot-only در common بازنشسته‌اند. مستقل بودن PINWALL و PINWALL QUALITY خواست صریح مالک است، اما registry و تاریخچه موجود با آن در تعارض است؛ تعریف را حدس نزن.
- همه هندسه مطابق دستور باید log بررسی شود؛ لاگ هدف صرفاً evidence است و Entry/SL/TP واقعی تا مجوز مالک تغییر نکند. معمای `VIVA_LOG_FIT_OFF`، رفتار تست موجود، confirmation/MTF/projection، فایل‌های محافظت‌شده و تست‌های قدیمی را با گزارش و مجوز صریح مدیریت کن. هویت چارت و Telegram/ID/reply chain محفوظ.
- Spot فقط LONG اجرایی؛ bearish توضیحی. هیچ سیگنال یا پترن ساختگی، خط تک‌ضلع جعلی، اطلاعات آینده یا انطباق Golden اثبات‌نشده ارائه نکن.
- از تصاویر مرجع دقیق و OHLCV همان exchange/timeframe استفاده کن؛ منابع Binance/OKX بسته، کندل‌های بسته هستند و کندل در حال تشکیل لحظه screenshot را اثبات نمی‌کنند. Golden PASS تا تطبیق دقیق داده/زمان/render و محاسبات نباید اعلام شود.
- Sandbox و Production در گزارش قبلی CRASHED گزارش شدند؛ این وضعیت تاریخی است. به Railway فقط read-only مگر مجوز صریح. هیچ restart، redeploy، variable، database یا Telegram عملیاتی بدون تأیید؛ اجرای Sandbox ممکن است خودکار side effect داشته باشد.

## انتقال این بسته

این نسخه ابتدا در یک clone محلی ایزوله و شاخه اختصاصی ساخته شد؛ هر ادعای موجود بودن روی remote باید با Push موفق و read-back تأیید شود. متادیتای واقعی انتقال بعد از انجام عملیات در گزارش جلسه ثبت می‌شود؛ این سند SHA commit نهایی را پیشاپیش جعل نمی‌کند.
