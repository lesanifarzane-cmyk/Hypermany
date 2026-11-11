# گزارش بررسی پذیرش و موارد باز — ۱۰ نوامبر ۲۰۲۶

**وضعیت: NOT READY.** Patch هندسه به دلیل ظهور Flag نامعتبر از پذیرش خارج است؛ این گزارش ادعای تکمیل همه اصلاحات، آماده‌بودن برای تست نهایی یا Deploy ندارد. شاخه `agent/viva-pattern-geometry-audit`، SHA مبنا `6b31e607921a50673d77c3bc3dd6f0d86737a514`. Commit جدید صفر؛ Push، Merge، Deploy، Restart، تغییر Railway، دیتابیس Production و ارسال واقعی تلگرام صفر.

## ۱. Crash

گزارش مستقل `CRASH_FORENSICS_20261110_FA.md`: آخرین deployment هر دو سرویس در بازخوانی `21:45 UTC` همچنان CRASHED بودند. بررسی لاگ همه بازه، در برش‌های زیر حد API، ۱۱ پیام startup برای هر سرویس پیدا کرد. این با راه‌اندازی مکرر سازگار است، ولی علت خروج هر process، `os._exit(1)`، پنج خطای سریع، SIGKILL، OOM و وجود علت مشترک اثبات نشده‌اند. فیلد diagnosis هنوز null است. ۱۳ هشدار HTTPError مربوط به Gemini در Production وجود داشت، بدون اثبات رابطه با Crash. متن `RAILWAY_SUPPORT_DRAFT.md` به‌روز شد؛ ارسال آن با مالک است. مدرک موردنیاز: exit code و signal، container/host termination events، OOM/cgroup و timeline هر restart برای دو instance.

## ۲. تعیین تکلیف Patch Channel و Flag

**نتیجه: Patch کنونی آزمایشی و ردشده برای پذیرش است، نه یک راه‌حل کامل.** آن را در workspace نگه داشته‌ایم تا diff و بازتولید قابل بررسی باشند؛ نباید commit یا منتشر شود.

- منبع BTC Perpetual 4h: `evidence/run_20261110_baseline/BTC_USDT_Hour4.json`، SHA256 `92a22442df81f979efdbc50facac76304ab7f707c259000022696a55b6282dff`، ۴۰۰ کندل خام و ۳۰۰ کندل تحلیل، همان داده قبلی.
- قبل از patch، فیلتر فاصله ضلع HIGH کانال را رد و نام `CHANNEL_DESCENDING` را با LOW تنها حفظ می‌کرد (`analysis/render_kit.py:885-929`). Patch جفت ناقص را حذف می‌کند.
- چرا Flag ظاهر شد؟ `analysis/render_kit.py:1117-1138` اجرای `detect_flag_pennant` را به نبود major pattern گره می‌زند. کانال تک‌ضلعی پیشین با نام major باقی می‌ماند و Flag را suppress می‌کرد؛ حذف آن اجازه می‌دهد detector Flag از قبل موجود اجرا شود. این منطق Flag را patch جدید ایجاد نکرده، اما patch باعث نمایان‌شدن آن می‌شود.
- Flag BTC: `analysis/patterns16.py:220-300` فهرست نقاط را از fractal، extrema و نقاط نزدیک envelope می‌سازد؛ `:412-420` با polyfit دو ضلع را روی آن نقاط برازش می‌کند. تمام ۶ نقطه HIGH و ۵ نقطه LOW ثبت‌شده به high/low واقعی همان کندل متصل بودند، ولی تنها ۴ HIGH و ۳ LOW در آزمون fractal مستقل ۲ چپ/۲ راست تأیید شدند. باقی نقاط ممکن است envelope یا تأییدنشده باشند؛ صرف قیمت واقعی، تماس معتبر یا Pivot تأییدشده نیست.
- با آستانه تشخیصی صریح `0.1 × ATR`، ۳ نقطه HIGH و ۲ نقطه LOW نزدیک خط خود بودند؛ استقلال زمانی کامل آنها و آستانه پذیرش اختصاصی هنوز نیازمند تأیید است. LOW حتی با این آستانه به حداقل ۳ تماس نمی‌رسد. قبل از آخرین anchor، HIGH در کندل index 288 و LOW در index 290 از داخل body عبور می‌کنند. پس این دو تقاطع صرفاً projection بعد از آخرین anchor نیستند.
- شیب‌ها HIGH=`-32.28368` و LOW=`-151.32445` قیمت/کندل هستند. در index 274 فاصله HIGH−LOW=`-42.42` و در index 299 حدود `2933.60` است؛ دو ضلع حوالی index `274.36` یکدیگر را قطع و سپس واگرا می‌شوند. با الزامات حداقل سه touch و عدم عبور body، Flag پذیرفتنی نیست. `break_x` در این خطوط وجود نداشت؛ حد واقعی breakout از این metadata قابل تعیین نیست.
- `renderer_mutation.json` قبل و بعد از `generate_chart`، هندسه metadata همان candidate را در یک اجرای ایزوله مقایسه کرد و در آن اجرا اعداد/نوع metadata تغییر نکردند؛ این آزمایش، عدم refit در همه مسیرهای renderer یا تطبیق همه خطوط واقعاً رسم‌شده در PNG را اثبات نمی‌کند. candidate و سطوح آن آزمایشی‌اند و یک هشدار واقعی نیستند.
- داده GRT 4h و DASH 1d همان run قبلی در `detailed_geometry_after.json` با anchor، تماس در آستانه تشخیصی، عبور body تا/پس از آخرین anchor ثبت است. برای GRT ضلع HIGH کانال در indices 178 و 181 پیش از آخرین anchor تقاطع دارد؛ DASH نیز چند تقاطع در خطوط ثبت‌شده دارد. باید هندسه، نقش breakout و روش شمارش در هر نمونه جداگانه پذیرفته یا رد شوند.
- داده مستقل جدید در `evidence/run_20261110_independent`: ETH Perpetual 4h، XRP Perpetual 1d، BTC Spot 4h و ETH Spot 1d با raw response و SHA/URL/UTC در manifest. درخواست SOL Perpetual 1h پاسخ فاقد `data` داشت و ناموفق ثبت شده است. MEXC Spot یک منبع عمومی مستقل است و معادل اثبات مسیر fetch Production نیست.
- با همان داده مستقل، generic `render_kit.detect_patterns` روی BTC Spot قبل از patch یک کانال تک‌ضلعی و بعد از patch `TRENDLINE` و `FLAG_BULL` بازگرداند؛ آن Flag در شمارش خام دو تقاطع body مجموعاً داشت. روی ETH Perpetual 4h و ETH Spot 1d، wedge دوخطی با ترتیب به‌ترتیب ۸ و ۳ تقاطع خام مشاهده شد؛ این شمارش‌ها تمام بازه x0..x1 را شامل projection/breakout احتمالی می‌کنند و به تنهایی verdict نهایی شکست هندسی نیستند. نتایج before/after در فایل‌های `geometry_before.json` و `geometry_after.json` همان run ذخیره است.

