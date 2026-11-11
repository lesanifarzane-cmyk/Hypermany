# گزارش یکپارچه پیشرفت فنی — VIVA Signals Pro

**وضعیت: NOT READY — کار کامل نشده است.** تاریخ: ۱۰ نوامبر ۲۰۲۶. مخزن `lesanifarzane-cmyk/Zaramonad1`، SHA مبنا `6b31e607921a50673d77c3bc3dd6f0d86737a514` و شاخه محلی `agent/viva-pattern-geometry-audit`. هیچ Commit، Push، Merge، Deploy، Restart یا تغییر پیکربندی Railway انجام نشده است.

## ۱. Crash

جزئیات و جدول تفصیلی در `CRASH_SUPPLEMENT_FA.md`؛ پیش‌نویس رسمی پشتیبانی در `RAILWAY_SUPPORT_DRAFT.md`. هر دو آخرین deployment و تنها instance فهرست‌شده در activeDeployments در وضعیت CRASHED و stopped بودند. healthcheck اولیه هر دو در روز قبل تکمیل شده و هر دو ساعت‌ها بعد متوقف شده‌اند. علت واقعی، exit code، signal، علت OOM احتمالی و رویدادهای runtime میزبان در داده قابل دسترسی دیده نشد؛ null بودن diagnosis و نبود نشانه در نمونه لاگ به معنی نبود این حوادث نیست. علت مشترک ثابت نشده است. مقدار حافظه نمونه‌برداری یک‌دقیقه‌ای زیر سقف بود و OOM لحظه‌ای را رد نمی‌کند. متن درخواست Support آماده است اما ارسال نشده است. هیچ اقدام عملیاتی بر سرویس‌ها انجام نشده است.

## ۲. ریشه تست شکست‌خورده

- `tests/test_r99q33_axis_tags.py:52-68`: helper با جایگزینی `Figure.savefig` انتظار دارد هر بار Figure جدید ثبت شود و سپس `figs[-1]` را می‌خواند.
- `bot/messages_v7.py:3281-3293`: ابتدا داده زنده بررسی و سپس تصویر cache خوانده می‌شود؛ cache hit بایت PNG را قبل از `savefig` برمی‌گرداند. `:2252-2281` کلید بر اساس signal، حالت، تایم و قیمت است و دو تست این فایل همان ورودی را تولید می‌کنند؛ `:2310-2320` کش را نگهداری می‌کند.
- بازتولید در دو process با شبکه مسدود و تنها fetch بیرونی `data.fetcher.get_klines` mock شده: آزمون موردنظر به‌تنهایی **۱ PASS**؛ اجرای تست قبلی و سپس این آزمون **۱ PASS، ۱ FAIL** با همان IndexError. این وابستگی ترتیب و فرض capture تست را ثابت می‌کند؛ هیچ assertion تست تغییر نکرد. شکست به خودی خود اثبات overlap یا خرابی رندر محصول نیست. مسیر fetch باعث retry کند در اجرای قبلی بود، نه علت اصلی IndexError بازتولیدشده.

## ۳. بازتولید BTC و اصلاح محدود

