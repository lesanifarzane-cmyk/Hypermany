# گزارش فوری Crash و Baseline — ۱۰ نوامبر ۲۰۲۶

## وضعیت واقعی Railway — فقط‌خواندنی

| سرویس | آخرین Deployment | SHA | وضعیت | آخرین به‌روزرسانی UTC | instanceها |
|---|---|---|---|---|---|
| Production / Zaramonad1 | `06f69f90-207a-4386-8224-27b5b72a67b2` | `6b31e607921a50673d77c3bc3dd6f0d86737a514` | CRASHED، deploymentStopped=true | 2026-11-10 16:23:58.601 | تنها instance فهرست فعال: CRASHED |
| Sandbox / Zaramonad1-sandbox | `b31e7821-2077-4f1f-b59e-db84d777f88e` | `c69d6216a8eec66563261e96e99308a7a54285e7` | CRASHED، deploymentStopped=true | 2026-11-10 04:12:47.454 | تنها instance فهرست فعال: CRASHED |

در `activeDeployments` هیچ deployment دیگری برای این دو سرویس فهرست نشده است. deployment قبلی Production با SHA `bfc5e09…` وضعیت REMOVED دارد؛ نباید آن را instance سالم فرض کرد. فهرست executionهای قابل بازیابی API برای هر دو خالی بود.

## ترتیب شواهد
- رخدادهای هر دو deployment نشان می‌دهند snapshot، build، ساخت container، healthcheck و configure network در زمان deploy اولیه تکمیل شده‌اند. Sandbox ساعت 23:14 UTC روز ۹ نوامبر و Production ساعت 23:20 UTC آن روز healthcheck اولیه را گذرانده‌اند؛ هر دو ساعت‌ها بعد Crash شده‌اند. این موضوع تمام restartها یا شکست healthcheck پس از startup اولیه را نفی نمی‌کند.
- آخرین لاگ در Production ساعت 16:23:35.349 UTC، یک رکورد عادی LINE_WATCH بود؛ آخرین لاگ Sandbox ساعت 04:12:45.325 UTC، `Publish bypass-fetch ok` بود. در دو دقیقه پایانی، ترتیب لاگ‌ها بررسی شد؛ آخرین رویدادها خود علت کشنده را نشان نمی‌دهند.
- Sandbox در ثانیه‌های قبل چند بار `Telegram message skipped: missing TELEGRAM_TOKEN or target chat id` و `Stage-B post failed` ثبت کرده است. این یک مشاهده runtime است، نه اثبات علت Crash؛ ممکن است ناشی از پیکربندی ایزوله آن باشد.
- Railway برای هر دو `diagnosis` را null برگرداند. در نمونه اولیه هزار رکورد آخر هر سرویس، الگوهای متداول traceback، ModuleNotFoundError و OOMKilled مشاهده نشدند؛ این جست‌وجو جامع کل تاریخچه یا معادل exit-code نیست.
- نمونه متریک یک‌دقیقه‌ای در ۴۵ دقیقه نزدیک توقف Production حدود ۰٫۵۲ تا ۰٫۷۰ GB حافظه نشان داد؛ داده Sandbox در ۴۰ دقیقه نزدیک توقف حدود ۰٫۲۴ تا ۰٫۶۲ GB بود. سقف گزارش‌شده هر دو حدود ۱ GB بود. نقطه آخر نزدیک توقف Production حدود ۰٫۶۷ GB و Sandbox حدود ۰٫۴۷ GB بود؛ این مقادیر میانگین/نمونه‌اند و جهش کوتاه و OOM را قطعی رد نمی‌کنند. درخواست sample rate یک و ۱۵ ثانیه‌ای از API با BAD_USER_INPUT رد شد.

**نتیجه:** نخستین علت، آخرین خطای کشنده، exit code، OOM/event runtime، علت مشترک یا متفاوت دو سرویس هنوز قابل اثبات نیست. برای ریشه‌یابی قطعی، خروجی read-only رویدادهای runtime/container و termination reason/exit code مربوط به شناسه‌های فوق از Railway یا پشتیبانی آن لازم است. بدون شواهد، تشخیص قطعی داده نمی‌شود.

## بررسی کد startup
- `combined_service.py:14-16`: import `waitress` و dashboard در startup؛ `:30-42` بارگذاری lazy اسکنر از `main`؛ `:45-74` supervisor با backoff و `os._exit(1)` پس از پنج خطای سریع؛ `:77-92` یک thread اسکنر و Waitress.
- `dashboard/app.py:10-12,42-61` importهای DB، راه‌اندازی push tailer و تلاش برای initialization دیتابیس در import. اینها مسیرهای قابل بررسی‌اند؛ شواهد موجود آنها را علت این Crash معرفی نمی‌کند.
- `requirements.txt` دارای `six>=1.16,<2` است. در venv تمیز Python 3.13.16 محلی، نصب requirements، `pip check` و import `mplfinance._utils` و six 1.17.0 موفق بودند؛ این تست، محیط Python 3.11 Production را بازتولید کامل نمی‌کند و علت Crash فعلی را تعیین نمی‌کند.

