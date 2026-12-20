# 🧭 هندآف سشن ۲۰۲۶-۱۲-۱۹ (موتور VSM + بهبودهای کارت/چارت)

> **این هندآف جدید و جدا از هندآف‌های قبلی است.** هندآف سشن‌های قبلی:
> `docs/SESSION_HANDOFF_VIVA_HYPERMANY.md` (تاریخچه قدیمی — دست نخورده بماند).
> فایل قوانین: **`docs/RULES_VIVA_HYPERMANY_FA.md`** (الزامی برای خواندن).
> گزارش بهینه‌سازی ریلوی: `docs/RAILWAY_COST_OPTIMIZATION_FA.md`.
> مالک: وحید لسانی — پروژه VIVA SIGNALS PRO / Hypermany.

---

## ۱. نگاشت دقیق چهار موتور سیگنال

### ۱.۱ کیف‌پول‌ها (Smart Money) — `smart_money/`
- **منطق**: هم‌جهتی ۳+ والت باکیفیت (الماس/طلایی/نقره‌ای) روی یک نماد → کوهورت
  → کارت ورود + ابزار MM (ورود وزنی، پله ۶۰/۴۰، حدضرر ساختاری، TP1-3 وزن‌دار، تریلینگ).
- **پرونده‌ها**:
  - `smart_money/aggregate.py` (~۱۸۰۰ خط): ریاضی کوهورت + فرمترهای کارت
    (`format_aggregate_trade_fa`، `format_tp_hit_fa`، `format_exit_fa`، گزارش فعالیت).
  - `smart_money/aggregate_runtime.py` (~۲۷۰۰ خط): چرخه مانیتورینگ (`step`)، outbox
    (`AggregateOutboxWorker`)، گیت‌های ضد نوسان (`_direction_gate_ok`)، بازچینش ورود
    (`_reanchor_trade_to_live`)، دکمه تغییر جهت (`_apply_user_flip_if_requested`،
    پنجره بی‌صدای ورود (`_entry_zone_quiet`))، دنباله ریپلای دومینو (`_remember_chain`).
  - `smart_money/albrox.py`: تحلیل البروکس + `render_viva_chart` با **کندل لایو**
    (`_append_live_candle` — کندل در حال شکل‌گیری بعد از هندسه به فریم رندر اضافه می‌شود).
  - `smart_money/store.py`: SQLite/Postgres؛ `next_public_code` → `VIVA-HYMY-{P|S|V}######`.
- **کانال‌ها**: متن کارت → `VIVA-MON-SIGNALS` (`CHAT_ID_SWING_LONG`؟ — از env
  `CHAT_ID_*` خوانده شود)؛ چارت → کانال جزئیات (`CHAT_ID_SPOT`؟ — از نگاشت
  `bot/messages_v7.py` ~۱۹۳–۲۰۱). توجه: ریپلای بین‌کانالی ممکن نیست؛ ریپلای‌های
  دومینو داخل همان کانال متن‌هاست.

### ۱.۲ VSM (فیوچرز جدید — جریان سفارشات) — `smart_money/flow_engine.py`
- **منطق**: جهان ۵۰۰ رتبه برتر (CG) با حذف استیبل/فن/توکنایز + BTC/ETH + دارایی‌های
  کیف‌پول‌ها → سه لین `ACCUM_FLOW` / `DISTRIB_FLOW` / `BREAKOUT_FLOW` با جریان
  اجرایی (taker buy/sell + CVD) + عمق دفتر (باندهای ۵/۱۰/۲۰٪) + فاندینگ/بهره‌باز
  → امتیاز ≥۶۵ → کارت + چارت (کندل لایو) → کانال **`CHAT_ID_TF_1D`**.
