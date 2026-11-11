# دستور اجرایی ۱ — ممیزی مستند Pattern Engine

**نتیجه: NOT READY؛ حسابرسی عمیق انجام شده اما «ممیزی کامل تمام شاخه‌ها و پذیرش همه خانواده‌ها» هنوز اثبات نشده است. هیچ patch محصولی اعمال نشده است.** این گزارش مشاهده، استنباط و نتیجه اجرای موضعی را جدا می‌کند. فایل‌های کمکی: `PATTERN_17_CARDS_FA.md`، `UNIT_TEST_REPORT_FA.md`، `static_call_inventory.json`، سه فایل `probe_*_results.json`، `targeted_pytest.log` و `okx_replay_results.json`. تمام شماره خطوط در نسخه baseline پاک `source/` معتبرند؛ نه در worktree تغییرکرده.

## A. Repository / Worktree baseline

- Repo محلی در `/home/user/work/viva-audit/Zaramonad1`، branch `agent/viva-pattern-geometry-audit`، HEAD `6b31e607921a50673d77c3bc3dd6f0d86737a514`. `git worktree list --porcelain` فقط همین repo را ثبت کرد؛ فهرست branch و HEAD و status کامل در `repo_baseline.txt`. Staged صفر؛ چهار فایل tracked تغییرکرده و دو مسیر untracked مطابق همان فایل. بعد از این بررسی status دوباره همان بود.
- پوشه `/home/user/work/viva-audit/pattern-mission-20261110` از مأموریت قبل وجود دارد ولی `.git` آن به `.git/worktrees/pattern-mission-20261110` اشاره می‌کند که در snapshot فعلی وجود ندارد. بنابراین Git status یا HEAD آن **در این نوبت قابل تأیید نیست**؛ تعمیر، حذف یا reset نشد. SHA `6b31e...` و detached بودن، ثبت مأموریت قبل است، نه status فعلی قابل تأیید. فایل‌ها و مستندات آن حفظ شدند.
- برای جلوگیری از دستکاری هر workspace، `git archive <SHA>` در پوشه جدید `deep_audit_01/source` استخراج شد: یک snapshot غیر-worktree با baseline پاک. Venv جدید و اسکریپت‌ها/گزارش‌ها خارج از repo ایجاد شدند. از اینترنت فقط دریافت عمومی OHLCV و نصب dependency؛ testها با socket-block و mock endpoint. Production و Sandbox خوانده/فعال نشده‌اند. SHA لحظه‌ای remote یا Railway تأیید مجدد نشده است.

## B. Call graph کد و مرز استنتاج Runtime

نمای مسیر زیر *static call graph* است، نه trace مشاهده‌شده از سرویس:

```
combined_service.main:77 -> _run_scanner:45 -> main.main:3904
  -> run_discovery_scan:291 -> get_market_bundle:739 -> get_klines:490
     -> _tape_serve -> _venue_tail:168 -> Ourbit / Bybit fallback
  -> quality_engine.scan_bundle:84 -> ENGINES[style].scan -> setups_v7.scan_setups:1594
     -> _active_detectors:1441 -> TLBREAK/PINVAL/ALBROX/TECHCLASSIC طبق flags
     -> setup candidate, risk/management -> enrich_render:1263
     -> render_kit.detect_patterns:582 -> fit_validated_line:246
        -> indicators.pivots:95 -> pattern_engine.classify_shape:294
        -> pattern_law.pair_metrics:317 -> classify_pair:481
        -> near-break / shape gates -> render_patterns metadata
     -> main.py:389 send_educational_setup -> bot.messages_v7.generate_chart:3231
        -> cache / snapshot / frame anchors / log axis / drawing -> PNG
        -> _post_chart_then_text:7587 -> delivery (در ممیزی فراخوانی نشد)
  -> run_spot_scan:1389 -> get_market_bundle:1468 -> spot_signals_for:1216
     -> scan_spot_symbol -> spot patterns, lifecycle, candidate LONG
     -> renderer/message path (بدون ارسال در این بررسی)
Other spot routes: engine_spot.best_pattern:99 -> viva_geometry.fit_patterns:555
    + viva_geometry.detect_pivot_patterns:676; دو مسیر Spot یکسان فرض نشوند.
```

