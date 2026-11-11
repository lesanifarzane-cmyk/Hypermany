# VIVA Mission 03 — ممیزی فنی پیش از طراحی Patch

**شناسه:** `M03-20261111T2237Z`؛ **مبنای Product:** `6b31e607921a50673d77c3bc3dd6f0d86737a514`؛ **آرشیو مرجع:** `archive/mission-evidence-20261111-2140` در commit `8f9d95001c5431f734ee204bef6911fd9f40fedb`؛ **تاریخ:** 2026-11-11 UTC / 2026-11-12 تهران. **وضعیت: INCOMPLETE / NOT READY FOR PATCH.** نام درخواستی فایل حفظ شده، اما این گزارش گواه تکمیل آزمون‌های مأموریت نیست.

clone ایزوله، از bundle اصلاح‌شده داخل GPT2، در SHA فوق و detached/clean بود؛ پیش و پس از آزمایش `git status --short` خالی بود. فقط اسناد و تست‌های جدید خارج از clone Product ایجاد شدند؛ Patch، Product Code، `bot/messages_v7.py`، commit، push، merge، deploy، Railway، DB و Telegram واقعی دست نخورده‌اند. GitHub یا وضعیت کنونی Production در این مأموریت بررسی نشد. این نسخه فقط در workspace محلی است؛ **هنوز در شاخه آرشیوی GitHub یا به‌صورت دائمی ثبت نشده است**.

## ۱. خلاصه یافته‌های جدید و اصلاح قرائت قبلی

1. **تصمیم جدید مالک:** چهار Setup موردنظر PINWALL، ALBROX، TL BREAK، TECHNO CLASSIC است. PINWALL QUALITY دیگر Setup مستقل موردنظر نیست. این دستور جدید، درخواست قبلی ثبت‌شده در handoff برای استقلال PINWALL/Q و عبارت قدیمی پنج Setup را برای طرح آینده supersede می‌کند. این فقط تصمیم طراحی است؛ حذف واقعی در این مأموریت ممنوع. تعریف دقیق نام/alias تاریخی PINWALL/PINVAL و محافظت قابلیت‌ها/متن‌های قدیمی همچنان به trace و تأیید نیاز دارد.
2. Registry detector نهایی `PINWALL_QUALITY_DETECTORS` خالی است، اما `prebreak_lane.PROVIDERS` برای `PINWALLQ` جداگانه به `analysis.pinval.pinwall_prebreak` اشاره دارد؛ wrapper خروجی `pinval_prebreak` را با کد Q برچسب می‌زند. `main.py:465–466` مسیر prebreak را فراخوانی می‌کند؛ availability شرطی به flag/cap/data/cooldown است. **ثبت نشدن در detector registry به معنی نبود همه مسیرهای صدور WATCH مستقل نیست.**
3. هندسه و renderer فعلی از یک Source of Truth یگانه اثبات نشده‌اند. `analysis/render_kit.py:1304–1308` بر tail به `detect_patterns` مجدداً فراخوانی می‌کند. این نشان می‌دهد مسیر enrich واقعاً امکان بازتشخیص دارد، نه اینکه تمام خروجی‌های Production لزوماً دچار اختلاف شده‌اند.
4. `analysis/candle_counts.py` detection و render را با map ثابت TF و `engine_spot.py:23,136–138` lookbackهای ثابت کنترل می‌کند؛ render count فعلی 4h برابر 300 است و تابع span pattern نمی‌گیرد. این با قانون جدید `max(50,X+20)` برای مثال 40→60 و 300→320 منطبق نیست. **تست این تفاوت آزمون API است نه رندر کامل یا benchmark.**
5. بازپخش تازه R6 روی CSV اصلاح‌شده PEPE و مبنای پاک انجام شد: `best_pattern` برای پنجره 100/150/179 به‌ترتیب DOUBLE_TOP، CHANNEL_ASCENDING_BROAD و CHANNEL_DESCENDING داد؛ `render_kit.detect_patterns` هر سه بار WEDGE_FALLING با دو خط داد. `evidence/r6_replay_03.json`. داده واقعی بسته و windowها متفاوت‌اند و snapshot دقیق نیست؛ این اختلاف function-level است نه Golden PASS، اثبات وجود یک signal واقعی یا اثبات اثر Production.
6. failure معروف مأموریت ۰۱ `tests/test_r99q33_axis_tags.py::test_two_near_levels_do_not_stack_on_each_other` دوباره جداگانه اجرا شد و **1 passed در 22.62s** شد. log قبلی نشان می‌دهد failure در `figs[-1]` و `IndexError` بوده؛ چرایی خالی بودن `figs` در آن اجرای قبلی هنوز اثبات نشده است. PASS امروز علت آن اجرای قبلی را ثابت یا کل defect را رفع نمی‌کند. `evidence/axis_isolation.log`.