- **داده (مهم — ریشه مشکل «هیچ پیامی نداده»)**: `fapi.binance.com` از egress تولید
  **geo-block** است (پروژه عمداً از `data-api.binance.vision` استفاده می‌کند).
  موتور جریان حالا **دومصدری** است: اول fapi، در صورت خطا fallback خودکار به
  `data-api.binance.vision` (کندل‌ها با همان taker split) + `futures.ourbit.com`
  (تیکرها با فاندینگ/بهره‌باز). قطع‌کننده مدار ۳۰ دقیقه‌ای در `flow_engine.py`.
- **ردیابی معامله**: بعد از انتشار، وضعیت در `bot_kv` با پیشوند `sm_flow:pos:*`
  ذخیره می‌شود؛ هر سیکل (۳۰۰ثانیه) TP/SL بررسی و **هیت‌ها دومینویی** (بدون چارت)
  و **چارت نتیجه** به آخرین هیت ریپلای می‌شود.
- **شناسه‌ها**: `next_public_code("VSM")` → `VIVA-HYMY-V######`.
- **تست**: `tests/test_futures_flow_engine.py` (۷ تست — شامل fallback و دومینو).

### ۱.۳ اسپات جدید (Spot Hunter v2) — `smart_money/spot_hunter.py`
- لین‌های ۱–۳۰۰ / ۳۰۱–۱۲۰۰؛ انباشت واقعی (تک‌جهش/پیش‌رونده + تراکم فشار) قبل از
  انفجار؛ fast-path کندل در حال شکل‌گیری (≥۴۵دقیقه + بازگشت ≥۸٪ ≤۷۰٪)؛
  بودجه ۴ هشدار هر جفت در پنجره ۸س (`pair_ms`)؛ state در `bot_kv` با پیشوند
  `sm_spot_hunter:`. تست: `tests/test_phase2_spot_hunter.py` (۴۵).

### ۱.۴ اوربیت — نوآوری (PMM/UBO) — `smart_money/ourbit_innovation.py`
- فقط لیستینگ‌های انحصاری/نوآور اوربیت + تشخیص EARLY_IGNITION (`detect_5m_base_ignition`)؛
  خروجی فقط در «منطقه نوآوری اوربیت» (`CHAT_ID_TF_15M_1H`)؛ هرگز با اسپات عمومی مخلوط نشود.
- تست: `tests/test_phase3_ourbit_innovation.py`.

## ۲. تغییرات این سشن (۲۰۲۶-۱۲-۱۹) — فهرست دقیق