- داده خام Ourbit Perpetual BTCUSDT 4h در `evidence/run_20261110_baseline/BTC_USDT_Hour4.json` با SHA256 `92a22442df81f979efdbc50facac76304ab7f707c259000022696a55b6282dff`، ۴۰۰ کندل، زمان دریافت و endpoint در manifest ثبت شده است. نمونه تازه و مستقل است و جای داده گزارش قبلی را نمی‌گیرد.
- baseline با ۳۰۰ کندل آخر: `CHANNEL_DESCENDING` با یک خط LOW. trace اجرایی `btc_filter_trace.json` نشان می‌دهد جفت ابتدا دو ضلع داشت؛ فیلتر فاصله از قیمت در `analysis/render_kit.py:892-894` ضلع HIGH را حذف کرد، ضلع LOW نگه داشته شد و حلقه `:905-929` با وجود یک ضلع، نوع اصلی را حفظ کرد. بنابراین mismatch واقعی است، نه صرفاً سوءتعبیر screenshot. در این نمونه حذف ناشی از فیلتر فاصله است نه dedup.
- مسیر fallback در `analysis/render_kit.py:819-827` اگر classifier خروجی NONE بدهد، با شرط ساده کاهش فاصله wedge می‌سازد؛ `_law_stamp` در `:533-559` اگر classifier مجدد NONE بدهد نام قبلی را حفظ می‌کند. این مسیر بالقوه نقص است؛ نسبت دادن نمونه GRT گزارش قدیمی به آن بدون fixture همان اجرا مجاز نیست. Triangle/Wedgeهای تک‌ضلع و تأثیر breakout/projection هنوز مستقل و کامل بازتولید نشده‌اند.
- تست `tests/test_geometry_single_edge_regression.py` با fixture خام و کنترل SHA قبل از تغییر FAIL شد؛ بعد از تغییر PASS شد.
- تغییر تنها در `analysis/render_kit.py` است: اگر یک جفت پس از فیلتر ناقص شود، خروجی آن جفت منتشر نمی‌شود و رزرو dedup همان جفت بازگردانده می‌شود. این محدود و fail-closed است؛ بدنه‌ها، projection، MTF و سایر منطق‌ها را اصلاح نمی‌کند.
- **ریسک باز:** بعد از حذف کانال ناقص، منطق ازپیش‌موجود `detect_flag_pennant` در `:1117-1138` در همان BTC یک FLAG_BULL دوخطی برگرداند که پیش‌تر به علت وجود کانال suppress شده بود. هر دو ضلع آن در شمارش ساده هر کدام یک تقاطع body در بازه ۲۶ کندلی دارند؛ باید دوره اعتبار، شکست و اصالت آن مستقل بررسی شود. تا آن زمان patch برای انتشار تأییدشده نیست و نمی‌توان ادعا کرد هیچ خط مصنوعی/نامعتبر ایجاد نمی‌شود.
- خروجی عددی قبل/بعد در `geometry_before.json` و `geometry_after.json`. شمارش خام body intersection تمایز کامل خط معتبر و projection/breakout ندارد و verdict پذیرش نیست.
- تصاویر مقایسه‌ای `btc_before.png` و `btc_after.png` با همان OHLCV و renderer واقعی و یک candidate آزمایشی ساخته شدند؛ Entry/TP/SL در این harness مقادیر آزمایشی‌اند، نه یک سیگنال واقعی. renderer می‌تواند هندسه/metadata را هنگام رندر تغییر یا بازتولید کند؛ این PNGها به تنهایی اثبات یکسانی geometry detector و renderer یا تطابق با تصاویر گزارش قبلی نیستند.

## ۴. جدول ممیزی مسیرها و Setupها