## ۲. چهار سطح شواهد برای یافته‌های مهم

| یافته / Function Behavior | Caller Identified | Runtime Reachability | Production Impact |
|---|---|---|---|
| Q wrapper پس از pinval event، setup را `PINWALLQ` می‌کند. آزمون با mock کنترل‌شده PASS. | `prebreak_lane.PROVIDERS`, `provide`, `prebreak_candidates`, سپس `main.py:465–466`. | مسیر بر مبنای source و تست resolve قابل دسترسی مشروط است؛ event واقعیِ end-to-end در ۰۳ اجرا نشد. | **UNKNOWN**؛ flag runtime و state Production بازخوانی نشده و هیچ ارسال واقعی انجام نشده. |
| `_pinwall_quality_score` در `detect_pinbar_zone` هم مصرف می‌شود و metadata کیفیت را ذخیره می‌کند؛ حذف تابع می‌تواند پایه را بشکند. | `setups_experimental.py:1577–1605`, wrapper خط 1664. | function call در source وجود دارد؛ همه شاخه‌ها در ۰۳ اجرا نشدند. | UNKNOWN؛ هیچ patch یا تغییر Q اعمال نشده. |
| `body_cross_count` برای `log_fit` و `line_y` فرمت متفاوت coefficient/تبدیل دارد؛ در ۰۲ fixture mismatch ثبت شده. | `analysis/geometry_law.py:177–235`, `analysis/render_kit.py:175–185`; همه callerهای عملی به‌طور کامل تأیید نشده‌اند. | function-level پیشین؛ ۰۳ از mismatch نتیجه جدید کلی تولید نکرده. | UNKNOWN؛ API contract و مسیر واقعی نیازمند isolation بیشتر. |
| `pattern_law.pair_metrics` در ۰۲ dictionary points را صفر شمرد. | `pattern_law.py:317–400`; مسیر render از serialize استفاده می‌کند، تطبیق نوع runtime باید اثبات شود. | fixture مستقل ۰۲، نه بازاجرای اختصاصی ۰۳. | UNKNOWN. |
| `viva_geometry` انتخاب خط با `len(touch)<2` رد می‌کند؛ در R6 سه اجرای `best_pattern` گاهی دو تماس بر ضلع دارند. | `engine_spot.best_pattern → viva_geometry.fit_patterns`, خط‌های پیرامون 490. | R6 تست محلی اجرا شد؛ اینکه یک خط دو تماس به هشدار نهایی تبدیل شود ثابت نشده. | UNKNOWN؛ تضاد بالقوه با gate نهایی ۳ تماس نیازمند trace. |
| ثابت بودن 4h `render_count=300` و تابع بدون span. | `render_kit.enrich_render`, `candle_counts.render_count`; renderer نهایی هم باید جدا trace شود. | تست مستقل ۰۳ دو مورد PASS به عنوان **اثبات اختلاف با پیشنهاد**؛ نه انطباق. | UNKNOWN. |

اسکریپت `evidence/source_trace.txt` آدرس‌های source/flag/آزمون را فهرست می‌کند؛ grep نیست اثبات همه callsiteهای dynamic یا execution.

## ۳. ۱۷ کارت و فرمول‌ها