| # | تغییر | فایل‌ها |
|---|-------|---------|
| ۱ | لودرهای دومصدری VSM (fapi → vision/ourbit) + قطع‌کننده مدار + funding/OI | `smart_money/flow_engine.py` |
| ۲ | انتشار ریشه‌دار: کارت (ریشه) ← چارت (ریپلای «تایید») + جداکننده | `smart_money/flow_engine.py` |
| ۳ | موتور هیت دومینویی VSM (TP1→TP3، تریلینگ، SL، چارت نتیجه) | `smart_money/flow_engine.py` |
| ۴ | شناسه سری V (`VIVA-HYMY-V######`) | `smart_money/store.py`، `smart_money/runtime.py` |
| ۵ | چارت PNG بدون افت کیفیت (`sendDocument` به‌جای `sendPhoto`) | `smart_money/telegram.py` |
| ۶ | بولدسازی همه سرتیترها + ایموجی قیمت لایو در همه کارت‌ها | `smart_money/card_text.py` (جدید) + `aggregate.py`، `flow_engine.py`، `spot_hunter.py`، `ourbit_innovation.py` |
| ۷ | دومینوی ریپلای کیف‌پول‌ها: هیت‌ها بدون چارت، زنجیره last_msg_id | `smart_money/aggregate_runtime.py` |
| ۸ | لنگر کندل لایو در چارت‌ها (از سشن قبل — PR #25) | `smart_money/albrox.py` |
| ۹ | تست‌های جدید + به‌روزرسانی قراردادهای لیترال به فرمت بولد | `tests/…` |

## ۳. وضعیت استقرار

- شاخه کار: `arena/1266c5e8-hypermany` (از `origin/release`@`e46a495` همگام شده).
- استقرار قبلی: PR #25 (همه مجوز «شروع کن تا انتها») — روی release، `/health` سبز
  (`boot_sha=e46a49596def`).
- این سشن: تغییرات بالا → تست کامل → PR #26 (؟) → merge → deploy → `/health`.

## ۴. دستورالعمل ایجنت بعدی (گام‌به‌گام)

1. **اول** `docs/RULES_VIVA_HYPERMANY_FA.md` را کامل بخوان.
2. هندآف‌ها: این فایل + `docs/SESSION_HANDOFF_VIVA_HYPERMANY.md` (قدیمی‌تر) +
   `docs/RAILWAY_COST_OPTIMIZATION_FA.md`.
3. برنچ کار را با `origin/release` همگام کن (تاریخچه `main` نامرتبط است —
   `git fetch origin 'refs/heads/release:refs/remotes/origin/release'` سپس
   `git reset --hard origin/release` روی همان برنچ؛ **شاخه را عوض نکن**).
4. محیط تست: `python3 -m venv /tmp/sm-venv` + نصب طبق رسیپی (در صورت پاک شدن `/tmp`):
   `pip install pytest requests matplotlib 'pandas>=2.1,<3.0' 'numpy>=1.24,<3.0' pyflakes flask waitress psycopg2-binary mplfinance six arabic-reshaper python-bidi websocket-client pywebpush`
5. اجرای تست‌ها: `python -m pytest tests/ -q --ignore=tests/test_r99q33_axis_tags.py`
   (تست‌های قرارداد لیترال در `tests/test_smart_money_aggregate*.py` را هرگز بی‌دلیل تغییر نده).
6. انتشار: طبق قوانین §۷ (PR `--base release` → CI → merge → deploy → `/health`).
7. ریلوی: ۹۵ کلید manifest دست‌نخورده؛ `FUTURES_FLOW_*`/`SPOT_HUNTER_*` فقط env اختیاری.
8. اگر VSM باز هم سیگنال نداد: اول `futures_flow_scans`/`futures_flow_deep_ok` را در
   `/health` (شمارنده‌های `smart_money_radar.counters`) نگاه کن؛ اگر `deep_ok` صفر بود
   یعنی fallback داده هنوز شکسته است (لاگ `flow_fapi_tickers_down` / `flow_engine_metadata_empty`).

## ۵. نکات قابل‌تکرار (کمینه‌سازی دردسر)

- `statistics.median` روی بازه کوچک: همیشه `q[max(0, i-24):i]`.
- `edit_file` با متن تکراری در یک فایل → «Context not found»؛ متن اطراف را اضافه کن.
- `sed -n "$(grep …),+Np"` روی grep چندخطی نشکند؛ اول شماره خط بگیر.
- استثنای بی‌صدای `except Exception: meta = {}` در موتورها = دشمن دیباگ؛ همیشه لاگ کن.
- `git fetch origin release` تنها `FETCH_HEAD` را می‌نویسد؛ برای `origin/release` از
  refspec کامل استفاده کن.
- کارت‌ها با `bold_line_labels` (`smart_money/card_text.py`) یکدست می‌شوند؛ اگر
  قرارداد لیترال تستی شکست، اول فرمت جدید خروجی را با `grep` در سورس چک کن.

---

*تدوین: ایجنت Arena — ۲۰۲۶-۱۲-۱۹ (سشن VSM). موفق باشی!*

---

## ضمیمه (شب ۲۰۲۶-۱۲-۱۹) — بازنگری گیت‌ها پس از ممیزی موازی

**یافته‌های تأییدشده ممیزی و رفع:**
- پنجره‌های ناهم‌راستا (`buy_15m` = ۴۵ دقیقه، `buy_5m` = ۱۵ دقیقه) → هم‌راستا شد: ۱/۳/۱۲ کندل ۵ دقیقه‌ای = ۵ دقیقه/۱۵ دقیقه/۱ ساعت.
- `SimpleChannelPublisher` فاقد `send_chart` بود (چارت‌ها با sendPhoto بدون ریپلای می‌رفتند) → `send_chart` بی‌ازدست (sendDocument) با `reply_to` اضافه شد؛ فالبک `send_photo` هم حالا ریپلای می‌زند.
- فالبک داده، تیکر Ourbit-فیوچرز را با کندل/دفتر Binance-اسپات می‌آمیخت → `fetch_flow_market`: هر فراخوانی یک ونیو (جفت fapi، وگرنه جفت Vision). نردبان universe: fapi → Vision (+funding/OI از Ourbit) → Ourbit (کف حجم ۵M$ برای ردیف‌های ourbit).
- هیت‌ها با شکست ارسال تلگرام «به‌خاطر سپرده» می‌شدند و هر سیکل فقط یک TP → قرارداد **send-then-remember** (فقط پس از تأیید تلگرام ثبت می‌شود؛ شکست = تلاش مجدد سیکل بعد؛ همه TPهای عبورکرده در یک سیکل کارت می‌گیرند).
- گیت rank باز-شکست بود + استثنای `is_pure_crypto` بلعیده می‌شد → purity حالا fail-closed؛ rank ناشناخته (۰) جریمه اولویت می‌گیرد نه رد/قبول مطلق (متادیتای فالبک rank=0 می‌سازد).
- کندل مصنوعیِ «آخر+۵ دقیقه» می‌توانست کندل آینده باشد → `render_flow_chart`: اگر آخرین ردیف کندل در حال شکل‌گیری همان تایم‌فریم است refit به قیمت لایو، وگرنه اسلات جاری با قیمت لایو؛ لیبل‌های MM روی محور قیمت سمت راست (هرگز روی کندل/ابزار)؛ نوار زون از کندل لایو شروع و به جلو امتداد می‌یابد («اولین کندل داخل ابزار»)؛ DPI 170؛ تگ ⚡LIVE بالای تمام اکشن.
- funding/OI در مسیر Binance صفر بود → funding از premiumIndex و OI لایو از openInterest (مسیر داده واقعی) + غنی‌سازی fallback از Ourbit.

**بازنگری گیت‌ها (پاسخ «خیلی سفت است»):**
- CVD کف نسبی دارد: `max($60K، ۸٪ حجم اجرایی ۱ ساعت)` — ونیوهای نازک دیگر پول‌های مقیاس بایننس را طلب نمی‌شوند.
- تریگر = **شعله‌وری حجم**: اسپایک (≥۱.۹× میانه) یا دو کندل صعودی متوالی (≥۱.۲۵× و در حال رشد) — سیگنال «به‌محض شروع افزایش حجم» می‌دهد نه بعد از حرکت.
- جهت دوطرفه و قرینه: سهم غالب اجرایی ۱۵ دقیقه (خرید ≥۵۶٪ → LONG؛ فروش ≥۵۶٪ → SHORT)؛ لین‌ها: ACCUM_FLOW/DISTRIB_FLOW/BREAKOUT_FLOW.
- دفتر دقیق: سمت قوی ۵٪ ≥۱.۱۰× ضعیف + تأیید باند ۱۰٪ + کف نوتریال هر دو سمت $80K.
- امتیاز: سهم جانبی + |CVD|/کف + دفتر + فشردگی + بی‌طرفی funding + وزن مستقیم احتراق (تا ۸) + بریک‌اوت ۸؛ حد نمره ۵۸.
- کادنس: هر ۱۲۰ ثانیه (تأخیر اولیه ۶۰s)، عمیق ≤۵/سیکل، کول‌داون عمق ۱۵ دقیقه، ۶ ساعت/نماد + ≤۳/ساعت.

**قانون چارت همگانی:** `_ensure_render_time_live_candle` در `generate_chart` (messages_v7) — هر چارت در هر ستاپ/کانال، کندل لایو واقعیِ لحظه رندر را با برچسب تایم‌فریم خودش نشان می‌دهد (refit کندل در حال شکل‌گیری یا افزودن اسلات جاری با `get_klines(closed_only=False)` / ساخت مصنوعی از قیمت لایو).

---

## ضمیمه ۲ (شب ۲۰۲۶-۱۲-۱۹) — ریشه سکوت مطلق VSM + پرچم‌های ریلوی

**ریشه سکوت (قطعی، با کد اثبات‌شده):** `fetch_flow_market` توابع بارگذاری کندل/دفتر را با آرگومان `now_ms=` صدا می‌زد در حالی که هیچ‌کدام چنین پارامتری نداشتند → `TypeError` در **هر** بررسی عمیق → `except: continue` بی‌صدا → deep همیشه صفر، سیگنال هرگز. تست‌ها ندیدند چون `klines_fn/depth_fn` تزریق می‌کردند. رفع: حذف آرگومان اضافه + تست رگرسیون `test_fetch_flow_market_runs_real_loaders_on_both_venues` (مسیرهای واقعی هر دو ونیو با HTTP جعلی). خط زمانی سکوت: بوت PR#26 (گیت‌های سفت + پنجره ۴۵ دقیقه‌ای) و بوت PR#27 (این TypeError) — هر دو رفع شد.

**کارت تست/heartbeat کانال VSM:** حداکثر یک‌بار در ۲۴ ساعت (در اولین سیکل، از جمله اولین سیکل پس از هر استقرار) کارت «✅ تست اتصال VSM» به CHAT_ID_TF_1D می‌رود — اثبات سیم‌کشی ربات→کانال در روزهای بی‌سیگنال. تست: `test_channel_liveness_card_is_throttled`.

**کادنس:** `FUTURES_FLOW_INTERVAL_SECONDS` در from_env هم به‌صورت پیش‌فرض ۱۲۰ ثانیه (قبلاً مقدار ۳۰۰ دوباره تزریق می‌شد). کلید در مانیفست ۹۵تایی نیست؛ اگر روی ریلوی ست شده آن را ۱۲۰ کنید.

**پرچم‌های ریلوی — معانی دقیق (پرسش مالک):**
- `ALBROX_ENABLED=0` / `TECHCLASSIC_ENABLED=0` / `PINVAL_ENABLED=0` → آشکارساز ثبت نمی‌شود = صفر کار پس‌زمینه؛ هیچ کد دیگری نمی‌شکند (refiner فقط روی کاندیدای همان ستاپ اجرا می‌شود که وجود ندارد). ابزارهای ALBROX در کارت/چارت VSM بخشی از سبک VSM است و به این پرچم‌ها کاری ندارد.
- **TLBREAK دو پرچم داشت:** `VIVA_TLBREAK_ENABLED=0` فقط لین محصول را می‌بست ولی لین legacy با `EXPERIMENTAL_TLBREAK_ENABLED` (پیش‌فرض **true**!) پشت صحنه اجرا و انتشار می‌کرد → پیش‌فرض حالا **false** (کاملاً opt-in). روی ریلوی هم `EXPERIMENTAL_TLBREAK_ENABLED=0` بگذارید.
- «اسپات» دو موتور است: `SPOT_ENGINE_ENABLED` (لین V7 در main.py؛ قرارداد release خودش آن را ۰ نگه می‌دارد) و `SMART_MONEY_SPOT_HUNTER_ENABLED` (سرویس spot_hunter؛ پیش‌فرض true!) — برای خاموشی کاملِ آنچه در /health با نام `spot_hunter_*` می‌بینید کلید دوم را ۰ کنید.
- خاموشی‌ها در سطح «شروع نشدن ورکر/آشکارساز» هستند نه صرفاً عدم انتشار — منبعی بیهوده نمی‌سوزانند.

---

## ضمیمه ۳ (۲۰۲۶-۱۲-۲۰) — گشاد کردن قیف VSM با شواهد تولید

**داده تولید (۰۷:۳۶Z):** ۱۷۹ اسکن، فقط ۲۲ بررسی عمیق (۰٫۱۲/اسکن)، صفر سیگنال — موتور زنده ولی قیف «واجد شرایط» ≈ ۱ نماد در هر سیکل (فرمول پایدار: deep/سیکل = N×120s/cooldown ⇒ N≈1). مقصران اصلی: (۱) `metadata_empty cycle_skipped` — منبع متادیتای CoinGecko (رایگان، بدون کلید) روی IP ریلوی مدام rate-limit می‌شود و کل سیکل را می‌کشت؛ (۲) سخت‌گیری `not info` — لیست vetting موتور اسپات (که مگاکپ/میم را عمداً حذف می‌کند) به‌عنوان شرط عضویت universe فیوچرز استفاده شده بود و بیشتر نمادهای پرحجم رد می‌شدند؛ (۳) زنجیره‌ی AND هفت‌گانه گیت‌های سیگنال.

**رفع‌ها:**
- `metadata_empty` ⇒ «flow-only» با بودجه عمیق محدود (۳)، نه سیکل مرده؛ ردیف‌های بدون متادیتا با جریمه اولویت (−۲۰) واجد شرایط می‌مانند.
- کف حجم ۳۰M→۸M$ (ourbit 5M→3M)؛ عمیق ۶/سیکل؛ کول‌داون عمق ۱۰ دقیقه؛ `accum_max_rate_24h` 0.12→0.20 (روزهای قوی بازار سوزانده نشوند)؛ `min_score` 58→55.
- تریگر ترکیبی: شعله‌وری حجم **یا** جریان واقعی سنگین (|CVD 1h| ≥ ۲× کف نسبی). کف CVD: max($45K، ۶٪ حجم ۱ ساعت). دفتر: سمت قوی ۵٪ ≥۱.۰۵× + کف نوتریال دو سمت $60K (گیت باند ۱۰٪ حذف شد — نویز بود).
- **رگ‌بندی کامل:** هر رد با دلیل شمرده می‌شود → `/health` شمارنده‌های `futures_flow_u_*` (قیف universe) و `futures_flow_g_*` (گیت‌های سیگنال) + `futures_flow_meta_empty` — هر سکوتی در آینده با یک نگاه به /health قابل تشخیص است.
- ضداسپام سر جایش: ≤۳ کارت/ساعت + ۶ ساعت/نماد (گلوگاه باید سقف انتشار باشد نه کشف).

## ضمیمه ۴ (۲۰۲۶-۱۲-۲۱) — عکس کامل وضعیت: سیم‌کشی البروکس + ممیزی منابع

### الف) نسخه مستقر و سیم‌کشی چارت VSM→البروکس (PR #33، release `5d9738a`)
- VSM فقط نماد/ورود/جهت را انتخاب می‌کند؛ بقیه با انجین‌های البروکس (بدون تغییر تنظیماتشان): استاپ ساختاری ضدشکار، نردبان ۳ هدفی از زون‌های Supply/Demand، تریلینگ (پس از TP1 روی ورود / پس از TP2 روی TP1)، مدیریت سرمایه (`compute_smart_money_mm`)، و رندر با همان رندرر چارت‌های والتها (پترن/ترندلاین/پیوت/زوم/کندل لایو/پنل اطلاعات/فوتر).
- ماژول `smart_money/vsm_albrox.py` فقط «صدازننده» است؛ `albrox.py`/`aggregate.py`/`messages_v7` دست‌نخورده‌اند. fallback کامل به مسیر قدیمی flow در هر خطا (سیگنال هرگز افت نمی‌کند). تله‌متری: `futures_flow_albrox_ok` / `futures_flow_albrox_fallback`.
- اثبات بصری: چارت دمو با نوار سوئینگ‌دار `CHANNEL_ASCENDING` را قفل و رسم کرد (خطوط کانال، پیوت‌ها، زون SUPPLY·POI، ابزار کامل) — عین نمونه‌های ZEC/ENA.

### ب) ممیزی پس‌زمینه (۲۰۲۶-۱۲-۲۱) — نتیجه: هیچ انجین اضافه‌ای روشن نیست
| چه چیزی | وضعیت | دلیل/سند |
|---|---|---|
| جمنای/هر AI | **خاموش قطعی (۳ لایه)** | کد پیش‌فرض `0` + نیاز به `GEMINI_API_KEY` + `CONTROL_VALUES` در هر استقرار `GEMINI_ADVISOR_ENABLED=0` را پین و راستی‌آزمایی می‌کند (`set_release_runtime_controls.py` + `railway-deploy.yml:304` + تست‌های قرارداد) |
| ستاپ‌های قبل (ALBROX/TECHCLASSIC/TLBREAK/PINVAL/SPOT) | خاموش = هیچ مصرف | دتکتورها هرگز ثبت نمی‌شوند (`setups_v7`)؛ `SPOT_ENGINE_ENABLED=0` هر استقرار پین می‌شود |
| لوپ‌های فعال | همه متعلق به پروژه فعلی | smart-money: lease/fill/reconcile/registry/ranking/discovery/report/aggregate/publication-gate/outbox/aggregate-outbox/spot-hunter/ourbit-innovation/futures-flow + ربات: realtime-execution/candidate-monitor + scheduler + نگهبان هزینه |
| تردهای WS هایپرلیکوید | ایمن | heartbeat فقط یک‌بار هر اتصال؛ watcherها پس از اتمام اتصال خارج می‌شوند |

### ج) RAM — تنها متریک بالا (گزارش مالک: CPU و غیره < ۷ سنت/۲۴ ساعت)
- ابزار دیدن پاسخ اضافه شد: بلوک `process` در `/health` = `rss_mb` / `peak_rss_mb` / `threads` / `thread_names` (فهرست زنده تردها، حداکثر ۴۸ نام یکتا). هر موتور اضافه یا نشتی به‌صورت «نام ترد ناشناخته» یا «رشد پیوسته rss» دیده می‌شود.
- نشتی‌زدایی: کش کندل‌های Ourbit سقف‌دار شد (`_CACHE_MAX_ENTRIES=2048` با اخراج انقضا-اول). سایر نگهبان‌ها از قبل موجودند (tape 896 / quality-hold 700 / دنباله‌های محدود).
- عدد RSS سالم برای این پروسه (pandas+numpy+ماتپلاتلیب+فونت‌ها+کش‌ها) معمولاً چند صد مگابایت است؛ اگر در `/health` مقدار `rss_mb` ثابت بود = همه مصرف متعلق به همین پروسه/پروژه است. «پلن RAM ریلوی» (اشتراک سرویس) را با این عدد مقایسه کن — اگر پلن چند گیگ ولی مصرف صدها مگ است، کاهش پلن = صرفه‌جویی مستقیم.
- سطح اکانت ریلوی (سرویس‌های دیگر/بیهوده) فقط از داشبورد ریلوی قابل فهرست است؛ در هر گزارش به مالک یادآوری شود.

### د) دستورالعمل ایجنت بعدی
1. `/health` را بخوان: `process.thread_names` باید فقط نام‌های آشنای بالا باشد؛ `rss_mb` نباید روند صعودی پیوسته داشته باشد؛ `futures_flow_errors` باید غایب/صفر باشد.
2. هر ترد/نام ناشناخته = قطع فوری همان موتور + گزارش. هرگز پرچم خاموش مالک را روشن نکن.
3. تغییرات جدید VSM/البروکس فقط از مسیر تست→PR→CI→ادغام→استقرار (`railway-deploy.yml` با `confirm=DEPLOY`) → راستی‌آزمایی `boot_sha` در `/health`.
