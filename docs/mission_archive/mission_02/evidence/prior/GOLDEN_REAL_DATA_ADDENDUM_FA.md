# مکمل تصحیح Golden — OHLCV واقعی Binance و بازپخش محدود

این سند بخش H گزارش اصلی را **به‌روزرسانی می‌کند**: در زمان نگارش آن گزارش API عادی Binance خطای 451 داد، اما بعداً مخزن عمومی آرشیو `data.binance.vision` بدون نیاز به credential قابل دریافت بود. بنابراین این پنج تصویر دیگر صرفاً به دلیل 451 فاقد OHLCV تاریخی نیستند. ۵۱ فایل ZIP واقعی spot با URL، زمان دریافت، وضعیت و SHA256 در `binance_public/manifest.json` آرشیو شد؛ ۳ فایل BTC 4h از اوت تا اکتبر 2026، ۶ فایل ETH 1d از مه تا اکتبر 2026 و ۴۲ فایل PEPE 1w از مه 2023 تا اکتبر 2026، همگی HTTP 200. این OHLCV نه تصویر مصنوعی است و نه به‌خودی‌خود Golden دقیق در زمان screenshot.

## روش و محدودیت مهم

با استفاده از زمانی که از header تصویر خوانده شد (timezone گزارش‌شده تصویر UTC+5، نیازمند تأیید بصری) فقط کندل‌هایی انتخاب شدند که **زمان بسته‌شدنشان پیش از زمان انتشار تصویر** بوده است. کندل جاریِ آن لحظه عمداً از ورودی detector حذف شد؛ آرشیو فقط OHLCV **نهایی** کندل را می‌دهد نه high/low/close همان لحظه. مثلاً R1 کندل جاری `2026-09-21 08:00Z` با open=81720.01 در آرشیو تطبیق دارد، اما final high=85299.87 و close=84887.19 مربوط به ساعت بعدی است و جایگزین مقدار زنده تصویر نیست. timestamps آرشیو microseconds هستند و به UTC تبدیل شدند. هر CSV آماده‌سازی‌شده، بازه، تعداد، SHA256، کندل جاری نهایی و نتیجه اجرای مستقل در `binance_replay_results_raw.txt` است؛ URLها و hash فایل‌های مبنا در manifest. اسکریپت `binance_replay.py` با socket مسدود، روی baseline و بدون DB و Telegram اجرا شد.

این مقایسه **تحلیل خروجی موتور قبل از بسته‌شدن کندل تصویر است، نه بازتولید Golden کامل یا before/after تغییر محصول**. قاب ۳۰۰ کندل آخر برای BTC و کل محدوده دریافت‌شده تا سقف ۳۰۰ برای ETH/PEPE انتخاب شده؛ لزوماً با viewport CryptoCove همسان نیست. از این نتایج به‌تنهایی درباره شکست/اعتبار نهایی الگو، صحت تصویری کامل یا تأیید کندل live حکم ندهید.

| مرجع | ورودی spot واقعی بسته | `render_kit.detect_patterns` مستقیم؛ جهت LONG، `log_axis=True` | `engine_spot.best_pattern` مستقل | تفسیر |
|---|---|---|---|---|
| R1 BTC 4h | ۳۰۰ کندل، تا 21 Sep 04:00 UTC | TRIANGLE_ASCENDING دو ضلع، TRENDLINE، RANGE | CHANNEL_FLAT | مرجع مستطیل است؛ `CHANNEL_FLAT` نزدیک خانواده افقی است ولی تطبیق دقیق و breakout اثبات نشده. |
| R2 BTC 4h | ۳۰۰ کندل تا 6 Oct 08:00 | TRIANGLE_ASCENDING دو ضلع، TRENDLINE، RANGE | TRIANGLE_ASCENDING | هم‌نامی با مرجع، بدون تطبیق عددی anchorها و کندل جاری، Golden PASS نیست. |
| R4 BTC 4h | ۳۰۰ کندل تا 7 Oct 08:00 | TRIANGLE_ASCENDING دو ضلع، RANGE | TRIANGLE_ASCENDING | تصویر هنگام کندلِ در حال شکست است؛ تشخیص ساختار تا قبل از آن تأیید bullish بعد از close را اثبات نمی‌کند. lifecycle و close بعدی باید در آزمایش جدا replay شوند. |
| R5 ETH 1d | ۱۷۳ کندل بسته | WEDGE_RISING، TRENDLINE، RANGE | CHANNEL_ASCENDING | تصویر از خط صعودی و support افقی سخن می‌گوید؛ لازم است مختصات خطوط و تماس‌ها جدا بررسی شود، برچسب‌ها اثبات تطابق نیستند. |
| R6 PEPE 1w | ۱۷۹ کندل بسته | WEDGE_FALLING و RANGE | CHANNEL_DESCENDING | تفاوت دو مسیر روی ورودی بسته فعلی؛ تشخیص افتراقی به پنجره، anchors و معیارهای استقلال تماس نیاز دارد. |

برای R3 داده OKX، نتیجه و محدودیت در گزارش اصلی بخش H و `okx_replay_results.json` آمده است. هیچ PNG جدیدی برای تطبیق با Golden ساخته نشده و تصویرهای ورودی دست‌نخورده‌اند.

## باقیمانده برای Golden دقیق

1. زمان دقیق screenshot، UTC offset، تنظیم Log/linear و نام دقیق بازار Spot/Perp روی تصویر تأیید شود؛ عکس‌ها Binance و OKX را نشان می‌دهند ولی تأیید market type ضروری است.
2. بازسازی OHLCV کندل در حال تشکیل تا timestamp تصویر از trades یا klines با TF ریزتر همان صرافی؛ در نبود داده ریز برای همان لحظه، جزئیات intrabar unknown بماند. هیچ OHLCV نهایی نباید با داده لحظه snapshot اشتباه شود.
3. ساخت ورودی ثابت به همراه dataset hashes، timestampهای مرجع و نقاط دقیق دستی، اجرای detector و renderer قبل/بعد، مقایسه هندسه و lifecycle و identity، به‌ویژه R4 بعد از close. آستانه انطباق قبل از بررسی از مالک/مرجع و کالیبراسیون تعیین شود؛ بدون آن Golden PASS صادر نشود.