| مسیر | شواهد و وضعیت |
|---|---|
| PINWALL / PINVAL | registry در `analysis/setup_engines.py:31-38,47-49` PINWALL را lane مستقل بازنشسته و PINVAL را فاقد zone معرفی می‌کند؛ این با خواسته فعلی برای استقلال PINWALL و اولویت zone تعارض دارد. بدون تعیین تاریخچه و تصمیم مالک بازسازی خودسرانه مجاز نیست. تست واقعی مستقل کامل نشده است. |
| PINWALL QUALITY | همان registry صراحتاً می‌گوید PINWALLQ صادر نمی‌شود؛ اما `analysis/quality_engine.py:840` و مسیرهای دیگر هنوز به PINWALLQ اشاره دارند. موجودبودن reference اثبات فعال‌بودن lane نیست؛ تست واقعی مستقل و بررسی lifecycle لازم است. |
| ALBROX | `analysis/setup_engines.py:40-45` detector مستقل و zone مجاز را ثبت می‌کند؛ مسیرهای runtime و تأثیر سایر gateها نیازمند trace واقعی جداگانه‌اند. |
| TLBREAK | registry در `:24-29` detector اختصاصی دارد؛ `quality_engine.py:1733-1741` شاخه state machine خاص را نشان می‌دهد. استقلال سرتاسری و confirmation واقعی هنوز تأیید نشده است. |
| TECHCLASSIC | registry در `:17-22` detector را ثبت کرده؛ `quality_engine.py:875-882` رفتار shared pure-break را توضیح می‌دهد. استقلال کامل detection، render و lifecycle اثبات نشده است. |
| Spot | `analysis/spot_engine.py:423-455,1008-1087` مسیر scan و ساخت candidate با direction=LONG را نشان می‌دهد. `SHORT` در اسامی timeframe می‌تواند به افق کوتاه‌مدت اشاره کند نه معامله short. پوشش منفی کل مسیرهای اجرایی و OHLCV واقعی Spot هنوز کامل نیست. |
| Perpetual | داده واقعی Perpetual در BTC/GRT/DASH با TFهای 4h و 1d جمع شد؛ اینها تست مستقل پنج setup یا چرخه واقعی confirmation نیستند. |
| Pivot/Trendline | `analysis/render_kit.py:605-615` برای renderer تنظیم min_touches=2 دارد؛ قانون نهایی سه برخورد و provisional نیاز به تفکیک اجرایی دارد. `analysis/viva_tlbreak.py:420-439` به جای آزمون دقیق هر تقاطع، tolerance مبتنی بر ATR و تعداد تخطی را لحاظ می‌کند. |
| TF ownership | `analysis/render_kit.py:1490-1496` inventory زون HTF می‌سازد؛ صرف تولید inventory اثبات رسم نیست. جست‌وجوی owner_tf در analysis/bot نتیجه نداد؛ باید منبع و مالکیت همه objectها و مصرف آنها در renderer تست شود. |
| Zoom | `analysis/candle_counts.py` جداول ثابت برای TFها دارد؛ `analysis/render_kit.py:1303-1311` از پنجره ثابت استفاده می‌کند. رعایت قانون پویا و همه spanهای درخواستی اثبات نشده است. |
| Lifecycle/Telegram | `bot/messages_v7.py:9443-9469` و `:9543-9570` شاخه‌های متفاوت render و fallback دارند؛ متن و منطق دست‌نخورده‌اند. `:9567-9570` text-first پس از سه شکست chart را توضیح می‌دهد که با قانون جدید image-first تعارض ظاهری دارد؛ نیازمند trace و تصمیم مالک، بدون تغییر عجولانه. |

## ۵. مصرف و شواهد عملیاتی

- در بازه `2026-11-10 15:00:16–16:23:35 UTC`، ۱۳۸۴ لاگ Production دریافت شد. در یک scan ثبت‌شده `242.6s`، `detected=163`, `new=0`, `errors=0` و counters ثبت‌شده `venue_req=888`, `route_hits=809`, `tape_serves=937`, `tape_syncs=792`, `candles_dl=157360` بودند. counters می‌توانند تجمعی یا متعلق به بازه اجرایی خود باشند، نه لزوماً هزینه همان یک scan؛ بدون تحلیل reset از جمع زدن آنها پرهیز شود.
- نمونه لاگ Sandbox به سقف API خورد: ۵۰۰۱ رکورد طی حدود `03:44:34–04:12:45 UTC`، شامل ۹۰۸ پیام `Publish bypass-fetch` و ۳۲ پیام حاوی retry. این تعداد پیام لاگ است، نه تعداد یکتای درخواست HTTP یا شکست و نه آمار کامل بازه. منشأ تکرار، وضعیت lifecycle و هزینه نیازمند trace است.
- code: `data/fetcher.py:126-137,168-190,249-255,388,490-530` دارای counters، tape و cache است؛ `use_cache=False` عمداً sync می‌کند. `bot/messages_v7.py:2252-2320` کش شش تصویر و `:1923` قفل render دارد. `main.py:3974-3975` حداقل threadهای monitor و realtime، و `:4064` مسیر thread Spot را نشان می‌دهد؛ `combined_service.py` علاوه بر آنها scanner thread و Waitress دارد. تعداد کامل threadهای در حال اجرای production و تعداد واقعی PNGهای رندرشده در بازه از داده موجود تعیین نشده است.
- API در بازه ۲۴ساعته اعداد aggregate usage برگرداند اما واحد و scope دقیق آنها از پاسخ به تنهایی معلوم نبود؛ عدد دلاری واقعی/مقایسه قبل و بعد یا تحقق هدف ۱۵ سنت از آن نتیجه‌گیری نشده است. برای هزینه قطعی، line item و دوره صورتحساب یا متریک دارای واحد و scope روشن لازم است.