## ۳. تصاویر و هندسه خانواده‌ها

دو تصویر جدید BEFORE و AFTER مورد اشاره مالک و تصویر مرجع ZEC در پیوست این پیام یا `/home/user/uploads` موجود نبودند. تصاویر ساخته‌شده در دور قبل برای candidate آزمایشی بودند و آنها را جایگزین تصاویر مالک فرض نمی‌کنیم. بدون آن دو تصویر، تنظیمات واقعی، dataset و شناخت run مربوط، بازتولید دقیق همان دو screenshot و Difference معتبر ممکن نیست. تصاویر آزمایشی موجود فقط به عنوان شواهد محدود باقی می‌مانند.

پوشش الگوها:
| خانواده | مدرک واقعی این نوبت | وضعیت |
|---|---|---|
| Channel نزولی | BTC Perpetual و BTC Spot generic detector: تک‌ضلعی baseline؛ GRT: دو ضلع با تقاطع ثبت‌شده | نقص تک‌ضلعی بازتولید؛ پذیرش همه حالات انجام نشده |
| Wedge نزولی | ETH Perpetual و ETH Spot: دو ضلع با شمارش خام تقاطع | نیازمند تفکیک اعتبار/Break/Projection و بررسی نام |
| Wedge صعودی | نمونه واقعی مستقل معتبر تهیه نشده | INSUFFICIENT EVIDENCE |
| Triangle متقارن/صعودی/نزولی | نمونه واقعی مستقل کامل تهیه نشده | INSUFFICIENT EVIDENCE |
| Channel صعودی | نمونه واقعی مستقل معتبر تهیه نشده | INSUFFICIENT EVIDENCE |
| Flag صعودی | BTC Perpetual: واگرایی، تقاطع و کمبود تماس LOW | FAIL برای پذیرش هندسی نمونه |
| Flag نزولی و Pennant دو جهت | نمونه واقعی مستقل معتبر تهیه نشده | INSUFFICIENT EVIDENCE |

تست‌های موجود جمع‌آوری‌شده بر اساس نام شامل wedge، triangle، channel، flag و pennant هستند، و در pytest ایزوله اجرا شده‌اند؛ این به معنی تحقق پوشش تصویری/داده واقعی جداگانه برای هر خانواده نیست.