فهرست دقیق و spec مستقل هر کارت، topology، شیب/عرض، روند و افتراق در **`PATTERN_17_MATH_SPEC_FA.md`** است. دامنه مشترک `ln(price)`، عرض، convergence، apex، touch clustering، ATR-log و breakpoint در همان سند تعریف شده است؛ آستانه‌های کالیبراسیون هنوز تصویب نشده‌اند. ۱۷ نام عین ماتریس ۰۲: RISING_WEDGE، FALLING_WEDGE، ASCENDING_TRIANGLE، DESCENDING_TRIANGLE، SYMMETRICAL_TRIANGLE، BULLISH_RECTANGLE، BEARISH_RECTANGLE، ASCENDING_CHANNEL، DESCENDING_CHANNEL، BULL_FLAG، BEAR_FLAG، BULL_PENNANT، BEAR_PENNANT، HEAD_AND_SHOULDERS، INVERSE_HEAD_AND_SHOULDERS، DOUBLE_TOP، DOUBLE_BOTTOM.

برای ۱۳ شکل اول وضعیت `PARTIAL`، برای چهار شکل پیوتی `DUPLICATE_OR_CONFLICTING` به علت common/Spot ناسازگار ثبت شده؛ این به معنی اثبات رفتار منفی Production نیست. هیچ‌کدام `IMPLEMENTED_AND_VERIFIED` نیستند. در ۰۳ فقط یک تست افتراقی مصنوعی FALLING_WEDGE/CHANNEL با ورودی مستقیم `pair_metrics` اجرا شد؛ **fixture مثبت و چند منفی مستقل برای هر ۱۷ مورد هنوز ساخته و اجرا نشده‌اند**. تصاویر شماتیک اصلی قبلی در reference library در بسته GPT_complete و مراجع آموزشی در spec فهرست شده‌اند. خط/neckline برای double/H&S باید از دو trendline محدودکننده جدا شود؛ سه تماس خط نهایی با تعداد سر/شانه یا قله اشتباه نشود.

## ۴. قرارداد هندسی، Pivot، Log و واگرایی ماژول‌ها

قرارداد پیشنهادی شامل `pattern_type,market_type,symbol,timeframe,upper_line,lower_line,upper_anchors,lower_anchors,confirmed_pivots,independent_touch_count,pattern_start_index,pattern_end_index,pattern_span_bars,log_mode,price_scale,geometry_validation,break_state,confidence/evidence` با source، dataset hash، واحد log، global index و owner_tf است. وجود رشته‌ها در چند payload به معنای وجود این **قرارداد یکپارچه** نیست؛ تکمیل field-by-field، immutable snapshot و اعمال همه مصرف‌کننده‌ها اثبات نشده‌اند. `analysis/geometry_law.py` توابع provenance، cluster، validation و TF integrity دارد، ولی فراخوانی کامل در همه مسیرها ثابت نیست.

`viva_geometry.py:67` قیمت log، `render_kit.line_y` log10 از فیلدهای جدا و `geometry_law.body_cross_count` از `slope/intercept` با تبدیل متفاوت استفاده می‌کنند. log10 و ln هر دو در صورت تبدیل صحیح معتبرند؛ ناسازگاری serialization/reader باید با ورودی واقعی و acceptance جداگانه بررسی شود، نه با صرف نام log اثبات خرابی همه مسیرها. `pattern_law` برای common window و `body_cross` متریک‌هایی دارد، اما دو anchor اولیه ≠ سه برخورد مستقل. تست ۰۳ `count_touches([1,2,10],dedup_bars=3)==2` فقط یک مثال است؛ برای cluster متوالی دیگر، ۰۲ mismatch گزارش کرد. TF و price scale و metadata در تمام outputها end-to-end اثبات نشده است.

## ۵. Detection / Validation / Render Window و تعارض‌های قانون جدید

**دستور جدید مالک:** `X=e-s+1`, `N_render=max(50,X+20)`؛ 20 کندل قبل s؛ بدون cap ثابت هندسی. این قانون صریح، حداقل 90 قدیمی handoff v1.3 را برای این مأموریت/طرح پیشنهادی supersede می‌کند. Detection باید تاریخچه توسعه‌پذیر؛ validation دامنه evidence؛ render دامنه دید مستقلی داشته باشد. کمبود منبع، حافظه یا زمان باید به `INSUFFICIENT_HISTORY` یا reason مشخص منجر شود، نه الگوی بریده‌شده معتبر.