`data/fetcher.py:739–844` پایه‌های TF را می‌گیرد و برخی TFها را aggregate می‌کند؛ در کد توضیح ابتدایی و شاخه‌های واقعی در جزئیات منبع 1h یکسان نیستند، پس رفتار را از branch کد باید خواند. `get_klines:490–535` و `_tape_route:155–165` مسیر Ourbit/Bybit و cache را نشان می‌دهند؛ `get_market_bundle` در `main.run_spot_scan:1468` بدون پارامتر category صدا زده شده است. اینکه این bundle در اجرای واقعی همه نمادهای Spot به کندل spot همان صرافی می‌رسد، **ثابت نیست**؛ market provenance را باید end-to-end با داده و trace جداگانه اثبات کرد، نه از برچسب Spot حدس زد. `get_klines_category` مسیر جداگانه category-aware دارد (`data/fetcher.py:610–626`)؛ مصرف‌کننده آن را نیز در inventory دنبال کنید.

`static_call_inventory.json` نتیجه اسکن AST برای ۷۹ فایل و ۶۷۵ تعریف در ماژول‌های هدف است: callerها فقط تطبیق lexical نام، شامل alias ambiguity و بدون dynamic dispatch هستند؛ edge واقعی را باید از code و trace verify کرد. این inventory جایگزین اثبات فعال‌بودن یا ممیزی کامل همه توابع نیست. مهم‌ترین branchها: detector registration و flagها، per-market scan، `near_break`، no-refit/legacy refit، snapshot lock، log/linear، 2-touch render در برابر trade، و pivot-family دیگر در Spot.

## C. ممیزی ۱۶ خانواده

کارت مستقل همه ۱۶ خانواده با Double Top/Bottom جدا (۱۷ خروجی) در `PATTERN_17_CARDS_FA.md`: هر کارت topology، توالی pivot، anchor، لمس و crossing، invalidation، پنجره، breakout، اشتباه مشابه و مسیر کد دارد. **وضعیت تمام کارت‌ها PARTIAL است، نه IMPLEMENTED:** شاخه‌هایی در کد پیدا شده اما پوشش ۳ تماس مستقل در هر ضلع، بازتولید تمام lifecycleها و runtime واقعی اثبات نشده‌اند.

یک اختلاف مهم: `analysis/patterns16.py:473–486`، `detect_pivot_patterns` عمداً `[]` برمی‌گرداند و `pattern_law.py:177–182` این خانواده‌ها را retired تعریف می‌کند. در عین حال `analysis/viva_geometry.py:676–795` منطق مستقل DOUBLE_TOP/BOTTOM و H&S دارد و `analysis/engine_spot.py:112–114` آن را صدا می‌زند. پس ادعای «این‌ها همه‌جا وجود ندارند» غلط است؛ اما وجود Spot detector نیز پیاده‌سازی مشترک end-to-end و تأیید lifecycle را ثابت نمی‌کند. Synthetic M/W در مسیر Spot برای هرکدام نام متناظر را بازگرداند اما نام متقابل اضافی نیز دید؛ common `patterns16` برای هر دو `[]` داد. ورودی/خروجی دقیق در `probe_patterns_results.json`.

`pattern_law.classify_pair:481–700` flag/pennant را ابتدا با pole، سپس rectangle، wedge/triangle و channel بررسی می‌کند؛ thresholds کد، calibrated truth نیستند. `patterns16.detect_flag_pennant:307–445` مسیر render جدا با price-space `np.polyfit` دارد و پس از refit pivotها به‌طور محلی دوباره topology دو ضلع را بررسی نمی‌کند. چهار fixture pole کنترل‌شده این probe خروجی مورد انتظار ندادند؛ برای دو fixture یک label خلاف جهت نیز ظاهر شد. این مثال‌ها بازتولیدپذیرند، اما به تنهایی نرخ خطا در بازار یا علت تمام Flagهای قبلی را اثبات نمی‌کنند.

## D. Pivot / Anchor forensic