## ۴. استقلال Setupها و دو بازار

| Setup | شواهد مسیر و وضعیت پذیرش |
|---|---|
| PINWALL / PINVAL / LEGACY | `setups_experimental.py:1068` detector پایه، `:1558-1562` enrich render، `:1573-1600` کیفیت را به candidate پایه اضافه می‌کند. registry آن را PINVAL و display legacy توصیف می‌کند. مسیر entry/SL/TP، lifecycle، عکس و تلگرام به طور کامل به صورت مجزا بازتولید نشده؛ INSUFFICIENT EVIDENCE. |
| PINWALL QUALITY | تابع `detect_pinwall_quality` در `:1664-1698` base را صدا می‌زند و candidate اختصاصی می‌سازد، اما لیست `PINWALL_QUALITY_DETECTORS` در `:1701-1705` خالی است؛ `_active_detectors` در `setups_v7.py:1463-1467` آن لیست خالی را اضافه می‌کند. همچنین `scan_setups :1605-1613` در صورت حضور Q، PINVAL هم‌جهت را deduplicate می‌کند. لاگ Production دارای شناسه PINWALLQ است، اما منشأ و اینکه صدور جدید بوده یا پردازش رکورد قدیمی بدون trace کامل نامعلوم است. استقلال مورد نظر مالک تأیید نشده؛ INSUFFICIENT EVIDENCE. |
| ALBROX | detector و registry `setups_experimental.py:1712`, `setup_engines.py:40-45`، confirmation در `quality_engine.py`؛ تست end-to-end جداگانه واقعی هنوز تکمیل نشده. |
| TLBREAK | `setups_experimental.py:335`, `setup_engines.py:24-29`, state branch `quality_engine.py:1733-1741`؛ تست end-to-end جداگانه واقعی هنوز تکمیل نشده. |
| TECHCLASSIC | detector registry `setup_engines.py:17-22`, فعال‌سازی `setups_v7.py:1474-1477`؛ برخی مسیرها با ALBROX و guard مشترک‌اند طبق `:1468-1473` و باید جداگانه trace شوند. تست end-to-end جداگانه واقعی هنوز تکمیل نشده. |

`engine_perp.analyze` در `analysis/engine_perp.py` برای چهار brand از یک هسته `viva_geometry` و سیاست مشترک استفاده می‌کند؛ در داده واقعی ETH Perpetual 4h هر چهار brand خروجی SHORT با همان entry/stop/target بازگرداندند. این یک آزمایش عمومی این adapter است، نه اجرای detector و lifecycle واقعی هر setup و نه اثبات صحت سیگنال یا ارسال. PINWALL QUALITY در brands این adapter تعریف نشده است. نتایج خام در `market_engine_results.json`.

در دو داده واقعی MEXC Spot، `engine_spot.analyze` حالت جهت DOWN و `actionable_long=false` برگرداند، نه موقعیت Short اجرایی. این فقط دو نمونه بدون معامله است؛ تست SHORT منفی و entry/SL/TP برای همه شاخه‌ها و Spot Production کامل نیست. `analysis/engine_spot.py:132-169` LONG را صرفاً در breakout صعودی مجاز و شکست نزولی را هشدار توصیف می‌کند. استقلال کامل Spot/Perp و هر پنج setup اثبات نشده است.

## ۵. MTF، Smart Zoom، Lifecycle و پیام

- `owner_tf` در جست‌وجوی فایل‌های `analysis` و `bot` به‌عنوان متادیتای عمومی یافت نشد؛ نشت TF با این جست‌وجو نه اثبات و نه رد می‌شود. `render_kit.py` inventory HTF zone دارد. آزمون منفی واقعی برای هر object و freeze lifecycle همچنان لازم است.
- جدول `analysis/candle_counts.py` و `render_kit.py` محدودیت‌های ثابت دارند؛ آزمایش کامل spanهای ۴۰، ۷۰، ۹۰، ۱۰۰، ۱۱۰، ۱۲۰، ۲۵۰ و ۳۰۰ و تضمین نمایش کامل ساختار انجام نشده است.
- Pivot/Anchor/سه تماس در نمونه BTC Flag بررسی شد؛ همه خانواده‌ها و renderer نهایی پوشش ندارند. متریک دقیق برای سه dataset اولیه در `detailed_geometry_after.json` ثبت شد.
- قالب Telegram، Unique ID، reply chain، ترتیب image-first و text-first در کد تغییر نکرده‌اند؛ regression انتهابه‌انتها با mock مستقل هر setup و سازگاری قیمت chart/message هنوز انجام نشده است. تعارض image-first/text-first بدون تصمیم مالک تغییر نکرد.