**گوشه مهم نیازمند تصمیم:** اگر آخرین anchor/confirmation در `e` قبل از آخرین کندل جاری `t` باشد، پنجره‌ای با دقیقاً `max(50,X+20)` که 20 کندل قبل s داشته باشد، لزوماً هم e و هم t را نشان نمی‌دهد. همچنین اگر s<20، تاریخچه قبل کافی نیست. باید روشن شود آیا نمایش تا live الزامی است و در آن صورت فرمول مالک حداقل باشد (`max(50,20+(t-s+1))` وقتی t≥e)، یا exact N و قطع تا e، یا status مشخص کمبود. این جایگزین پیشنهادی هنوز مصوب/اجرا نشده است. اگر کندل‌های بعدی جزء X نیستند، نباید بی‌صدا حذف شوند. projection راست کندل واقعی نیست.

`candle_counts.py` مقادیر ثابت 190–210 برای برخی TFها و 250–300 برای سایر TFها دارد. `engine_spot.SPOT_LOOKBACK` برای 4h=150، 8h=120، 12h=100، 1d=80، 3d=60، 1w=50؛ `render_kit._scale` پنجره 60/90/120/min(180,n) و `enrich_render` tail(render_count) را برای تشخیص مجدد می‌خواند. بررسی نشان‌دهنده مقادیر محدود در مسیرهای نام‌برده است؛ **اثبات نکرده‌ایم این‌ها همه سقف‌های مخفی هستند.** `data.fetcher.get_klines_paginated` وجود دارد اما فراخوانی تطبیقی، پایداری anchor در گسترش، termination و برخورد با محدودیت Provider end-to-end اثبات نشده است. خوانایی واقعی 50/60/100/320+، بدون تغییر ابعاد/هویت، در ۰۳ تست تصویری نشده است.

## ۶. Wiring بازار و چهار Setup

مسیر ثبت‌شده source: `data.fetcher.get_market_bundle:739 → get_klines:490 → _venue_tail:168 → data.ourbit.get_ourbit_klines` با مسیر fallback Bybit؛ 3d/1w مشتق از daily. `main.py:443` bundle discovery و `scan_bundle` را می‌خواند؛ `quality_engine` و `setups_v7._active_detectors` candidate می‌سازند؛ `render_kit.enrich_render` enrichment، `bot.messages_v7.generate_chart:3231` رندر و dispatch بعدی را انجام می‌دهند. Spot `spot_engine.scan_spot_symbol:423` frames دریافت می‌کند و `engine_spot` و `engine_perp` هر دو از `viva_geometry` استفاده می‌کنند؛ shared utility الزاماً نقض استقلال policy نیست. `fetcher` در source خود از shared route برای laneهای Spot سخن می‌گوید و `ourbit.py` futures است؛ venue واقعی Spot، cache contamination و delivery end-to-end runtime/Production **UNKNOWN**. `analysis/engine_spot` سیاست LONG دارد؛ اثبات سراسری عدم تولید short اجرایی در کل مسیر انجام نشده.

| Setup | Registry/detector و وابستگی شاهددار | Trigger/confirmation، risk، renderer، dedup، market/TF |
|---|---|---|
| PINWALL | `setups_v7._active_detectors → PINVAL_DETECTORS → detect_pinbar_zone`; نام‌های تاریخی PINVAL/PINWALL. `pinval_prebreak`؛ `_pinwall_quality_score` داخل detector پایه مصرف دارد. | خط pin/zone در source؛ lifecycle، Entry/SL/TP و dedup کامل در ۰۳ end-to-end trace نشد. نام واحد نهایی و migration historical نیازمند طراحی. |
| ALBROX | `ALBROX_DETECTORS → detect_albrox`; `setups_experimental.py:1731` lane A از `_tc_engine(...setup_code=ALBROX)` استفاده می‌کند و zone lanes جدا دارد. | رفتار مشترک ثابت، ناخواسته بودن یا اثر واقعی ثابت نشده؛ trigger/risk و dedup نیازمند tests و پذیرش مستقل. |
| TL BREAK | `TLBREAK_DETECTORS → detect_trendline_breakout`; `setup_engines.py` نام `detect_viva_tlbreak` را اعلام می‌کند، پس اختلاف registry اعلامی/فعلی را باید trace کرد. | zone gate یا نبودش در همه branchها اثبات نشده؛ confirmation و TF/risk و renderer باز. |
| TECHNO CLASSIC | registry جدا و `_tc_engine` مشترک با lane A ALBROX؛ ترتیب ثبت TC پیش از ALBROX در `setups_v7`. | نقشه geometry، guard و dedup جداگانه در همه شرایط اثبات نشده. |