1. **زمان تأیید:** `indicators.pivots:95–174` محدوده `i-left:i+right+1` را می‌سنجد و تا `len-right` حرکت می‌کند؛ pivot با bars سمت راست تأیید می‌شود اما خروجی شامل timestamp شکل‌گیری است نه timestamp تأیید. `execution_integrity_r29.causal_pivots:60–83` timestamp تأیید `i+right` را اضافه می‌کند. Probe روی prefixهای ۴/۵ کندل نشان داد pivot قبل از دو bar راست وجود ندارد و بعد پدید می‌آید. ادعای causal در تمام callsiteها بدون replay تاریخی و کنترل closed-only اثبات نشده است.
2. **انتخاب و prominence:** `viva_tlbreak.fit_validated_line:246–420` جفت pivotها و حداقل فاصله، prominence و residual/touch را می‌سنجد؛ `indicators.pivots:122–172` بنا به policy wickهای پرت را به body تنزل می‌دهد. `viva_geometry.zigzag_pivots:174–239` swingهای هم‌سمت را با extreme جدید جایگزین و unconfirmed انتهایی را حذف می‌کند. با تغییر داده/پنجره ATR و pool عوض می‌شود؛ ثابت بودن anchor با تغییر zoom به‌صورت سراسری از comments اثبات نمی‌شود.
3. **Window و mapping:** `pattern_law.evidence_window:242–285` از `searchsorted` و clamp استفاده می‌کند؛ `bot/messages_v7.pattern_frame_anchors:2336–2374` timestamp قدیمی‌تر از فریم را به ردیف ۰ نگاشت می‌کند. Probe با timestamp خارج و timestamp در ردیف ۱۰ خروجی `[0,10]` داد. این تابع ممکن است از ۰ به‌عنوان sentinel برای توسعه viewport استفاده کند؛ به‌تنهایی اثبات نمی‌کند خط اشتباه رسم شده است. در `bot/messages_v7.py:3859–3888`, `3900–3929`, `_native_patterns_for_frame:1252–1305` mapping/fallback و suppress refit را بررسی کنید؛ در حالت‌های دیگر legacy refit می‌تواند anchor را تغییر دهد. تاریخچه خارج فریم، اختلاف مبدا x و refit فقط **مکانیسم‌های محتمل** خطوط خارج فریم‌اند؛ برای هر تصویر قبلی باید trace داده و anchor همان render ثبت شود.
4. **خوشه تماس:** `geometry_law.count_touches:86–107` بر مبنای فاصله از representative کار می‌کند؛ `geometry_v2.touch_census:58–106` آخرین representative را مقایسه می‌کند. Probe یک رشته ۸ کندل متوالی را ۲ تماس گزارش کرد؛ اگر قانون cluster زنجیره‌ای باشد، انتظار ۱ است. این نتیجه برای همان توابع است؛ اینکه candidate مشخصی از این مسیر گذشته باشد اثبات نشده. در `pattern_naming.py:180,267–268` touch_census مصرف می‌شود.
5. **اعتبار ورودی:** `geometry_law.edge_is_valid:126–149` NaN slope را می‌پذیرد و `frame` برای تشخیص anchor بزرگ‌تر از طول پنجره دریافت نمی‌کند. Probe نتیجه `True` برای هر دو داد؛ caller ممکن است اعتبارسنجی اضافه داشته باشد. `viva_geometry.log_ohlc:67–71` صفر، منفی و NaN را رد می‌کند، اما `+Inf` را طبق آزمون قبول کرد؛ این به خودی خود اثبات تولید pattern معتبر با Inf نیست.
6. **عدم اشتراک شواهد:** `pattern_law.common_window:288–315` در fixture دو بازه غیرهم‌پوشان `common=False` برگرداند؛ `classify_pair:490–499` آن را رد می‌کند. با این حال `pair_metrics:354–360` اگر `common=True`، `_end=n` نگه می‌دارد، نه الزاماً آخر evidence مشترک؛ در شرح کد و اجرا باید اندازه‌گیری واقعی تا live/پایان pivotها جدا تأیید شود.

## E. پنج Setup: مسیرهای مستقل و محدودیت trace

