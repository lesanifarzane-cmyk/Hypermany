# سند جامع هندآف و ادامه کار — پروژه VIVA Hypermany (ربات سیگنال و اسمارت‌مانی)

> **دستورالعمل فوری برای سشن جدید / ایجنت بعدی:**
> اگر کاربر این پروژه را در یک سشن تازه ادامه داد، **پیش از هر تغییری** این فایل را به‌طور کامل بخوان. همچنین سند قوانین ایستاده کاربر در `docs/smart_money/قوانین_و_خواسته_ها.md` را در نظر داشته باش.
> **هشدار امنیتی:** هرگز توکن، پسورد، کلید API یا فایل‌های رمز (مثل `/tmp/arena-coding-uploads/github-recovery-codes.txt`) را نخوان، چاپ نکن یا در کد/سند/کامیت ننویس.

---

## ۱. هویت پروژه و وضعیت فعلی پروداکشن

- **مخزن گیت‌هاب:** `lesanifarzane-cmyk/Hypermany`
- **مسیر لوکال در سندباکس:** `/home/user/Hypermany`
- **برنچ اصلی پروداکشن (بسیار مهم):** **`release`** — نه `main`! (برنچ `main` روی کامیت قدیمی‌تر `7ea00475eb34c5a54a698e60ffea78fcbaedc5e0` مانده است؛ تمام PRها و دیپلوی‌ها **باید** به `release` باشند.)
- **آخرین وضعیت دیپلوی پروداکشن (`Setup 4 / production` در Railway):**
  - آدرس سلامت: `https://setup-4-production-33d81796.up.railway.app/health` (و `/healthz`)
  - **آخرین وضعیت تاییدشده (PR #23 دیپلوی‌شده + PR #24 در حال ادغام):**
    - **PR #22 (T28 — 2026-12-18):** مرج‌شده در `release` با SHA `a2f402c19afdfb0ccd48b4bb17c2f0d5b5ada9a7` (deploy `50352730534`، `3m16s`، `95` کلید محیطی، `boot_at=2026-12-18T17:45:42Z`). در ۱.۵ ساعت اول اجرا: `CPU 5.67%`، `0` خطا، `armed=1 / disarmed=0` (قبلاً `36/36` بود)، `0` لوپ `discovery` اضافی (قبلاً `67` بود)، `spot_hunter_scans=6 / sent=4`، `ourbit_innovation_scans=18 / sent=2`.
      1. **مدیریت سرمایه ثابت کراس (`smart_money/aggregate.py`, `smart_money/albrox.py`):** مبنای کل حساب **`$1,000`**، حالت **`CROSS` (کراس)**، مارجین ثابت **`$50`** به ازای هر پوزیشن (۵٪ حساب؛ در دوپله‌ای `$25 + $25` و در تک‌پله‌ای `$50`)، حفظ اهرم هوشمند بر اساس `SL` و تایم‌فریم (`1H ≤ 10x`, `4H ≤ 7x`, `1D ≤ 5x`)، محاسبه `quantity = notional / entry` و محاسبه تمام سود/ضررهای ورود، `TP HIT` و `EXIT` مستقیماً بر مبنای مقدار کوین فعال (`qty`) و نسخه `MM_PLAN_VERSION = "SM_MM_CROSS_50_V2"` (بازمحاسبه خودکار پوزیشن‌های قدیمی فاقد نسخه جدید).
      2. **حذف فریز ۱۰–۲۵ دقیقه‌ای و هم‌ترازی `ENTRY 1` با `LIVE` (`smart_money/runtime.py`, `smart_money/aggregate_runtime.py`, `smart_money/albrox.py`, `smart_money/store.py`):** پذیرش ارتقای رو به بالای `TIER_B -> TIER_A` در `_evaluate_publication_gate`، توقف `bootstrap` ۱۵ دقیقه‌ای در `≥ 90%` هدف، `refresh_ourbit_live_price` (میکروکش ۸ ثانیه‌ای)، افزایش سقف اختلاف `live_price` (`0.25`) و `mark_price` (`0.20`)، بازتراز خودکار `_reanchor_trade_to_live`، `aggregate_published_at_ms`، جلوگیری از شمارش شدوی قبل از `created_at_ms`، و زمان بسته شدن کندل برای `TP HIT`/`EXIT`.
    - **PR #23 (T29 — 2026-12-18 — ارتقای تشخیص زودهنگام و بازطراحی کارت Ourbit Innovation Zone):**
      1. **یافته‌ها از دیتای زنده Ourbit API (`PMM/USDT`, `UBO/USDT`, `BMC`, `BDM`, `MQX`):** ردیف «حجم تکمیل شده» در Ourbit همان **`volume_base` (تعداد توکن)** است (فیلد `q`). ربات بازارساز در حالت خواب `q` را در بازه بسیار بسته نگه می‌دارد (`PMM`: `33–44` میانه `40`، `UBO`: `182–298` میانه `246` حتی هنگام ریزش/رشد قیمت). در شروع پامپ، `q` در `Min5` ناگهان `5.1×` (`PMM` در `20:55` تهران، `$28.5`، `$5.7K`) و `8.3×` (`UBO` در `19:35` تهران، `$0.14`، `$295`) جهش کرد؛ اما موتور قبلی به دلیل خواندن فقط `Min15` بسته و کف دلاری بالا (`$8K` / `$25K`) به ترتیب `38` و `58` دقیقه دیرتر هشدار داد. همچنین `Min3` در Ourbit پشتیبانی نمی‌شود (`code=500`) و `Min1`/`Min5` پشتیبانی می‌شوند.
      2. **تشخیص زودهنگام `EARLY_IGNITION` با صفر درخواست HTTP اضافه (`data/ourbit_spot.py`, `smart_money/ourbit_innovation.py`):** افزودن `Min1`/`Min5` به `step_sec` در `get_ourbit_spot_klines`؛ خواندن ۱ درخواست `Min5` (`limit=144` = ۱۲ ساعت) و تجمیع داخلی به `Min15` (`aggregate_bars_to_15m`)؛ افزودن `detect_5m_base_ignition` بر پایه `volume_base` (بررسی ۲ کندل بسته آخر + کندل در حال تشکیل با نسبت `≥ 4.0×` بسته / `≥ 5.0×` زنده و کف `$150` و فیلتر کندل سبز/توکن‌های مرده) و استفاده از `close` تازه کندل به جای کش ۲۰ دقیقه‌ای `symbols` برای قیمت لحظه‌ای.
      3. **رفع ۲ باگ پنهان پروداکشن:** (الف) فراخوانی `self._depth(pair, limit=20)` تا قبل از این به دلیل نبود پارامتر `limit` در `get_ourbit_spot_depth` با `TypeError` بی‌صدا شکست می‌خورد؛ پارامتر اختیاری `limit: int = 0` اضافه شد، فراخوانی به `self._depth(pair)` اصلاح شد و `compute_orderbook_summary` عمق `5%` و `20%` خرید/فروش و نسبت را ذخیره و نمایش می‌دهد. (ب) گارد `recent_30m_vol_usd` در `detect_dormancy_wakeup` تا پس از پایان موج و خوابیدن دوباره حجم (مثل `UBO` در `22:13` تهران) هشدار «بیداری تازه» ارسال نشود.
      4. **بازطراحی کارت‌های Ourbit Innovation Zone (`format_innovation_{spike,listing,invalidation}_card`):** بنر برجسته و بولد نام ارز در بالای کارت با ایموجی مرتبط، فاصله تنفس بین بخش‌ها، ایموجی اختصاصی هر بخش، نمایش زمان تهران (کندل و ارسال)، قیمت لحظه‌ای، همزمان «حجم تکمیل‌شده (تعداد توکن)» و حجم دلاری، عمق دفتر سفارش `5%`/`20%`، و بخش مستقل **«پیشنهاد قیمت ورود (صرفاً جهت بررسی)»** مشروط به ادامه حجم تکمیل‌شده در کندل بعدی.
    - **PR #24 (2026-12-19 — قیف Spot Hunter و کادنس ۱۲۰ ثانیه — قانون کاربر):** کف مارکت‌کپ `Spot Hunter` از `$50M` به **`$8M`** و گیت حجم جهانی ۲۴س **`> $2M`** (سخت‌گیرانه؛ فیلد جدید `volume_24h` در متادیتای CoinGecko)؛ باز کردن پنجره نرخ ۲۴س به `-14%..+300%` و دو لاین جدید **`EXPLOSIVE`** (شکار پامپ‌های واقعی مثل `PMM` که با فیلترهای قدیمی رد می‌شدند؛ بازدهی ۲۴س `> +35%` یا کندل ۲س `> +24%` با `vol >= 3x` و `buy >= 52%`، سقف قیمت `$60`) و **`BOTTOM_ACCUM`** (انباشت واقعی در کف: `vol >= 2x`، `buy >= 55%`، `lift >= +3pp`، `dist_low <= 20%`، `ret ۲س <= +6%`)؛ کادنس `Ourbit Innovation` از `300s` به **`120s`** (بدون کلید env جدید — default کد؛ تست بک‌تست تحلیلی: هشدار `PMM` ساعت `20:57` تهران به‌جای `21:33`، `UBO` حدود `19:37`)؛ اصلاح ۲ ناهماهنگی سند با کد (`EARLY_IGNITION` در لیست دیتکتورها، منبع کندل `Min5 limit=144`، کف عمق `$10K`).
  - **لنگر بازگشت امن (Rollback Anchor — PR #9):** `ce2ee259d196661276b1e78ea1a03d5a242b824e` (deploy `28ee50a1-43e8-45bf-8d4b-46bbc65b6c65`, run `49808527202`).
  - **بکاپ RLS سوپابیس:** workflow run `49693476808` (artifact `16950932914`).
- **دیتابیس Supabase (PostgreSQL 17.11):**
  - `project_ref`: `esxjzxktsiacglnbzlyu` (حجم پس از پاکسازی فاز ۱ حدود `220 MB`؛ ۱۲ جدول `smart_money_*` + `bot_kv` + `signal_public_code_registry`).
  - **کانکتور Supabase** در صورت روشن بودن از سمت کاربر، با `list_connector_tools("supabase")` و `call_connector_tool` قابل استفاده است.
- **نکته مهم درباره Arena و ریست شدن `HEAD`:**
  - هر سشن Arena روی **یک برنچ اختصاصی** (مثل `arena/<id>-hypermany`) کار می‌کند. هرگز برنچ جدید نساز، `checkout` به برنچ دیگر نزن و به برنچ دیگر push نکن.
  - Arena ممکن است بین دو turn یا در ابتدای برنچ جدید، `HEAD` را از `main` (`7ea0047`) بسازد یا ریست کند. همیشه ابتدا با `git log -n 3` چک کن؛ در شروع سشن تازه (وقتی تغییرات ذخیره نشده نداری) با `release` سینک کن:
    ```bash
    git fetch --no-tags origin +refs/heads/release:refs/remotes/origin/release
    git reset --hard origin/release   # یا --mixed اگر ادیت uncommitted داری
    ```
  - هیچ‌وقت `git add -A` نزن (فقط فایل‌های مشخص را `git add` کن).
  - **قانون حیاتی (درس ۲۰۲۶-۱۹-۱۲):** هیچ کاری را فقط لوکال نگه ندار! سشن‌های قبلی اصلاحات (قیف `$8M/$2M`، کادنس `120s` و …) را روی برنچ‌های موقت لوکال (`arena/e6864323-hypermany` و commit `95499b1`) نوشتند ولی **push نکردند** و Arena همه را پاک کرد. هر تغییر باید در همان سشن push و PR شود.

---

## ۲. تاریخچه کامل تغییرات (از ابتدا تا امروز)

| PR / مرحله | کامیت `release` | خلاصه دقیق تغییرات |
|---|---|---|
| **M-A تا PR #9** | `ce2ee259` | پایدارسازی رادار Smart Money (هایپرلیکوئید)، تفکیک کانال Primary/Details، لنگر Rollback امن (`49808527202`). |
| **PR #12** | `bf4dc15a` | بهبودهای Smart Money Aggregate و رجیستری (deploy `49943185071`). |
| **PR #13–#14** | `795217b` | فاز ۱ پاکسازی/نگهداری دیتابیس (`database/retention.py`) و استیکر جداکننده مشترک کانال‌ها (`sm_sep_file_id_v1:89fa85d1ed2e`) و فاز ۲ اولیه `Spot Hunter` (`smart_money/spot_hunter.py`). |
| **PR #15** | `7abbefb` (`fb60dbf`) | فاز ۳: رصدخانه خصوصی `Ourbit Innovation Zone` (`smart_money/ourbit_innovation.py`) با بررسی انحصار و اسپایک ۱۵ دقیقه‌ای. |
| **PR #16** | `d8e4f867` (`3ffee90`) | تسریع تخلیه یک‌باره `smart_money_events` (کاهش حجم دیتابیس از `550 MB` به `220 MB`؛ حذف `241,333` ردیف قدیمی؛ deploy `49968692600`). |
| **PR #17** | `acd4f43` (`dbe3fc1`) | رفع باگ جفت‌ارزهای منقضی/تایم‌استمپ ISO در Spot Hunter، افزودن گیت اعتبار پروژه (CoinGecko + Binance `bapi`)، اولویت‌بندی بر اساس `rolling 2h` و حالت `PERSISTENT` (deploy `50058493332`). |
| **PR #18** | `f49285d` (`f1e6dc0`, `402bb0e`) | رفع کامل نمایش تگ‌های HTML خام تلگرام (`sanitize_telegram_html` و `DetailsChartPublisher.send_text`)، سرکوب سیگنال‌های قدیمی `ALBROX`/`TLBREAK` در کانال میان‌مدت و `PINVAL` در کانال کوتاه‌مدت، ارتقای کشف Ourbit Innovation به ۳ لایه (اطلاعیه + `listedon.org` + کاتالوگ `catalog_probe_per_step=3`) + دیتکتور `VOLUME_IGNITION` (deploy `50109245892`). *(نکته: در این PR، Spot Hunter موقتاً به کانال میان‌مدت منتقل شد که در PR #19 طبق اصلاح کاربر به کانال اسپات بازگردانده شد.)* |
| **PR #19** | `a557c7d` (`9b8d236`) | **تثبیت مسیریابی دقیق ۵ کانال:** بازگرداندن Spot Hunter به `CHAT_ID_SPOT` (`VIVA-MON-SPOT`) و انتقال گزارش‌های تجمعی ۲ ساعته (`ACTIVITY`/`GOLD`) از کانال چارت به `CHAT_ID_TF_2H_4H` (`VIVA-MON-AlboroxAndTLB`)، با حفظ سرکوب `ALBROX`/`TLBREAK` (deploy `50139969527`، تاییدشده با پینگ یک‌باره `20261217-pr19`). |
| **PR #20** | `d5126057` (`3c315d8`) | اجرای هر **۵ پیشنهاد** تاییدشده کاربر با حداقل مصرف Railway و **۰ کلید env جدید**: (۱) Spot Hunter دو لایه `CORE` + `HIGH-GROWTH` + Gate.io/Bitget برای Stage B؛ (۲) واچ‌لیست دستی در `bot_kv`؛ (۳) رفع تله کندل اول (`real_launch_vwap`)؛ (۴) `STEALTH_ACCUM` + `DORMANCY_WAKEUP` + عمق بوک تنبل؛ (۵) پیام صمیمی «ویوا عزیز» در کارت پیش‌لیست/شمارش معکوس (فقط انحصاری اوربیت) + همین سند هندآف. |
| **PR #21** | `59b7ade` (`ab4c397`) | رفع `FAILED_ISOLATED` ناشی از تغییر نام کانال‌ها در تلگرام: افزودن `enforce_title=False` در بوت `smart_money/runtime.py` (تایید سخت‌گیرانه `getMe` + `chat_id` عددی + `type == 'channel'` + `can_post_messages` حفظ شده، اما تغییر عنوان کانال فقط `warning` می‌زند؛ پیش‌فرض `enforce_title=True` برای تست‌های قدیمی دست‌نخورده) + retry تا ۳ بار برای خطاهای گذرای تلگرام هنگام `verify_destination()`. |
| **PR #22** | `a2f402c` (`ae9bdc6`) | `SM_MM_CROSS_50_V2`: افزایش سقف اهرم Position Monitor به `$1000` مارجین با اهرم ثابت `50x` کراس (کارت «لانگ/شورت ۱ از ۳»). |
| **PR #23** | `0dbdda9` (`074c7b0`) | T29: دیتکتور جهش زودهنگام `EARLY_IGNITION` (`detect_5m_base_ignition` با کندل در حال شکل‌گیری)، تغییر منبع کندل Ourbit Innovation به `Min5 limit=144` + تجمیع به ۱۵م، باندهای عمق بوک ۵٪/۲۰٪، گارد موج خوابیدگی ۳۰ دقیقه‌ای، رفع `maintenance` در تست خط فرمان. |
| **PR #24 (این سشن)** | (در حال ادغام) | قیف جهانی `Spot Hunter` طبق قانون ۲۰۲۶-۱۹-۱۲: کف مارکت‌کپ **`$8M`** (از `$50M`)، حجم جهانی ۲۴س **`> $2M`** (سخت‌گیرانه از `volume_24h` CoinGecko)؛ لاین **`EXPLOSIVE`** (شکار حرکت انفجاری: بازدهی ۲۴س `+35%..+300%` یا کندل `> +24%` با `vol >= 3x` و `buy >= 52%`، سقف قیمت `$60`)؛ لاین **`BOTTOM_ACCUM`** (انباشت واقعی در کف)؛ باز شدن پنجره نرخ ۲۴س تا `+300%`؛ کادنس `Ourbit Innovation` **`120s`** (از `300s`)؛ افزودن `volume_24h` به متادیتای CoinGecko؛ به‌روزرسانی همین سند. |

---

## ۳. نقشه دقیق و تاییدشده ۵ کانال تلگرام (قانون قطعی کاربر)

هر تغییری در آینده **باید** این مسیریابی را دست‌نخورده نگه دارد (همه با `parse_mode="HTML"` و کدهای عمومی `VIVA-HYMY-P*` برای فیوچرز و `VIVA-HYMY-S*` برای اسپات؛ `SMART_MONEY_TELEGRAM_BOT_TOKEN == TELEGRAM_TOKEN`؛ استیکر جداکننده `sm_sep_file_id_v1:89fa85d1ed2e`):

| نقش | نام واقعی کانال | `chat_id` | متغیر Env پیش‌فرض (با override) | محتوای مجاز | محتوای سرکوب‌شده / ممنوع |
|---|---|---|---|---|---|
| **۱. فیوچرز اصلی (`PRIMARY`)** | `VIVA-MON-SIGNALS` | `-1003915517132` | `SMART_MONEY_TELEGRAM_CHAT_ID` | هشدارهای اولیه و تاییدیه معاملات Smart Money (هایپرلیکوئید) | هیچ تغییر نده |
| **۲. چارت و جزئیات (`DETAILS`)** | `VIVASMC-Chanel` | `-1004445510338` | `SMART_MONEY_DETAILS_CHAT_ID` | چارت‌ها و جزئیات پوزیشن‌ها (و fallback اگر `activity_reports` نباشد) | گزارش‌های ۲ ساعته `ACTIVITY` دیگر اینجا نمی‌روند |
| **۳. اسپات (`SPOT`)** | `VIVA-MON-SPOT` | `-1004344011522` | `SPOT_HUNTER_CHAT_ID` → `CHAT_ID_SPOT` | **Spot Hunter** (متنی، دو لایه `CORE` + `HIGH-GROWTH` + `⭐ WATCHLIST`) | موتور قدیمی `SPOT_ENGINE_ENABLED=0` |
| **۴. میان‌مدت (`TF_2H_4H`)** | `VIVA-MON-AlboroxAndTLB` | `-1004348852615` | `ACTIVITY_REPORTS_CHAT_ID` → `CHAT_ID_TF_2H_4H` → `CHAT_ID_SWING_MID` | **گزارش‌های تجمعی ۲ ساعته** (`ACTIVITY` / `GOLD` با HTML امن) | سیگنال‌های قدیمی `ALBROX` و `TLBREAK` سرکوب شده‌اند |
| **۵. کوتاه‌مدت / اوربیت (`TF_15M_1H`)** | `VIVA-MON-Pinval` | `-1003954667515` | `OURBIT_INNOVATION_CHAT_ID` → `CHAT_ID_TF_15M_1H` → `CHAT_ID_SWING_SHORT` | **Ourbit Innovation Zone (فقط توکن‌های انحصاری اوربیت!)** | سیگنال‌های قدیمی `PINVAL` سرکوب شده‌اند؛ **توکن غیرانحصاری ممنوع** |

- **کلیدهای پینگ تست یک‌باره در `bot_kv`:** `sm_channel_test_ping:*` (`spot_hunter` و `activity_reports` با تگ `20261217-pr19`، پیام‌های `12697` و `1340`؛ `ourbit_innovation` با تگ `20261217-pr18`، پیام `4619`).

---

## ۴. ساختار و سیم‌کشی کامل (Wiring Map) فایل‌به‌فایل

### الف) نقطه ورود و زیرساخت
- `combined_service.py`: اجرای هم‌زمان سرویس اصلی + Waitress HTTP و ترد ایزوله Smart Money (`_start_smart_money_isolated`). خطوط `101–108` برخورد `config.telegram_chat_id` با ۱۲ کانال محافظت‌شده را چک می‌کنند (فاز ۲ و ۳ را جدا نگه دار).
- `runtime_http.py`: سرور WSGI با **فقط دو** مسیر `/healthz` و `/health` (آمار زنده `boot_sha`, `phase`, `lease_owner`, `registry`, شمارنده‌های `spot_hunter_*`, `ourbit_innovation_*`, `last_error`).
- `main.py`: حلقه اصلی بات، نگهداری دوره‌ای و موتور قدیمی اسپات.
- `database/bot_kv.py`: توابع `get_json` / `set_json` برای جدول `bot_kv`. **قانون:** کلیدهای جدید حتماً با پیشوند `sm_spot_hunter:` / `sm_ourbit_innovation:` / `sm_` باشند (هرگز `spot_` نگذار).
- `database/retention.py`: پاکسازی تدریجی `smart_money_events` (`_drain_sql`) و مدیریت حجم دیتابیس.
- `database/db.py`: لایه اتصال `_PgConn` (**نکته:** `?` را خودکار به `%s` تبدیل می‌کند).

### ب) لایه داده اسپات و صرافی‌ها
- `data/ourbit_spot.py`: کلاینت عمومی کش‌شده اسپات (بدون کلید API!):
  - **Ourbit:** `get_ourbit_spot_symbols`, `normalize_ourbit_symbol_row`, `get_ourbit_spot_klines`, `get_ourbit_spot_deals`, `get_ourbit_spot_depth`, `get_ourbit_notices`, `get_ourbit_article_html`, `aggregate_bars_to_2h`.
  - **Binance Vision & Public:** `get_binance_spot_24h_tickers`, `get_binance_spot_rolling_tickers`, `get_binance_spot_klines`, `get_binance_spot_base_set`, `www.binance.com/bapi/...` (فیل-اوپن).
  - **Gate.io (جدید در PR #20):** `get_gate_spot_tickers` (۱ GET کش ۱۰ دقیقه)، `get_gate_spot_klines`, `get_gate_spot_deals`, `get_gate_spot_depth`.
  - **Bitget (جدید در PR #20):** `get_bitget_spot_tickers` (۱ GET کش ۱۰ دقیقه)، `get_bitget_spot_klines`, `get_bitget_spot_deals`, `get_bitget_spot_depth`.
  - **MEXC:** `get_mexc_spot_base_set` (فقط برای بررسی انحصار در Innovation Zone؛ برای Stage B استفاده نمی‌شود چون نقدشوندگی اسمال‌کپ‌های نمونه در MEXC بسیار ضعیف‌تر از Gate/Bitget بود).
  - **اعتبارسنجی و فیلتر:** `is_pure_crypto_spot_asset` (میم‌کوین‌ها را برای Ourbit Innovation مجاز می‌گذارد، استیبل‌کوین/مگاکپ/سهام Ondo/توکن اهرمی را رد می‌کند)، `is_credible_spot_asset` (میم/فن‌توکن/تپ‌تو‌ارن/`monitoring`/`st_label`/`1000*` را رد می‌کند؛ `max_seed_rank=200` در پیش‌فرض)، `get_credible_spot_metadata` (CoinGecko با کش **۶ ساعته** + stale-while-revalidate **۷ روزه**؛ تا ۵ صفحه برای `max_rank=1200` با مکث ۲.۲ ثانیه بین صفحات؛ در حالت `max_rank > 300` یا `min_mcap_usd < 50M`، `seed_cap = max_rank` است تا ارزهای معتبر مثل `INIT/EDEN/AT/SAPIEN/ZAMA` حذف نشوند).
- `data/ourbit.py`: **فقط فیوچرز** (برای اسپات استفاده نکن!).
- `data/{fetcher,marketcap,ranking,universe}.py`: `MarketBundle` و لیست `fallback_crypto_bases()`.
- `analysis/models.py`: کلاس `SignalCandidate` (در `core.models` نیست!).

### پ) هسته Smart Money (`smart_money/`)
- `smart_money/config.py`: `SmartMoneyConfig.from_env()` و پیش‌فرض‌های کانال‌ها و توکن‌ها (`spot_hunter_*`, `activity_reports_*`, `ourbit_innovation_*`).
- `smart_money/runtime.py`: ارکستراتور اصلی (`SmartMoneyRuntime`):
  - `_build_activity_reports_publisher()`
  - `_maybe_start_spot_hunter()` (سیم‌کشی `gate_*`, `bitget_*`, `use_default_watchlist=True`، چک عدم برخورد با سایر کانال‌ها، چک `SPOT_ENGINE_ENABLED` فقط روی `CHAT_ID_SPOT`).
  - `_maybe_start_ourbit_innovation()` (سیم‌کشی `depth_fn=get_ourbit_spot_depth`).
  - نکته: `self._inc(name)` **فقط ۱ آرگومان** می‌گیرد!
- `smart_money/aggregate_runtime.py`: `AggregateOutboxWorker` — پیام‌های `destination=="DETAILS"` و `kind=="ACTIVITY"` را به `activity_reports` (کانال میان‌مدت) می‌فرستد و بقیه را روی `details` (کانال چارت) نگه می‌دارد.
- `smart_money/telegram.py`: `sanitize_telegram_html`, `strip_telegram_html`, `DetailsChartPublisher.send_text`, `SimpleChannelPublisher.{send,send_text}`, `OutboxWorker`, `ChannelSeparatorHelper`.
- `smart_money/spot_hunter.py`: کل منطق شکار اسپات (جزئیات در بخش ۵).
- `smart_money/ourbit_innovation.py`: کل منطق رصدخانه انحصاری اوربیت (جزئیات در بخش ۵).
- `smart_money/{aggregate,tiers,charts,formatting,store,discovery,selection,classifier,hyperliquid,models,patterns,albrox,analytics,publish_rules,ids,symbol_source,symbols,universe_feed}.py`: پایپلاین رادار فیوچرز هایپرلیکوئید.
  - **نکته حیاتی:** در `smart_money/aggregate.py:915` عبارت خام `>75%` را **تغییر نده** (`tests/test_smart_money_aggregate.py:166` آن را عیناً چک می‌کند؛ `sanitize_telegram_html` هنگام ارسال Escape می‌کند).

### ت) بات و ارسال
- `bot/messages_v7.py`: تابع `tf_channel_publish_confirmed` که `ALBROX`/`TLBREAK` (میان‌مدت) و `PINVAL` (کوتاه‌مدت) را هنگام فعال بودن Smart Money سرکوب می‌کند. به `_setup_announce_channel` دست نزن!
- `bot/telegram_bot.py`: `sendMessage` / `sendPhoto` با `parse_mode="HTML"`.

### ث) عملیات و CI/CD
- `ops/railway/env_mon_setup.manifest.json`: **دقیقاً `95` کلید** در `keys` + لیست `code_default_controls_not_uploaded` (باید کاملاً مجزا باشند).
- `.github/workflows/tests.yml`: اجرای تست‌ها روی Python 3.11 و ساخت تگ `ci/release-<sha>` پس از پاس شدن روی `release`.
- `.github/workflows/railway-deploy.yml`: دیپلوی به `Setup 4 / production` (ورودی اجباری `confirm=DEPLOY`، همگام‌سازی دقیق ۹۵ کلید، ساخت تگ `deploy/production-<sha>`).
- `.github/workflows/{railway-ops,railway-readiness-watch,viva-diag}.yml`: ابزارهای عیب‌یابی/عملیات.

---

## ۵. معماری و آستانه‌های دقیق هر ۳ زیرسیستم

### ۵.۱. Spot Hunter (`smart_money/spot_hunter.py` → `VIVA-MON-SPOT`)
- **دوره اجرا:** هر `900s` (۱۵ دقیقه) | تاخیر اولیه `120s` | `max_price_usd=$15.0` | `min_score=65` | کول‌داون `8h` (یا `4h` اگر امتیاز `+15` بیشتر شود) | سقف ارسال `4` پیام در هر ۲ ساعت | KV: `sm_spot_hunter:state_v1`.
- **دو لایه پروژه (هر دو در یک کانال با برچسب واضح) — قیف جهانی (قانون کاربر ۲۰۲۶-۱۹-۱۲):** رتبه CoinGecko `1..1200`، **مارکت‌کپ `>= $8M`** (کف یکپارچه — پایین‌تر از `$50M` قدیمی)، **حجم جهانی ۲۴س `> $2M`** (سخت‌گیرانه؛ از `volume_24h` در متادیتای CoinGecko)، فقط توکن‌های کریپتوی خالص (بدون توکنیزه/استیبل/فن‌توکن).
  1. **`CORE`:** رتبه `<= 300` و مارکت‌کپ `>= $8M`.
  2. **`HIGH-GROWTH`:** رتبه `<= 1200` و مارکت‌کپ `>= $8M` (در کارت با `⚡ رده پروژه: HIGH-GROWTH (اسمال‌کپ · ریسک بالاتر)` مشخص می‌شود).
- **واچ‌لیست دستی اختصاصی (`sm_spot_hunter:watchlist_v1` در `bot_kv`):**
  - پیش‌فرض ۱۳ توکن پایه (`DEFAULT_WATCHLIST_BASES`): `O, JCT, BTW, AT, EVAA, ICNT, SAPIEN, FIGHT, INIT, EDEN, AKE, ZAMA, IRYS` (تا سقف ۳۰ نماد؛ کش ۱۰ دقیقه‌ای در RAM؛ بدون نیاز به ری‌استارت یا کلید Railway جدید).
  - نمادهای واچ‌لیست فیلترهای رتبه، مارکت‌کپ، `seed`، سقف `max_price_usd` و سقف `top_k` را دور می‌زنند (ولی همچنان ضدواش‌ترید و `is_pure_crypto_spot_asset` رعایت می‌شود؛ کف حجم ۲۴س `$50K` و ۲س `$15K`).
  - در کارت با **`⭐ WATCHLIST · واچ‌لیست اختصاصی شما`** برچسب می‌خورند و در مرتب‌سازی اولویت اول دارند (`WATCHLIST > CORE > HIGH_GROWTH > score`).
  - **نحوه ویرایش زنده در Supabase (بدون دیپلوی — نکته: ستون `value` از نوع `text` است و فقط نقش مالک `viva_app` دسترسی `INSERT`/`UPDATE` دارد؛ کاربر `postgres` کانکتور خطای `42501` می‌دهد):**
    ```sql
    INSERT INTO bot_kv(key, value, updated_at)
    VALUES ('sm_spot_hunter:watchlist_v1', '{"symbols": ["O","JCT","BTW","AT","EVAA","ICNT","SAPIEN","FIGHT","INIT","EDEN","AKE","ZAMA","IRYS"]}', to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'))
    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at;
    ```
- **Stage A (بایننس — `binance_top_k=60`):**
  - حجم ۲۴س `$500K–$400M`، تعداد معامله `>= 2,000`، بازدهی ۲۴س `-14%..+300%` (لاین انفجاری)، تازگی `closeTime <= 6h`.
  - کندل ۲ ساعته زنده (`>= 45m`) در برابر میانه ۴۸س (`base >= $40K`, `taker_buy >= $120K`, `ret +0.5%..+24%`, `wick <= 0.45`, `dist_low <= 36%`).
  - حالت `SURGE` (`vol >= 2.1x, tb >= 2.3x, buy >= 54%, lift >= +3pp`) یا `PERSISTENT` (`>= 2` کندل سبز پیوسته، `wick <= 0.38, vol >= 1.65x, tb >= 1.8x, buy >= 52%, lift >= +2pp`).
  - **`EXPLOSIVE` (لاین شکار حرکت انفجاری — قانون کاربر ۲۰۲۶-۱۹-۱۲):** بازدهی ۲۴س `> +35%` (تا `+300%`) یا کندل ۲س `> +24%` دیگر حذف نمی‌شود؛ اگر `vol >= 3.0x` و `buy >= 52%` باشد، سیگنال `EXPLOSIVE` با سقف قیمتی بالاتر (`$60` به‌جای `$15`) و بدون سقف `dist_low` شکار می‌شود.
  - **`BOTTOM_ACCUM` (لاین انباشت واقعی در کف — قانون کاربر ۲۰۲۶-۱۹-۱۲):** کندل آرام سبز در محدوده کف (`dist_low <= 20%`، `ret ۲س +0.3%..+6%`، `vol >= 2.0x`، `buy >= 55%`، `lift >= +3pp`، بازدهی ۲۴س `<= +12%`) وقتی الگوی SURGE/PERSISTENT برقرار نیست.
- **Stage B (غیربایننس — `ourbit_top_k=24` — یک صرافی برتر به ازای هر ارز!):**
  - برای **حداقل مصرف Railway**، بین سه صرافی `Gate.io`، `Bitget` و `Ourbit` برای هر ارز غیربایننس **فقط صرافیِ با بیشترین حجم ۲۴س** انتخاب می‌شود و کندل `1h` (تجمیع به `2h`) **فقط یک بار** از همان صرافی خوانده می‌شود! (`deals` و `depth` نیز فقط برای فینالیست‌ها خوانده می‌شوند.)
  - کف حجم ۲۴س: `$150K` (Gate/Bitget) و `$250K` (Ourbit؛ سن `>= 168h`). کف حجم ۲س: `$45K` (Gate/Bitget) و `$60K` (Ourbit).
  - فیلتر ضدواش‌ترید (`evaluate_ourbit_wash_trade`): `buy >= 56%`, `spread <= 1.8%`, `bid_2pct >= $1.5K`, تشخیص حجم‌های تکراری ربات (`repetitive_bot_size`).

### ۵.۲. Ourbit Innovation Zone (`smart_money/ourbit_innovation.py` → `VIVA-MON-Pinval`)
- **دامنه قطعی (دستور کاربر):** **فقط توکن‌های انحصاری اوربیت** (`only here` / در Binance، MEXC و سایر صرافی‌های ListedOn لیست نباشند). اگر بعداً در صرافی دیگری لیست شوند یا اطلاعیه `DELIST/ST` بیاید، فوراً هشدار ابطال ارسال و از پایش حذف می‌شوند.
- **دوره اجرا:** هر **`120s`** (۲ دقیقه — کاهش از `300s` طبق دستور کاربر ۲۰۲۶-۱۹-۱۲؛ بدون manifest جدید، فقط default کد در `smart_money/config.py`) | تاخیر اولیه `180s` | حداکثر `25` توکن | حداکثر سن `45` روز (اگر حجم ۲۴س `>= $100K` حفظ می‌شود) | بررسی مجدد انحصار هر `60m` | `catalog_probe_per_step=3` | کول‌داون اسپایک `3h` | KV: `sm_ourbit_innovation:state_v1`.
- **اصلاح تله کندل اول (`_filter_launch_candle0` & `compute_real_launch_vwap`):**
  - کندل ۰ (`Min15` اول از `open_time_ms` تا `+15m` که اغلب تیک مصنوعی مثل `$0.50 → $50` در `UBO` دارد) از محاسبه کف/سقف/بازدهی حذف می‌شود.
  - در **۲۵ ساعت اول** پس از لیست شدن، `low_24h` و `high_24h` صرافی نادیده گرفته می‌شوند.
  - `real_launch_vwap` (میانگین وزنی حجمی دقایق `15..120`) یک‌بار محاسبه و در `sm_ourbit_innovation:state_v1` ذخیره می‌شود و در کارت هشدار نمایش داده می‌شود.
- **دیتکتورهای فعال — منبع کندل (`PR #23` / T29):** به‌جای `Min15 limit=48`، هر توکن در هر چرخه فقط **یک ریکوئست** `Min5 limit=144` (۱۲ ساعت) می‌گیرد و به ۱۵م (`aggregate_bars_to_15m`) و ۲س و میانه‌های دیتکتورها تبدیل می‌شود.
  0. `EARLY_IGNITION` *(جدید — `detect_5m_base_ignition`)*: جهش زودهنگام روی کندل ۵ دقیقه: دو کندل بسته `>= 4.0x` میانه ۲س، یا کندل در حال شکل‌گیری با `age >= 60s` و `>= 5.0x` | کف حجم مطلق `$150` | گارد توکن مرده (`median2h <= $2` یا حجم ۲۴س `<= $2K` → کل دیتکتور خاموش) | `extreme_base_ratio=8.0`.
  1. `BOTTOM_ACCUM`: جهش حجم ۱۵م در محدوده کف (`buy_share >= 56%`).
  2. `VOLUME_IGNITION`: جهش انفجاری ۱۵م (`>= $25K & >= 10x` یا `>= $100K & >= 6x`, `buy_share >= 50%`).
  3. `STEALTH_ACCUM`: ورود تدریجی ۱ ساعته (`4` کندل ۱۵م، `>= $25K`, `>= 4.5x`) یا ۲ ساعته (`8` کندل ۱۵م، `>= $40K`, `>= 4.0x`) با حداقل نصف کندل‌ها سبز و بازدهی `+2%..+65%` (`buy_share >= 55%`).
  4. `DORMANCY_WAKEUP`: بیدار شدن مجدد پس از روز خواب (`prev_day_vol_usd < $50K` محاسبه‌شده از همان `Min60` ساعتی) و حجم ۲س `>= $80K` یا ۲۴س `>= $150K & >= 5x` یا جهش عمق `bid` ۵٪ بوک (`>= 3.5x` و `>= $25K`)؛ `depth` فقط تنبل (روی اسپایک یا ساعتی برای توکن‌های فعال `>= $10K` — کاهش از `$25K` در T29) خوانده می‌شود (باندهای ۵٪/۲۰٪ بوک در همان ریکوئست).
  5. `TOP_DUMP`: هشدار تخلیه/ریجکشن در سقف.
- **قالب کارت `PRE_LIST` و `REMINDER_30M`:** شامل سلام و متن صمیمی «ویوا عزیز، ...» با ذکر تایمر باقی‌مانده (روز و ساعت) و تاکید بر انحصاری بودن در اوربیت، در کنار حفظ ساختار قبلی کارت (زمان تهران/UTC، قرارداد، لینک).

### ۵.۳. رادار فیوچرز Smart Money (`smart_money/`)
- تایرها: Diamond / Gold / Silver؛ گزارش ۲ ساعته `ACTIVITY`/`GOLD` به `VIVA-MON-AlboroxAndTLB`؛ چارت و جزئیات به `VIVASMC-Chanel`؛ هشدارهای اولیه و تاییدیه به `VIVA-MON-SIGNALS`.

---

## ۶. قوانین طلایی، قراردادهای ممنوعه و تله‌ها (Gotchas)

1. **تست قرارداد Railway (`tests/test_railway_deployment_contract.py`):**
   - تعداد کلیدهای `ops/railway/env_mon_setup.manifest.json` باید **دقیقاً `95`** بماند و هیچ کلیدی با `code_default_controls_not_uploaded` همپوشانی نداشته باشد.
   - این لیترال‌ها نباید از کد حذف یا تغییر شکل یابند: `os.getenv("CHAT_ID_TF_15M_1H",`, `os.getenv("CHAT_ID_TF_2H_4H"`, `"CHAT_ID_TF_15M_1H / CHAT_ID_TF_2H_4H / CHAT_ID_TF_1D"`, `chat_override=CHAT_ID_SPOT`, `'"PINVAL", "PINWALLQ", "PINWALL"'` + `"CHAT_ID_SWING_SHORT"`, `'"ALBROX", "TLBREAK"'` + `"CHAT_ID_SWING_MID"`, `\ndef _viva_points_xs`, `rest_registry_poll_seconds == 120`, `"لانگ 1 از 3"`, `'_select_render_zones(_rz_list, _live8z, per_side=2)'`, `validate exact disconnected Setup 4 destination`, `preflight < apply < upload`.
   - امضاهای `_wallet_exit_event` / `_wallet_exit_from_positions`، `separator=None` و `gc.collect()` را حفظ کن.
2. **سازگاری پایتون ۳.۱۱ (`tests/test_py_compat_lint.py`):**
   - استفاده از `format(..., "f")` ممنوع است؛ داخل f-string از `\` استفاده نکن.
3. **تله‌های APIهای صرافی‌ها:**
   - **Ourbit Spot:** `kline` پارامترهای `start`/`end` را به **میلی‌ثانیه** می‌گیرد ولی `t` در پاسخ **ثانیه** است و `limit=` تنها **خطا می‌دهد**! اینتروال‌های معتبر: `Min15`, `Min60`, `Hour4`, `Day1` (`Hour1` و `60m` مرده‌اند). `deals` فقط ۵۰ معامله می‌دهد. `openTime`/`firstOpenTime` فرمت ISO-8601 دارند. `percentChangeVolume24h` نسبت اعشاری است (نه درصد).
   - **Binance:** `data-api.binance.vision/bapi/...` کار نمی‌کند — حتماً از `www.binance.com/bapi/...` استفاده شود.
   - **Gate.io / Bitget:** `Gate` فرمت کندل `[t_sec, quote_vol, close, high, low, open, base_vol, is_closed]` و `Bitget` فرمت `[t_ms, open, high, low, close, base_vol, usdt_vol, quote_vol]` دارد (هر دو بدون نیاز به API key).
   - **تست‌های آفلاین:** `tests/test_r99q33_axis_tags.py` آفلاین خطا می‌دهد. در `SpotHunterWorker` و `OurbitInnovationWorker` توابع `gate_*`, `bitget_*` و `depth_fn` به‌عمد پیش‌فرض `None` دارند و در `runtime.py` وصل می‌شوند تا تست‌های قدیمی به شبکه واقعی نزنند.
   - **عدم ریجکت `PENDING_VERIFY`:** خطاهای موقت `listedon.org` هرگز نباید وارد کش ۱۴ روزه `rejected` شوند (فقط `MULTI_EXCHANGE` ریجکت می‌شود).
   - **کلمات گول‌زننده نمادها:** `UP$` قبلاً `SYRUP` را خراب کرد؛ `\bondo\b` + `"rwa"` قبلاً `ONDO` را خراب کرد؛ `seed` را برای پروژه‌های معتبر به‌صورت کورکورانه نبند.
4. **تله‌های Supabase و SQL:**
   - `smart_money_aggregate_outbox` ستون `last_error` ندارد (`delivery_status` دارد).
   - `postgres` (`rolsuper=false`) نمی‌تواند روی `viva_app` دستور `DELETE` بزند (`42501`).
   - Arena در هر turn کوئری‌های SQL کاملاً تکراری را dedup می‌کند (اگر دوباره چک کردی یک کامنت کوتاه مثل `/* check 2 */` اضافه کن).
5. **تله‌های سندباکس و GitHub Actions:**
   - `/tmp/sm-venv` بین سشن‌ها پایدار نیست (`pytest` و `requests` را سریع نصب کن؛ `matplotlib`/`pandas` روی CI کامل نصب هستند).
   - دستور `gh run view <id> --log-failed` معمولاً با `EOF` شکست می‌خورد؛ برای دیدن دلیل خطا از این استفاده کن:
     ```bash
     gh api /repos/lesanifarzane-cmyk/Hypermany/actions/jobs/<job_id>
     gh api /repos/lesanifarzane-cmyk/Hypermany/actions/jobs/<job_id>/annotations
     ```
   - اینترنت مستقیم `bash` فقط به GitHub/npm/PyPI باز است؛ برای خواندن `/health` یا APIهای عمومی (در صورت نیاز) از `fetch_page` استفاده کن.

---

## ۷. چک‌لیست استاندارد تغییر، تست و دیپلوی

1. سینک برنچ فعلی Arena با `origin/release`.
2. اعمال تغییرات حداقلی (بدون تغییر در ۹۵ کلید Railway مگر با هماهنگی صریح).
3. اجرای `py_compile` و `pytest` (شامل `test_phase2_spot_hunter.py`, `test_phase3_ourbit_innovation.py`, `test_railway_deployment_contract.py`, `test_py_compat_lint.py`).
4. `git add <files>` (نه `-A`) → `git commit` (برای علامت `$` در پیام از تک‌کوتیشن استفاده کن) → `git push -u origin <current-branch>` (اگر نیاز به آپدیت ریموت بود ابتدا fetch کن).
5. باز کردن PR با مقصد **`--base release`** و صبر برای سبز شدن CI (`tests.yml`).
6. مرج با دستور صریح بدون پایپ/ریدایرکت: `gh pr merge <number> --merge`.
7. صبر برای پاس شدن `tests.yml` روی `release` (تا تگ `ci/release-<sha>` ساخته شود).
8. اجرای دیپلوی:
   ```bash
   gh workflow run railway-deploy.yml --ref release -f confirm=DEPLOY
   ```
9. صبر حدود ۳–۴ دقیقه و بررسی `/health` (مطمئن شو `boot_sha` جدید است، `phase=RUNNING`, `lease_owner=true`, `telegram_publication_ready=true` و `errors=0`) و در صورت نیاز چک `bot_kv` در Supabase.

---

## ۸. گزینه‌ها و کارهای بالقوه برای آینده (در صورت درخواست کاربر)

- کاهش سقف `max_price_usd` در Spot Hunter از `$15` به `$5` یا `$6` (فعلاً روی `$15` مانده است چون کاربر درخواست کاهش نداد).
- افزودن/حذف نماد در واچ‌لیست دستی `sm_spot_hunter:watchlist_v1` (بدون دیپلوی).
- در صورت نیاز به اسکن توکن‌های لیستینگ غیرانحصاری اوربیت (در یک کانال یا حالت جداگانه)، فعلاً طبق دستور صریح کاربر **غیرفعال** است.

---

## ۹. جلسه ۲۰۲۶-۱۲-۱۹ — پیاده‌سازی کامل مجوز «شروع کن تا انتها» (برنچ arena/df2a4562-hypermany)

**همه موارد مجوز پیاده‌سازی شد؛ سوئیت کامل: ۲۵۵۴ پاس / ۶ اسکیپ / ۰ شکست.**

1. **موتور جریان اجرایی آتی (فیوچرز)** — `smart_money/flow_engine.py` (جدید):
   - جهان: ۵۰۰ رتبه برتر CG (فقط کریپتوی خالص؛ بدون استیبل/فن‌توکن/دارایی توکنایز؛ بدون BTC/ETH و بدون دارایی‌های داخل کیف‌پول‌ها — عدم تداخل با پایپ‌لین کیف‌پول‌ها)؛ نقدشوندگی ≥$30M/24h، قیمت ≤$5K.
   - داده‌ها (بودجه‌بندی‌شده): تیکر ۲۴س فیوچرز (۱ درخواست/سیکل) + kline پنج‌دقیقه‌ای (سهم خریداران اجرایی/فروشندگان + CVD) + عمق دفتر سفارش ۱۰۰ سطحی (باندهای ۵/۱۰/۲۰٪). ≤۱۲ درخواست عمیق در هر سیکل ۳۰۰ثانیه‌ای.
   - لین‌ها: `ACCUM_FLOW` / `DISTRIB_FLOW` (جریان انباشت/توزیع) + `BREAKOUT_FLOW` (شکست با جریان)؛ امتیاز ≥۶۵ با گیت‌های متوازن «نه سفت نه شل».
   - خروجی: کارت فارسی + چارت البروکس (ناحیه/الگو/یک خط روند + ابزار MM با ورود/حدضرر/TP1-3/تریلینگ) **با کندل لایو**؛ `PERP-code`؛ کانال `CHAT_ID_TF_1D` (ستاپ‌های کلاسیک-تکنیکال). کول‌داون ۶س/نماد + سقف ۳ کارت/ساعت + عمق ≤۶/سیکل.
   - تست: `tests/test_futures_flow_engine.py` (۵ تست).
2. **اسپات v2** — `smart_money/spot_hunter.py`: لین‌های دومرحله‌ای (۱–۳۰۰ / ۳۰۱–۱۲۰۰)، «انباشت واقعی» (تک‌جهش یا پیش‌رونده + تراکم فشار/سقف‌های نزولی) قبل از حرکت انفجاری، fast-path لحظه‌ای (کندل در حال شکل‌گیری ≥۴۵دقیقه + بازگشت ≥۸٪ ≤۷۰٪) با برچسب «در حال شکل‌گیری»، گیت تی‌بندی‌شده رتبه/حجم، **بودجه ۴ هشدار هر جفت در پنجره ۸س** (مهار escape ارتقا امتیاز). تست: ۴۵.
3. **ضد نوسان (whipsaw)** — `smart_money/aggregate_runtime.py`: گیت ±۱۵٪ شکاف وزنی + کول‌داون ۴س بین تغییر جهت‌ها + استثنای ارتقا ≥۲×؛ **بازچینش کنترل‌شده ورود** (دلار ضربدر ۱/۲/۳ فقط در بازچینش؛ کریدور ±۳٪ و فقط با شمع بسته‌شده).
4. **دکمه «🔄 تغییر جهت»** روی کارت ورود (فقط ادمین، `bot/commands.py` → `sm_flip:`): درخواست در `ladder` ثبت و در سیکل بعد **در جا و بی‌صدا** اعمال می‌شود (آینه‌سازی SL/TP حول ورود وزنی + `direction` در `update_aggregate_trade` که allowlist آن با `direction` تمدید شد)؛ سرکوب کامل فلیپ خودکار تا ۸س پس از تغییر جهت کاربر (`USER_FLIP_OVERRIDE`). پنجره بی‌صدای ورود ۱ از ۳: تا خروج قیمت از محدوده ورود وزنی، به‌روزرسانی‌ها فقط persist/edit هستند (`_entry_zone_quiet`).
5. **لنگر کندل لایو در چارت‌ها** (`smart_money/albrox.py::_append_live_candle`): کندل در حال شکل‌گیری (O=آخرین بسته، H/L حول قیمت لایو، حجم صفر) بعد از هندسه/الگو به فریم رندر تزریق می‌شود تا ابزارها به کندل لحظه ارسال لنگر بخورند؛ جهش‌های غیرمحتمل (>۳۵٪) نادیده گرفته می‌شوند. تست: `tests/test_live_candle_anchor.py`. چارت موتور فیوچرز ذاتاً کندل لایو دارد؛ چارت جزئیات (Ourbit Min60) نیز کندل آخرش زنده است.
6. **بقیه طراحی‌های گزارش**: شمع‌های بیداری حجمی/خریدار BOTTOM_ACCUM در تست‌های v2؛ کول‌داون ۸س/۴ هشدار هر جفت (لین انفجاری)؛ «نه سفت نه شل» + کیفیت > کمیت در گیت‌های موتور فیوچرز. بودجه رله بهینه؛ بدون همپوشانی اسکن (فیوچرز/اسپات/اوربیت مجزا)؛ **بدون هیچ افزودنی به Supabase** (فقط bot_kv موجود).
7. رفع pandas-3 (`data/fetcher.py:98`) + اصلاح تست v2 (گیت taker-buy $120K).

**دیپلوی**: PR از `arena/df2a4562-hypermany` به `release` → CI → merge → `gh workflow run railway-deploy.yml --ref release -f confirm=DEPLOY` → بررسی `/health` (`boot_sha` جدید). ۹۵ کلید Railway دست‌نخورده (کانال فیوچرز = کلید موجود `CHAT_ID_TF_1D`).

**نکته‌های اجرایی**: `FUTURES_FLOW_*`/`SPOT_HUNTER_*` فقط env اختیاری کدی (نه کلید manifest). کیف‌پول‌ها = `next_public_code("AGG")`، فیوچرز = `next_public_code("PERP")` (هیچ کانتر سفارشی). تست‌های زنده HTTP مثل `test_r99q33_axis_tags.py` جدا نگه داشته می‌شوند. تگ‌های `ci/release-*`/`deploy/production-*` بعد از fetch عمیق باید با `git fetch origin --tags` بازیابی شوند.