چهار Setup هدف است، اما `EXPERIMENTAL_DETECTORS` مربوط P1234 در کد هم وجود دارد؛ حذف/غیرفعالی آن از دستور «چهار setup موردنظر» بدون درک وضعیت و اجازه مالک نتیجه‌گیری نمی‌شود.

## ۷. PINWALL QUALITY — مسیر حذف ایمن پیشنهادی، بدون اجرا

- Detector نهایی: `analysis/setups_experimental.py:1664–1705` wrapper + `PINWALL_QUALITY_DETECTORS=[]`; `setups_v7.py:1463–1465` flag و extend؛ registry confirmation Q فعلاً خالی.
- Watch مستقل: `analysis/prebreak_lane.py:46,179–211,503+`; `analysis/pinval.py:380–387`; `main.py:465`. با فعال شدن Q flag و شرایط watcher می‌تواند candidate Q بسازد؛ test ۰۳ only resolve و wrapper mock بوده، نه end-to-end event. `VIVA_PREBREAK_ON_PINWALLQ` نیز مسیر اجبار در setup_enabled است.
- Shared: `_pinwall_quality_score` در `detect_pinbar_zone` مصرف می‌شود و نباید صرفاً به دلیل حذف Q پاک شود. شرط رندر legacy، dedup `setups_v7.py:1605+`، alias مدل `models.py:126`، `quality_engine`, `tohom_policy`, `confirm_r62`, prebreak state و ID/reply chain باید schema/DB read compatibility را حفظ کنند.
- Protected consumers در `bot/messages_v7.py` در چند محل Q دارند؛ **هیچ تغییری در آن فایل مجاز نیست**. `bot/commands.py` و تست‌های Q و feature flags باید جداگانه بررسی شوند. هر تغییر display یا template نیازمند مجوز جداگانه است.
- برنامه بدون patch: freeze ثبت aliasهای historical و compatibility tests؛ map کل calls و DB/chain states با fixture امن؛ طراحی غیرفعالی خروجی مستقل در تمام producerها بدون حذف قابلیت پایه؛ رگرسیون WATCH/CONFIRM، dedup، alias، text و بدون برخورد ALBROX/TL/TC؛ diff و design را قبل هر اصلاح برای مالک بفرست. **از خالی بودن detector registry، نبود producer در تمام watcherها نتیجه نگیر.**

## ۸. شش Golden — وضعیت داده و نواقص

تمام تصاویر اصلی بازبینی شدند و hash CSVها در `evidence/golden_dataset_hashes.json` ثبت است. جدول زیر از تصویر و آرشیو، نه نتیجه پذیرش؛ timestamp مربوط به برچسب تصویر است و offset/لحظه snapshot تأیید مستقل نشده.