| Setup | Trigger و مسیر detector | Confirmation / entry / risk / هدف | هندسه، render و پیام | Spot / Perp |
|---|---|---|---|---|
| ALBROX | `setups_experimental.detect_albrox:1712–1772`: lane A `pattern_engine.detect_technoclassic(...,setup_code='ALBROX')`؛ lane B/C `_albrox_zone_lane:1821` | zone break/reclaim یا rejection؛ candidate entry/sl/tp در `:1881–1902`؛ shared `scan_setups:1621–1723` ممکن است risk/targets را اصلاح کند | `enrich_render:1958–59` و `messages_v7.generate_chart:3231`; پیام با sender عمومی | پرپ: مشروط به flag؛ در Spot یک setup مستقل ALBROX در همین path اثبات نشده |
| PINWALL / PINVAL / LEGACY | `detect_pinbar_zone:1068–1600`؛ ورودی OHLC، pin/engulf و موقعیت؛ `PINVAL_DETECTORS:1974`؛ `models.py:126` mapping نام | entry=`close` در `:1242`، stop swing/ladder `:1259–1314`، هدف `:1349`, candidate `:1428–1440`؛ confirmation باید lifecycle واقعی و policy را جدا trace کرد | enrich `:1482,1558`; renderer پیام در `messages_v7.py:1713` نام LEGACY؛ watch جدا در `pinval.py:290` | عمدتاً lane setup روی bundle پرپ؛ Spot مستقل LONG-only؛ استفاده PINWALL برای Spot اثبات نشده |
| PINWALL QUALITY | `detect_pinwall_quality:1658–1699` base=`detect_pinbar_zone` و چهار component score در `:1604–1655`؛ `PINWALL_QUALITY_DETECTORS=[]` در `:1705`؛ active registration در `setups_v7:1463–1467` بنابراین لیست خالی است | وقتی مستقیم فراخوانی شود score gate و candidate clone؛ dedup در `setups_v7:1605–1613`؛ این واقعیت با استقلال خواسته‌شده تعارض دارد | renderer legacy label `messages_v7:1714`; prebreak watch `analysis/pinval.py:381–386` و `prebreak_lane.py:45–46` وجود دارد؛ نباید آن را با detector اصلی یکی گرفت | فعال بودن به config و مسیر watch وابسته؛ Spot-specific Q اثبات نشده |
| TLBREAK | `TLBREAK_DETECTORS=[detect_trendline_breakout]` در `setups_experimental.py:911` و detector `:747`؛ `detect_viva_tlbreak:335` نیز وجود دارد اما عضویت آن در این لیست نیست | الگوریتم breakout/entry و structural targets در `:794–844`؛ مسیر تابع مجزای viva دارای دو-pivot WATCH `:351–383` و plan/risk `:445–505` است. این دو را یکی فرض نکنید | enrich در مسیر viva `:385,565`; shared renderer/messages؛ شرح دقیق confirmation یک lifecycle trace جدا می‌خواهد | پرپ مشروط به flag؛ برای Spot مستقل بودن همین detector اثبات نشده |
| TECHNO CLASSIC | `_active_detectors:1474–75` -> `setups_experimental.detect_technoclassic:1978` -> `pattern_engine.detect_technoclassic:1282`; `scan_edges:607`, state break در `:1317–19` | target `pattern_engine.measured_target:1477–1496` price-space و clamp؛ `_base_candidate` و common management؛ confirmation نهایی وابسته به lifecycle | دوضلع fitter و pattern law، enrich و common renderer/messages | پرپ مشروط به flag؛ مسیر Spot عمومی جداست |

قانون مالک این است که pattern/trend پشتیبان باشند نه veto ناخواسته. با این حال خود TECHCLASSIC ذاتاً edge-break detector است (`pattern_engine.py:1310–1319`)؛ باید تفاوت پیش‌شرط تعریف خود Setup با gate خارجی را case-by-case سنجید. `quality_engine.py` و `main.py` گیت‌های متعدد دارند؛ نبود veto همگانی **اثبات نشده**. سابقه `git log -S` تنها snapshot import `7fbd087` را در refs محلی نشان داد؛ تاریخچه قبل از import یا تعریف مالک را بازسازی نمی‌کند.

`spot_engine.spot_signals_for:1216–1219` نام و توضیح LONG دارد و `:1223–1231` شکست نزولی را هشدار معرفی می‌کند. به استناد یک branch نمی‌توان عدم هر نوع SHORT اجرایی در تمامی مسیرهای قدیمی Spot را اثبات کرد؛ تست integration سرتاسری هر مسیر باقی است.