## ۶. تست‌ها

- Python 3.13.16؛ venv تمیز، نصب requirements و `pip check` موفق، `six==1.17.0` و import `mplfinance._utils` موفق. محیط Production در اسناد 3.11.9 است؛ همسانی کامل runtime اثبات نشده.
- Compile پایه و فایل‌های تغییرکرده موفق؛ `git diff --check` موفق.
- کل pytest با network مسدود و endpointهای خارجی market mock‌شده: **قبل ۱۶۱۳ PASS، ۱ FAIL، ۱ SKIP**؛ **بعد ۱۶۱۴ PASS، ۱ FAIL، ۱ SKIP**. شکست مشترک تست axis فوق است؛ یک PASS اضافی تست جدید است. نتایج آزمایش واقعی market/API یا پذیرش پنج setup نیستند.
- تست‌های جراحی موجود به‌علاوه تست جدید: **۶۵ PASS**. مجموعه هدفمند قبل/بعد با mock اشتباه `get_klines` در تست خود cache، ۹ شکست مصنوعی یکسان داشت؛ پس تست cache بدون آن mock جداگانه اجرا شد و **۹ PASS قبل و ۹ PASS بعد**. این سابقه حذف نشده است.
- تست‌های حقیقی همه TFها و هر پنج setup و Spot، visual regression دقیق، انطباق ورود/SL/TP، مالکیت MTF، پیام‌ها و عدم تولید هندسه مصنوعی همچنان کامل نشده‌اند.

## ۷. فایل‌ها، Diff و گام‌های باقی‌مانده

فایل تغییرشده: `analysis/render_kit.py` (۸ خط اضافه). فایل جدید تست: `tests/test_geometry_single_edge_regression.py`؛ fixture جدید: `tests/fixtures/ourbit_BTC_USDT_4h_20261110.json`. Git diff stat استاندارد فایل‌های untracked را شامل نمی‌کند. هیچ commit جدیدی وجود ندارد و SHA مبنا تغییر نکرده است.

اولویت‌های باقیمانده پیش از پذیرش patch یا release:
1. دریافت خروجی تشخیصی container از Railway و تکمیل RCA هر دو Crash؛ تشخیص مشترک یا جداگانه فقط با شواهد.
2. بررسی FLAG_BULL تازه ظاهرشده و تضمین عدم ایجاد الگوی فاقد اعتبار یا تقاطع غیرمجاز؛ کنترل همه مراحل پس از حذف/کاهش ضلع، نام canonical و geometry renderer.
3. آزمون‌های مستقل wedge/triangle/channel/flag، فریم و projection، چند dataset واقعی با همان پیش/پس و ذخیره log/PNG/hash.
4. حل تعارض مستندات و registry درباره PINWALL، PINWALL QUALITY و زون‌ها با مالک؛ بررسی پنج setup و دو بازار به طور مستقل، نه تعمیم نتایج تست عمومی.
5. تست‌های owner_tf، Smart Zoom در spanهای ۴۰، ۷۰، ۹۰، ۱۰۰، ۱۱۰، ۱۲۰، ۲۵۰ و ۳۰۰، Pivot و ۳ touch، lifecycle و entry/SL/TP.
6. regression گرافیکی و exact Telegram/ID/reply-chain با mock ایمن، بدون ارسال واقعی؛ بررسی تعارض متن-اول و image-first.
7. استخراج اعداد واقعی render/fetch/cache/retry، زمان و منابع هر چرخه و هزینه صورتحساب ۲۴ساعته؛ سنجش قبل/بعد بدون ادعای کاهش بدون داده.
8. بازبینی تمام diff و تست‌ها، سپس صبر برای اجازه جداگانه Commit. **هنوز برای تست نهایی یا Deploy آماده نیست.**