## ۶. Cache، Pytest و Compile

تست `tests/test_r99q33_axis_tags.py` با fixture محلی فایل تست، cache را پیش و پس از هر test پاک می‌کند؛ هیچ منطق محصول یا assertion تغییر نکرد و cache Production غیرفعال نشد. با mock صرف fetch خارجی و شبکه مسدود، چهار تست فایل **۴ PASS** شدند. علت قبلی: در اجرای متوالی cache تصویر برمی‌گرداند اما تست `Figure.savefig` جدید انتظار داشت.

کل Pytest با network مسدود و mock endpointهای خارجی بازار و DB/Telegram غیرفعال در محیط ایزوله:
- baseline قبلی: **۱۶۱۳ PASS، ۱ FAIL، ۱ SKIP**، ۸۳٫۶۰ ثانیه؛
- patch هندسه پیش از ایزوله‌کردن cache تست: **۱۶۱۴ PASS، ۱ FAIL، ۱ SKIP**، ۷۴٫۹۶ ثانیه؛
- وضعیت فعلی: **۱۶۱۵ PASS، ۰ FAIL، ۱ SKIP**، ۹۴٫۰۶ ثانیه؛ skip از قبل موجود در `tests/test_pattern_engine.py:169` به علت flag محیط است و برای سبزکردن اضافه نشده. ۵۴۰۴ warning نیز ثبت شد.

این مقایسه از فایل‌های `full_before.log`, `full_after.log`, `full_after_axis_isolation.log` است. mockها باعث می‌شوند این نتیجه با تست واقعی همه setupها برابر نباشد. `pip check` و Compile فایل‌های تغییرکرده موفق، `git diff --check` موفق.

## ۷. منابع و هزینه

داده مستند قبلی شامل لاگ scan Production با `242.6s`, `venue_req=888`, `route_hits=809`, `tape_syncs=792` و نمونه Sandbox با ۹۰۸ پیام bypass-fetch در بازه بازگردانده‌شده است؛ دومی شمارش پیام لاگ است نه شمارش درخواست یکتا. شمارنده‌ها ممکن است بازه/تجمع متفاوت داشته باشند. `main.py:3974-3975,4064` و `combined_service.py` threadهای منطقی را نشان می‌دهند، نه تعداد واقعی runtime در تمام لحظات. تعداد واقعی render، تکرار، retry و هزینه مستند ۲۴ساعته هنوز معلوم نیست؛ دستیابی به ۱۵ سنت یا کاهش هزینه اثبات نشده است. هیچ متغیر یا منبع Railway تغییر نکرد.

## ۸. Diff، مشکلات باز و تصمیم مالک

Diff کامل شامل فایل‌های tracked و untracked: `complete_changes.diff`. تغییرات:
1. `analysis/render_kit.py`: patch آزمایشی هشت خطی؛ **از پذیرش خارج** تا مسئله Flag و کل geometry حل شود.
2. `tests/test_geometry_single_edge_regression.py` و `tests/fixtures/ourbit_BTC_USDT_4h_20261110.json`: آزمون داده ثابت.
3. `tests/test_r99q33_axis_tags.py`: fixture پاک‌سازی کنترل‌شده cache فقط در تست، بدون تضعیف assertion.

موارد اولویت‌دار باز: دلیل واقعی Crash با Railway؛ اعتبار هر Flag/Pennant پس از canonical detection، حداقل تماس و بدنه، در کنار رفع ریشه‌ای کانال ناقص؛ استقلال هر پنج setup و Spot/Perp؛ کامل‌کردن owner_tf و تمام آزمون‌های zoom؛ regression هندسی و تصویری/تلگرام؛ هزینه و شمارش واقعی. Patch فعلی قبول نهایی نیست و هیچ Commit جدید وجود ندارد.

**سؤال دقیق مالک درباره تعارض:** آیا PINWALL QUALITY باید همواره به‌عنوان یک خروجی/هشدار مستقل با Unique ID و lifecycle مجزا تولید شود، یا استقلال آن فقط در detection/scoring و حفظ هویت کافی است و انتشار همچنان همراه PINWALL پایه باشد؟ وضعیت فعلی `PINWALL_QUALITY_DETECTORS=[]` و dedup موجود با هر دو تفسیر به یک شکل سازگار نیست؛ بدون مشخص‌کردن قرارداد انتشار و جلوگیری از veto، تغییر routing مجاز و قابل دفاع نیست.

**اطلاعات موردنیاز:** بارگذاری دوباره تصویر مالک BEFORE و AFTER و تصویر مرجع ZEC، و در صورت امکان داده، timestamp/TF، ابعاد و تنظیمات run هر تصویر؛ پاسخ Railway Support درباره termination. 