## F. ماتریس سازگاری Log و قرارداد

| مصرف‌کننده | قرارداد واقعی مشاهده‌شده | مغایرت/ریسک |
|---|---|---|
| `viva_geometry.log_ohlc:67–71` و `Line:103` | ln(price)، fitted line in log space | مثبت/NaN چک، +Inf بدون reject؛ offset در `fit_patterns:559–561` |
| `viva_tlbreak.ValidatedLine:98–125` | log10 با `log_slope/log_intercept` و 10**؛ فیلدهای عادی tangent price-space | ln و log10 قابل تبدیل‌اند، اما استفاده از field اشتباه ناسازگار؛ `fit_validated_line:270–280` conditional و dual-space |
| `render_kit.line_y:175–185` | log10 fields در log_fit؛ در غیر آن slope*x+intercept price-space | اگر log fields خطا بدهند silently به linear fallback می‌رود |
| `render_kit._chart_will_be_log:300–332` | `VIVA_LOG_FIT_OFF` یا low غیرمثبت می‌تواند False بدهد | با دستور mandatory log و rejection صریح ناسازگار؛ test موجود `test_r99q20_zoom_log_laws.py:44–58` escape را انتظار دارد |
| `geometry_law.body_cross_count:177–230` | از فیلدهای `slope/intercept` محاسبه کرده؛ linear را exp و log را 10** می‌کند | با `line_y` یکی نیست، side را هم تشخیص نمی‌دهد؛ probe نتیجه غلط نشان داد. مصرف static فقط `validate_candidate_geometry:369–372`؛ caller تولیدی بیرونی در `git grep` پیدا نشد، پس اثر Runtime نامعلوم |
| `geometry_v2.touch_census:58–106` | قیمت از line_y، tolerance در ATR قیمت | محاسبه فاصله log صریح نیست؛ clustering نماینده‌ای |
| `pattern_law.pair_metrics:317–427` | price endpoints، width نسبی و tail، نه همه متریک‌ها به صورت ln-width | dict points با `getattr` شمارش صفر؛ دو مسیر داده یک نتیجه نمی‌دهند |
| `patterns16.detect_flag_pennant:307–445` | polyfit مستقیم high/low قیمت، render-only | با الزام هندسه تمام‌log تعارض محتمل، تأثیر باید در مسیر خروجی بررسی شود |
| `messages_v7.generate_chart:3939–3950` | تلاش `ax.set_yscale('log')`، exception fallback | تضمین عدم linear fallback در تمام خطاها اثبات نشده؛ ظاهر محافظت‌شده است |
| `pattern_engine.measured_target:1477–1496` | distance و target در price-space با band clamp | **هیچ Entry/SL/TP نباید تغییر کند**؛ log projection فقط تحلیل تا مجوز مالک |

## G. Unit test results

جزئیات کامل INPUT/EXPECTED/ACTUAL/RESULT در `UNIT_TEST_REPORT_FA.md` و scriptها. Probe اول: ۲۶ مورد، ۱۶ PASS و ۱۰ FAIL به معنای assertion هر fixture، اما بعضی assertionها مثل sentinel/window و proxy صفر نیازمند تفسیر ذکرشده در فایل تست هستند. Probe دوم: ۵ PASS، ۱ FAIL (+Inf)، ۱ مشاهده غیرقطعی. Probe سوم: دو PASS نام مورد انتظار Spot، شش FAIL شامل common-retired و four flag/pennant fixtures؛ این‌ها تنها همان داده ساختگی‌اند. **تست صوری غیرمعتبرِ zero fallback را اثبات رد صریح ندانید.** مثبت pennant/flag، zoom واقعی با pattern پایدار، ۳ تماس، الگوهای دیگر، retest و lifecycle end-to-end همچنان نیازمند suite داده‌محور و calibration هستند.

تست موجود baseline با socket block و mock endpoint: **61 passed / 1 failed / 505 warnings** با `--maxfail=1`. شکست axis test در `figs[-1]` (`targeted_pytest.log`)؛ سایر موارد بعد آن اجرا نشدند. علت cache/capture در گزارش قبلی مطرح است ولی این بار اثبات مستقل نشده. هیچ assertion حذف یا ضعیف نشده است.

## H. Golden readiness — تصاویر واقعاً دریافت شدند