## Baseline محلی — SHA `6b31e607921a50673d77c3bc3dd6f0d86737a514`
- Compile: موفق.
- Pytest در محیط بدون credential و با ممنوعیت network آغاز شد؛ پس از حدود ۱۰ دقیقه به دلیل کندی/تلاش‌های retry شبکه متوقف شد: **1166 passed، 1 failed، 1 skipped**، اجرا ناقص و سایر تست‌ها نامعلوم. شکست `tests/test_r99q33_axis_tags.py::test_two_near_levels_do_not_stack_on_each_other` با `IndexError` هنگام انتظار capture تصویر رخ داد و لاگ همان مورد تلاش‌های شبکه مسدودشده را نشان می‌دهد؛ تعیین اینکه اشکال محصول است یا اثر محیط تست نیازمند بازاجرای ایزوله دقیق است. فایل `baseline-pytest.log` حاوی خروجی است.
- از API عمومی Ourbit برای سه مجموعه OHLCV پرپچوال جدید و مستقل، هر کدام ۴۰۰ کندل، داده دریافت و فایل خام، SHA256، URL و زمان دریافت در `evidence/run_20261110_baseline/manifest.json` ذخیره شد؛ اینها جایگزین شواهد مفقود گزارش قبلی نیستند.
- اجرای `analysis.render_kit.detect_patterns` روی ۳۰۰ کندل آخر: BTC 4h یک `CHANNEL_DESCENDING` با فقط یک خط تولید کرد. در `analysis/render_kit.py:885-929` فیلترها ممکن است یکی از دو خط را حذف کنند اما نام دوخطی را حفظ کنند؛ با داده تازه این رفتار واقعاً مشاهده شد. این مشکل مستقل از علت Crash است.
- آزمون خام تقاطع نقطه خط با body در خروجی detector برای BTC، GRT و DASH تعدادی تقاطع محاسبه کرد؛ جزئیات در `geometry.json`. `x1` ممکن است شامل projection/break باشد، بنابراین این شمارش‌ها بدون تفکیک دوره معتبر و شکست، به‌تنهایی حکم نهایی درباره همه تقاطع‌ها نیستند.
- `analysis/render_kit.py:819-827` در صورت `NONE` بودن classification، fallback گوه را بر اساس کاهش ساده فاصله دو خط تولید می‌کند و `:533-559` در صورت `NONE` ماندن نتیجه قانون، نام اولیه را حفظ می‌کند. این مسیر بالقوه برای اختلاف نام/هندسه مهم است؛ بازتولید اختصاصی مورد گزارش GRT و تعیین سهم هر مسیر هنوز لازم است.
- `analysis/viva_tlbreak.py:420-439` guard بدنه اجازه tolerance مبتنی بر ATR و تا دو خروج از envelope را می‌دهد؛ این شرط برابر با سنجش دقیق intersection خط و بدنه نیست. محدوده پس از آخرین pivot نیز نیازمند تفکیک خط معتبر و projection است.
- `analysis/render_kit.py:605-615` پیکربندی render را با `min_touches=2` تنظیم می‌کند؛ تطبیق با قانون حداقل سه برخورد خط نهایی نیازمند آزمون lifecycle و تمایز provisional/final است.
- `analysis/candle_counts.py` دارای جداول ثابت شمارش بر اساس TF است و `analysis/render_kit.py:1303-1311` پنجره fitting را با آن می‌بُرد؛ تطبیق کل مسیر Smart Zoom با قانون جدید کف ۹۰ و بدون سقف ثابت هنوز کامل نشده است.
- `analysis/render_kit.py:1490-1496` متادیتای HTF zones را برای setup مجاز محاسبه می‌کند؛ صرف وجود آن اثبات رسم روی TF دیگر نیست و renderer باید جداگانه ردیابی شود. جست‌وجوی فعلی در فایل‌های analysis و bot هیچ `owner_tf` نیافت؛ این عدم وجود به‌تنهایی جای تست نشت را نمی‌گیرد.

## وضعیت تغییرات و مرحله بعد
- شاخه محلی: `agent/viva-pattern-geometry-audit`؛ diff پروژه خالی، تعداد commit جدید صفر، push/deploy/merge صفر.
- طبق تأکید مالک بر روشن‌شدن Crash پیش از تغییر کد، هیچ patch ایجاد نشده است. ممیزی کامل setupها، Spot، Perpetual، lifecycle، رندر و Telegram، تصاویر، regression کامل و ریشه Crash هنوز باز هستند. هزینه ۲۴ ساعته و صرفه‌جویی محاسبه نشده است.
- وضعیت انتشار: **NOT READY**.