| ID | تصویر / TF / صرافی | داده مرجع موجود | وضعیت و مقادیر مجهول |
|---|---|---|---|
| R1 | BTCUSDT، 4h، Binance، مستطیل؛ حدود 2026-09-21 | R1_input.csv، hash در manifest | type بازار تصویر، pivot/anchor timestamp و index، viewport، log mode و N_render عددی تأیید نشده؛ UNVERIFIED. |
| R2 | BTCUSDT، 4h، Binance، مثلث پیش از شکست؛ حدود 2026-10-06 | R2_input.csv | همان مجهولات؛ UNVERIFIED. |
| R3 | BTCUSDT، 1W، **OKX**، wedge؛ حدود 2026-10-10 | R3_input.csv ساخته‌شده از OKX BTC-USDT spot 1Wutc؛ SHA `51eb2ab73d04a4a231c385c59a7355af0a9747d289b2acaebe2417e5293a1202` | نوع بازار و snapshot تصویر، timestamps، indices، viewport، log و N_render تأیید نشده؛ UNVERIFIED. |
| R4 | BTCUSDT، 4h، Binance، شکست مثلث؛ حدود 2026-10-07 | R4_input.csv | رخداد کندل در حال تشکیل/close، index و viewport نامعلوم؛ UNVERIFIED. |
| R5 | ETHUSDT، 1D، Binance، trendline/support؛ حدود 2026-10-21 | R5_input.csv | anchor دقیق، market، viewport، log و تعداد نامعلوم؛ UNVERIFIED. |
| R6 | PEPEUSDT، 1W، Binance، wedge؛ حدود 2026-10-23 | **R6_ms_us_normalized.csv** SHA `c0255ea8290185a818c5a43a95c99bf0cf1565c0cbe1d5ef2bdab2fd293c2444`; 179 closed bars | بازپخش ۰۳ انجام شد؛ pivotهای بازگردانده‌شده و indices در JSON هستند اما با تصویر مرجع match نشده‌اند؛ market تصویر، viewport، log و کندل snapshot UNKNOWN؛ UNVERIFIED. |

هیچ Golden PASS، similarity score، threshold تصویری یا screenshot دقیق داده لحظه‌ای جعل نشده است. R1/R2/R4/R5 بازپخش جدید ۰۳ نشده‌اند؛ نتایج ۰۲ به‌وضوح historical هستند.

## ۹. آزمون و Failure Isolation

- اجرای ۰۳: ۷ تست در `evidence/test_m03_isolated.py` **7 passed**؛ دو تست ثابت count در `evidence/test_m03_window_current.py` **2 passed**. این دو، آزمون نقض ویژگی فعلی نسبت به طرح‌اند نه قبولی Product. Q wrapper با mock و not live signal آزمایش شد. تابع هندسی و log conversion فقط مثال‌های محدودند.
- test failure ۰۱: نام و traceback قدیمی در `GPT.zip/DEEP_AUDIT_01_EVIDENCE.zip/targeted_pytest.log`، fixture `_frame()` و monkeypatch `Figure.savefig`, failure `IndexError: figs[-1]`. در ۰۳ همان تست بدون تغییر **1 passed**؛ دلیل failure تاریخی و اثر واقعی باز است. محافظت messages_v7 و عدم تغییر آن حفظ شد.
- suite ۰۲: یک `F` قبل از timeout ثبت شده اما نام، fixture و traceback توسط pytest به سبب exit 124 چاپ نشده‌اند؛ نمی‌توان با نام اولین failure ۰۱ یکی فرض کرد. Timeout اجرایی است، نه FAIL test. setup run نیز timeout و نام تست در حال اجرا ثبت نشده. برای isolation باید اجرای فهرست‌محور، `-vv`, timeout هر مورد، environment و traceback حفظ شود؛ ۰۳ این کار را کامل نکرده.
- probeهای ۰۲ (16/10، 5/1/1، 2/6) نتایج تاریخی‌اند و به جای تست جدید استفاده نشده‌اند. اثر Production، علت فنی هر مورد و fixtureها باید مستقل بازبینی شوند.
- تست مثبت و چند منفی برای هر ۱۷، full branch coverage، Golden visual و خوانایی 320+ **اجرا نشده**. هیچ تست حذف یا ضعیف نشده؛ هیچ ادعای completion صادر نمی‌شود.

## ۱۰. نقشه پیشنهادی، ترتیب و پذیرش — بدون اجرای Patch