تصاویر شخصی کاربر با hash در `image_sha256.txt` و ترتیب فایل‌های upload:

| مرجع | تصویر | اطلاعات قابل خواندن | شواهد / وضعیت |
|---|---|---|---|
| R1 | `file_00000000e64082109761ad708154caa6.jpg` | BTCUSDT 4h Binance؛ مستطیل | شکستن مرز بالا در تصویر؛ OHLCV Binance دسترسی 451 |
| R2 | `file_00000000993082468cf4343d713461a6.jpg` | BTCUSDT 4h Binance؛ مثلث صعودی | هدف تصویری؛ شکست قطعی از تصویر به‌تنهایی اثبات نشده؛ 451 |
| R3 | `file_0000000050448243892cf6d4eca6db95.jpg` | **BTCUSDT 1W، OKX**؛ برخلاف فرض قبلی BTC/USD | داده عمومی OKX 1W UTC دریافت شد؛ تصویر ظاهراً در هفته جاری، داده نهایی آن هفته دقیقاً snapshot تصویر نیست |
| R4 | `file_00000000b7a881f480b48fb0c5e748c9.jpg` | BTCUSDT 4h Binance؛ تصویر بعدی شکست حمایت | بخشی از جفت R2/R4 در زمان متفاوت؛ اختلاف publication time بررسی شود، قبل/بعد موتور نیست |
| R5 | `file_000000007e408210849b9b3d6c6034e3.jpg` | ETHUSDT 1D Binance؛ حمایت افقی + خط صعودی | الزاماً مثلث نیست؛ 451 |
| R6 | `file_00000000b6cc81f490997cbb7857839f.jpg` | PEPEUSDT 1W Binance؛ دو ضلع نزولی | تماس مستقل/close دقیق فقط با OHLCV و candle timestamp قابل تأیید؛ 451 |

`file_00000000901c8210bf2fedc6f0b971bd.png` یک تصویر تجمیعی از همان شش مرجع است، Golden هفتم نیست. شش اصل در `/home/user/uploads` باقی ماندند و بازنویسی نشدند. صفحه‌ها و محورها ممکن است با تغییر timezone/scale متفاوت باشند؛ خط دستی مرجع را بدون کنترل touch مستقل و crossing به‌عنوان هندسه معتبر قطعی قبول نمی‌کنیم.

**R3 آزمایش داده واقعی محدود:** OKX public `history-candles?instId=BTC-USDT&bar=1Wutc` دو batch با hashهای ثبت‌شده در `okx_replay_results.json`؛ ۱۹۹ کندل بسته از `2022-12-12` تا `2026-09-28 UTC`، هفته ۵ اکتبر حذف شد چون هنگام publication کامل نشده بود. OHLC کندل ۵ اکتبر در تصویر O≈86522.4/H≈86994.3/L≈80400 با API هم‌خوان است اما close تصویر و close نهایی API متفاوت‌اند؛ پس جایگزین snapshot intrabar نیست. `fit_patterns` برای 100/150/200 lookback در `okx_replay_results.json` و `best_pattern` ذخیره شده؛ این یک replay ناقص، نه مقایسه تصویر Golden یا verdict موفق/ناموفق بازسازی است. برای پنج مرجع Binance، API این محیط 451 داد؛ OHLCV اصلی یا export TradingView همان زمان/منطقه و snapshot کندل زنده لازم است.

## I. Renderer و هویت

`messages_v7.py` فایل محافظت‌شده است و تغییر نکرد. شاخه‌های `_native_patterns_for_frame:1252–1305`، pattern anchor mapping `:2336–2374`، cache `:2252–2314,3289–3291`، snapshot/geometry `:4303+` و conditional log `:3942–3950` نشان می‌دهند تغییر هسته ممکن است روی ظاهر، viewport، TF و labels اثر بگذارد؛ هیچ visual regression یا before/after جدید انجام نشده است. رجیستری `setup_engines.py` صرفاً data registry و بخشی از routing است، نه شواهد کافی render TF. owner_tf همه اشیاء و no-refit در تمام branchها باید با تست runtime جداگانه بررسی شود.

## J. Performance / هزینه

`data/fetcher.py:130–151,490–535` cache و tape و `_COST` counters؛ `messages_v7.py:2252–2314` cache PNG؛ `viva_geometry._side_lines:426+` جستجوی pair و `_fit_line:388+` Theil–Sen با pairwise slopes، کاندید افزایش CPU در تاریخچه بلند؛ `pattern_law` چند geometry pass دارد. این‌ها ریسک تحلیلی‌اند، نه اندازه‌گیری CPU، RAM، تعداد render یا هزینه. بنچمارک واقعی آن‌ها، hit/miss، تعداد API و مصرف ۲۴ ساعت **NOT MEASURED** و رسیدن به ۱۵ سنت نامعلوم است.

## K. Root causes با شاهد، اثر، راهکار و آزمون

| # | علت ریشه‌ای در سطح کد / شاهد | پیامد و دامنه اثبات | پیشنهاد آتی، پذیرش و ریسک |
|---|---|---|---|
| 1 | `geometry_law.body_cross_count:195–222`، تابع body_cross_count، `exp(linear)` و log fields نادرست، شمارش دو سمت؛ سه probe | روی input آزموده body زیر مقاومت break و wick شمارش نشد؛ خطای موضعی قطعی، نه وقوع در Production | یک evaluator واحد و side-aware بعد از trace caller؛ fixtureهای HIGH/LOW، wick، both log/linear، x0؛ risk gateهای validation |
| 2 | `pattern_law.pair_metrics:397–398`: `getattr` برای dict | ۳ points -> ۰ و rectangle probe -> CHANNEL_FLAT؛ تابع موضعی قطعی | همسان‌سازی schema و count مستقل و مشترک؛ object/dict equivalence, rectangle/range و regression label، ریسک تغییر نام و score |
| 3 | `geometry_v2.touch_census:96–102`: مقایسه representative نه آخرین tap | ۸ تماس پیوسته ۲ خوشه در fixture؛ اثر محتمل بر `pattern_naming.py:267` | قرارداد clustering شفاف، تست gap/transitive و timeframe؛ ریسک عوض شدن score |
| 4 | `viva_geometry.log_ohlc:67–71` فاقد finite check | +Inf در تابع قبول شد؛ آیا downstream نتیجه صادر می‌کند نامعلوم | reject input غیرمتناهی در ingress و تست 0/negative/NaN/Inf؛ ریسک رفتار داده خراب |
| 5 | `geometry_law.edge_is_valid:126–149` بدون finite/window | NaN slope و index 200 در fixture پذیرفته؛ در سطح تابع بدون frame نمی‌تواند bounds را چک کند | schema با frame extent و valid slope؛ test caller و boundary؛ risk کاهش candidates |
| 6 | `pattern_law.evidence_window:260–284`, `messages_v7.pattern_frame_anchors:2367–71` mapping/clamp و refit branch | نقطه خارج به ۰ نگاشت؛ **علت خاص تصاویر قبلی اثبات نشده** | marker `OUT_OF_FRAME` و نگه‌داشت timestamp؛ synthetic original viewports و Golden same-data؛ ریسک crop/appearance و فایل محافظت‌شده => مجوز مالک |
| 7 | `patterns16.detect_pivot_patterns:473–486` خالی؛ Spot مسیر جدا | در common render خانواده‌های pivot بازنشسته، در Spot نام وجود دارد؛ تعارض خواسته جدید و تست قدیمی | design جدید بعد از trace همه consumerها، تفکیک old/new behavior و regression مستقل؛ بدون تضعیف تست، تعارض policy برای مالک |
| 8 | `render_kit:300–332`, `viva_tlbreak:270–280`, `patterns16:383–420` فضای چندگانه و escape | requirement همه‌جا Log برآورده نشده؛ به تنهایی هیچ تصویر خاصی را توضیح نمی‌دهد | طرح migration schema و تمام callsiteها با testهای هم‌ارز ln/log10؛ test قدیمی escape محفوظ؛ تغییر آن فقط با مجوز |
| 9 | `patterns16.detect_flag_pennant:307–445`، ranking و refit جدا | ۴ fixture فرضی نام مورد انتظار ندادند و ۲ label مخالف دادند؛ برچسب نادرست برای fixture محدود | post-fit topology/pole revalidation، منبع و calibration؛ paired flags/triangles و false positive tests؛ خطر حذف خروجی |
| 10 | `setups_experimental:1701–1705` Q list خالی، `setups_v7:1463–67` و `:1605–13` | detector Quality از registration فعلی emit نمی‌شود؛ watch مستقل ممکن است؛ با مالک تعارض | تبیین تعریف Q/legacy و migration بدون تغییر ID و dedup تا مجوز؛ تست مجزا per-setup |