| ترتیب | طرح برای بررسی مالک | وابستگی / ریسک | پذیرش الزامی |
|---|---|---|---|
| 0 | تعیین schema و مالکیت TF/market/indices، timestamp و ln/base10 و رفتار کمبود | ناسازگاری payload تاریخی/ID؛ همه consumers | قرارداد versioned با roundtrip، no future leakage، compatibility fixtures و `INSUFFICIENT_HISTORY`. |
| 1 | refactor محاسبات مشترک pivot/touch/geometry بدون تغییر policy setup | Regression همه setupها، anchor خارج فریم و body crossing | سه touch خوشه‌ای مستقل هر ضلع، polarity، finite/nonfinite، ln↔log10، spot/perp، tests مثبت/منفی. |
| 2 | classify ۱۷ کارت و temporal pole/neckline مستقل | همگرایی/شیب کافی نیست، flag تقلبی، pattern pivot paths متناقض | برای **هر ۱۷** fixture مثبت و چند منفی، هر هشت جفت متشابه و real Golden after exact reference. |
| 3 | contract immutable geometry، renderer فقط transform | `bot/messages_v7.py` محافظت‌شده و خط redetect؛ lifecycle و anchors | ابتدا trace/diff پیشنهادی؛ بدون اجازه به فایل محافظت‌شده دست نزن. pixel identity، TP/SL/ID و visual tests. |
| 4 | تفکیک detection/validation/render؛ تاریخچه مرحله‌ای با محدودیت عملیاتی | latency/memory، incomplete data، 20 قبل و تداوم تا live | 40→60 و 300→320، تصاویر 50/60/100/320+، indices پایدار/insufficient explicit، بدون تغییر frame/branding. |
| 5 | Q producer removal/migration با حفظ محاسبات و history | watch chain/legacy/registry/dedup و bot protected | یک PINWALL فعال، صفر Q signal/watch جدید، backward-read legacy، عدم تغییر متن و ID، تست ALBROX/TL/TC. |
| 6 | تست مستقل چهار setup و market wiring | اشتراک TC/ALBROX، data provider futures در Spot | controlled mocks و trace مجزا؛ Spot فقط long اجرایی، real market type provenance، TF ownership. |
| 7 | اجرای full suite و شش Golden پس از فراهم شدن snapshot | sandbox side effects، visual noise، lookahead | no skip weakened، traceback کامل، SHA/dataset، numeric anchor + pixel approved، non-regression. |

سفارش بالا صرفاً نقشه وابستگی است؛ هیچ patch طراحی‌تأییدشده یا مجوز عملیاتی ایجاد نمی‌کند. تغییر Entry/SL/TP، پیام Telegram و شناسه‌ها ممنوع است.

## ۱۱. آرشیو دستورات و محدودیت تحویل

این سند و شواهد در `docs/mission_archive/mission_03/` در workspace محلی هستند. مسیرهای `chatgpt_reports/requests/`, `instructions/`, `agent_reports/`, `chatgpt_reviews/` در آرشیو راه‌دور هنوز توسط این مأموریت ایجاد یا push نشده‌اند. محتوای کامل بعضی درخواست‌های قدیمیِ خارج از اسناد موجود، در snapshot در دسترس نیست و نمی‌توان آن را حدس زد. متن کامل درخواست فعلی نیز هنوز به‌عنوان سند مستقل با SHA و منبع آرشیو نشده است؛ برای تحویل کامل باید رونوشت دقیق message ورودی در یک فایل ذخیره و قبل انتقال از نظر secret بررسی شود. **این الزام باز است، نه انجام‌شده.** هیچ Commit آرشیوی در مأموریت ۰۳ ایجاد نشده، بنابراین لینک/Commit ساختگی وجود ندارد. هر Push و Commit آرشیوی آینده نیازمند تأیید صریح مالک طبق handoff است.

## ۱۲. توقف و نواقص عمده

این یک ممیزی **ناتمام** است: اجرای ۱۷×مثبت/چندمنفی، coverage و failure isolation کامل، trace تمام consumerها، Golden عددی و تصویری و ثبت verbatim همه دستورات هنوز تکمیل نشده‌اند. نتایج با چهار سطح شواهد بالا مشخص شده‌اند. Product یا Production دست نخورده و نتیجه نهایی برای طراحی Patch بدون تکمیل موارد باز آماده نیست.