## L. برنامه دقیق اصلاح — صرفاً پیشنهاد، بدون پچ

1. داده و reproduce: برای هر failure موردی baseline SHA، schema، TF، زمان، OHLCV hash، window، candidate و trace decision با socket-block و بدون DB/Telegram ذخیره شود؛ test واقعی هر consumer پیش از تغییر.
2. تعریف انواع immutable `Line` / `Pivot` با واحد صریح ln/log10، local/global، event/confirmation timestamp، source, TF, data span و state. Adapterها را با test سازگاری در کنار کد قدیم بسازید؛ آینده‌نگری و in-frame را بررسی کنید.
3. evaluator واحد و directional crossing؛ finite validation؛ clustering مستقل؛ object/dict equivalence؛ تست منفی و cache regression. قبل از integration، callsite و footprint مشخص شود.
4. classifier هر خانواده و pole را با fixtureهای منابع و داده‌های واقعی **کالیبره** کنید؛ هیچ threshold همین گزارش فرض نهایی نباشد. از duplicate fit و fallback مصنوعی اجتناب کنید. برای TP فقط تحلیل؛ هیچ تغییر Entry/SL/TP بدون مجوز.
5. طراحی و نظر مالک برای رفتار تاریخی Q و familyهای بازنشسته و VIVA_LOG_FIT_OFF پیش از هر تغییر رفتار. استقلال پنج setup با خروجی و regression جدا، Spot/Perp و lifecycle/ID.
6. renderer: فقط پس از دستیابی به exact OHLCV و اجازه لازم برای فایل محافظت‌شده، مقایسه same data before/after، zoomهای 40–300، frame boundaries و تمام اجزای ظاهری و پیام. در صورت نیاز به تغییر فایل محافظت‌شده، توقف و ارائه diff پیشنهادی پیش از اجرا.
7. CPU/RAM/render count/fetch/cache در baseline و after هم‌حجم، بدون DB/Telegram زنده؛ سپس full suite بدون تضعیف و فقط نهایتاً owner review.

## Acceptance

| Requirement | Evidence | Status | Remaining work |
|---|---|---|---|
| Baseline و حفظ تمام فایل‌ها | `repo_baseline.txt`, archive SHA, final status | PARTIAL | gitdir کار قبلی از snapshot حذف شده؛ هویت مستقل آن غیرقابل تأیید |
| Call graph تمام شاخه‌ها | بخش B + AST inventory | PARTIAL | dynamic dispatch، environment flags، trace Runtime تمام consumerها |
| ۱۶ خانواده / ۱۷ کارت | `PATTERN_17_CARDS_FA.md` | PARTIAL | تکمیل calibration، tested pivot/close/risk per family و visual validation |
| Pivot و anchor | بخش D، probe scripts | PARTIAL | replay همان عکس‌های تاریخی، منشأ out-of-frame و تأیید زمان |
| پنج Setup | جدول E | PARTIAL | TP/SL/confirmation و outbound lifecycle برای همه branchها و Q historical definition |
| Log/Linear | جدول F و probes | PARTIAL | تمام serializerها، linear callers، overflow و runtime mapping |
| Unit | گزارش G، JSONهای probes؛ یک fail suite | PARTIAL | positive examples همه ۱۷، zoom مستقل، retest، false break، full suite |
| Golden | شش عکس + R3 OHLCV ناقص | PARTIAL | original Binance OHLCV/export و intrabar snapshot؛ مقایسه واقعی نمودار |
| Visual identity | code untouched | NOT TESTED | same-data render before/after، تمام محافظت‌ها |
| Cost/performance | code path فقط | NOT MEASURED | profile و cost واقعی با واحد و بازه |
| ایمنی | فایل‌های محصول untouched؛ no commit/push/deploy/restart | PASS (عملیات این نوبت) | owner review و مجوز جدا برای هر تغییر |
