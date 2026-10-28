# هندآف جاری پروژهٔ Zaramonad1

> مرجع فعلی برای ادامهٔ کار — به‌روزرسانی: ۲۰۲۶-۱۰-۲۸ (Asia/Tehran)
>
> این فایل جایگزین خلاصهٔ بسیار قدیمی ۲۰۲۶-۰۸-۱۳ شد. هیچ توکن، رمز یا مقدار محرمانه‌ای در آن ثبت نشده است.

## ۱) وضعیت Git و محیط تولید

- ریپوی مرجع: `/home/user/Zaramonad1-work`
- شاخهٔ کاری کد: `fix/pattern-geometry-calibration-20261028`
- پایهٔ قبل از این دور: `6055d8c24b485a1f24e1a9c0d586005d5809e309`
- commit کد بازبینی‌شده: `aad306ce139e2903dc2dd08fc634d571ab353745`
- شاخه‌های feature و `release` روی commit کد بالا push شدند.
- tag یک‌بارمصرف استقرار: `deploy-zaramonad1-20261028-pattern-geometry`
- Railway اکنون همان SHA را اجرا می‌کند؛ سه probe مستقل `/health` برابر HTTP 200، `boot_sha=aad306ce139e` و `scanner_alive=true` بودند (`boot_at=2026-10-28T03:15:13Z`).
- پروژه/سرویس Railway: فقط `Zaramonad1`؛ تنظیم یک replica و شاخهٔ انتشار `release` در این deploy دست‌نخورده ماند.
- workflow دقیقاً یک `serviceInstanceDeployV2` داشت و هیچ mutation برای variables/config/domain/replica نداشت.
- رسید محلی: `/home/user/railway-evidence-20261027/pattern-geometry-deploy-result-20261028.json`.
- هیچ دادهٔ GitHub، Supabase یا Telegram حذف/بازنشانی نشده است.

## ۲) درخواست فعال کاربر

1. رفع خطوط روند هم‌پوشان TECHCLASSIC: هر هشدار فقط یک الگوی اصلیِ انتخاب‌شده و extension همان را نشان دهد.
2. هندسهٔ هشدار اولیه تا نتیجهٔ نهایی همان شناسه منجمد بماند.
3. پیوت معتبر جدید روی همان نماد، هشدار و lineage مستقل بسازد و هندسهٔ هشدار قبلی را تغییر ندهد.
4. موتور الگو برای ۱۴ الگوی رسمی جداگانه کالیبره شود:
   - `WEDGE_FALLING`
   - `WEDGE_RISING`
   - `TRIANGLE_SYMMETRICAL`
   - `TRIANGLE_ASCENDING`
   - `TRIANGLE_DESCENDING`
   - `CHANNEL_ASCENDING`
   - `CHANNEL_DESCENDING`
   - `CHANNEL_FLAT`
   - `RECTANGLE`
   - `FLAG_BULL`
   - `FLAG_BEAR`
   - `PENNANT_BULL`
   - `PENNANT_BEAR`
   - `BROADENING`
5. شدوی استاندارد پیوت دقیقاً لنگر خط باشد؛ فقط شدوی غیرعادی و بسیار بلند به بدنه تنزل کند.
6. خطوط ALBROX کمی تیره‌تر و ضخیم‌تر شوند.
7. خط‌های PINWALL/PINWALLQ برگردند، بدون کاهش کیفیت الگو.
8. TLBREAK خط ناقص دوپیوتی را وقتی الگوی کامل و قوی‌تر موجود است روی چارت ترجیح ندهد؛ ولی طبق دستور صریح کاربر هیچ موتور fit/detect ستاپ TLBREAK تغییر نکند.
9. Spot: شکست نزولی و اولین کلوز درست، هدف/باکس قرمز زیر قیمت، زوم پایین، حذف grid، شناسهٔ پایین چپ، کیفیت رندر مناسب و چیدمان تمیز.
10. پنل اطلاعات معامله روی کندل/ابزار نیفتد، footer پایین‌تر رود و یک نمونهٔ سیاه‌وسفید از چارت ستاپ ساخته شود.
11. اعتبارسنجی نهایی باید pattern-by-pattern و با دادهٔ واقعی و شواهد تصویری باکیفیت باشد.

## ۳) تشخیص‌های اثبات‌شده

- هم‌پوشانی TECHCLASSIC از یک detector واحد نبود؛ renderer بعد از انتخاب الگوی اصلی، مسیرهای legacy زیر را نیز اضافه/جایگزین می‌کرد:
  - جایگزینی q39c؛
  - افزودن far-major؛
  - بازترسیم validated-edge؛
  - overlayهای مستقل `tl_*` و watch.
- بلاک‌های سیاه تلگرام متن literal جداکنندهٔ `⬛⬛⬛` هستند؛ فاصلهٔ اسکرین‌شات به‌تنهایی مدرک حذف پیام نیست.
- یکی‌شدن هشدارهای نزدیک قیمتی از quieting/absorption صرفاً بر اساس zone بود؛ lineage هندسی مستقل لحاظ نمی‌شد.
- PINWALLQهای بررسی‌شده عمدتاً فقط pin metadata داشتند و association پایدار به pattern همان تایم‌فریم نداشتند؛ renderer چیزی برای کشیدن پیدا نمی‌کرد.
- نمونهٔ TLBREAK ناقص، WATCH دوپیوتی بود؛ می‌توان انتخاب نمایشی را بعد از detection اصلاح کرد، بدون دست‌زدن به موتور TLBREAK.
- نقص bearish Spot عمدتاً upstream بود: direction/target صعودی باقی می‌ماند، first-close gate نداشت و y-range هدف پایین را جا نمی‌داد.

## ۴) تغییرات کالیبراسیون انجام‌شده و deployشده

### مالکیت و انجماد یک هندسه

- فایل جدید `analysis/principal_geometry.py`:
  - انتخاب deterministic قوی‌ترین هندسهٔ کامل؛
  - رتبه‌بندی canonical/complete/touches/span/score؛
  - detached deep-copy؛
  - قفل `owned_pattern` و `principal_geometry_locked`؛
  - selector نمایشی و غیرتهاجمی TLBREAK.
- `analysis/pattern_engine.py`، `analysis/prebreak_lane.py` و `analysis/pinval.py` خروجی detector/event خود را پیش از renderer به یک principal geometry قفل می‌کنند.
- `analysis/snapshot_lock.py` کلیدهای ownership/principal را همراه snapshot ذخیره و restore می‌کند؛ هندسهٔ قفل‌شده دیگر در unify به چند geometry تبدیل نمی‌شود.
- `bot/messages_v7.py` در ابتدای render از candidate و dataframe کپی عمیق می‌گیرد؛ مسیر principal فقط detached owned geometry را مصرف می‌کند و q39c، far-major، validated-edge، `tl_*` و watch تکراری را برای آن خاموش می‌کند.

### قانون دقیق ۱۴ الگو

- `analysis/pattern_law.py` registry رسمی را دقیقاً به ۱۴ مورد بالا محدود کرده است.
- `RANGE` فقط alias نمایشی `RECTANGLE` است؛ `TRIANGLE` generic fallback و خارج از ۱۴ رسمی است.
- هویت `WEDGE_RISING` فقط از هندسه می‌آید و entry side نام الگو را عوض نمی‌کند.
- منطق rail برای pennant اصلاح شده است.

### lineage مستقل

- `database/candidate_store.py` تابع عمومی `same_alert_lineage()` دارد.
- `main.py` absorption و quieting را فقط برای lineage یکسان مجاز می‌کند؛ دو ساختار جدیدِ نزدیک قیمتی دیگر صرفاً به علت zone نزدیک با هم ادغام نمی‌شوند.
- رفتار legacy برای فراخوانی‌هایی که candidate ندارند حفظ شده است.

### PINVAL / PINWALL

- association بومی same-timeframe افزوده شده است:
  - الگوی canonical، زنده، دو لبه و کامل؛
  - wick پین باید واقعاً یکی از railها را لمس کند؛
  - قوی‌ترین گزینه انتخاب و به همان هشدار قفل می‌شود؛
  - confirmation edge پین تغییر نمی‌کند.

### TLBREAK بدون تغییر موتور

- هیچ fitter، breakout decision، trade plan یا detector داخلی TLBREAK تغییر نکرده است.
- در `analysis/tlbreak.py` و فقط پس از خروج detector، adapter نمایشی اضافه شده است:
  - هندسهٔ کامل validated detector اولویت قطعی دارد؛
  - WATCH دوپیوتی فقط وقتی در render کنار می‌رود که evidence موجود یک الگوی canonical کامل و قوی‌تر داشته باشد؛
  - metadata تشخیص و معامله دست‌نخورده می‌ماند.

### قانون مشترک شدو

- فایل جدید `analysis/wick_doctrine.py` مرجع واحد است.
- شدو فقط وقتی غیرعادی است که هم‌زمان حداقل `3× median wick` و `1.5× ATR` باشد.
- `analysis/indicators.py` و `analysis/viva_geometry.py` اکنون همین قانون را استفاده می‌کنند؛ شدوی عادی دقیقاً از نوک wick لنگر می‌شود.

### ALBROX

- principal pattern برای ALBROX قفل می‌شود.
- style فقط در renderer و setup-scoped است: رنگ حدود ۱۶٪ تیره‌تر و ضخامت حداقل `2.25`؛ detection/geometry تغییر نمی‌کند.

### Spot

- `analysis/spot_engine.py`:
  - break فقط اولین close بسته‌شده پشت rail را قبول می‌کند؛
  - previous edge برای جهت SHORT از rail پایین محاسبه می‌شود؛
  - `_structural_low_below()` برای هدف نزولی اضافه شده است؛
  - `box_target` جهت‌دار، `SHORT/BEAR` نمایشی و stop بالای قیمت برای هشدار نزولی ثبت می‌شود.
- `bot/messages_v7.py` target بالا یا پایین را بر اساس جهت به renderer می‌دهد.
- `tools/render_spot_cryptocove.py`:
  - ورودی‌ها را clone می‌کند؛
  - grid کامل خاموش شده؛
  - y-range برای هدف پایین باز می‌شود؛
  - clamp سهم کندل برای جهت نزولی mirror شده؛
  - footer و UID کمی پایین‌تر رفته‌اند.

## ۵) تست و صحت فعلی

- baseline تست failing-first: **۲۸ failed / ۱۱ passed**.
- فایل تست: `tests/test_pattern_geometry_calibration_20261028.py`.
- آخرین اجرای focused پس از تغییرات بالا: **۴۲ passed در ۲٫۱۵ ثانیه** (سه regression رفع‌شده + کل suite کالیبراسیون).
- ماتریس synthetic صریح، classifier هر ۱۴ هندسهٔ canonical را جداگانه اثبات می‌کند.
- full regression نسخهٔ فعلی با تمام dependencyهای production: **۱۶۱۸ passed، ۱ skipped، ۵۶۶۸ warnings در ۱۲۳٫۵۲ ثانیه**؛ warningها عمدتاً deprecationهای pandas/NumPy در fixtureهای قدیمی‌اند و exit code صفر بود.
- تست‌های متمرکز Railway/هندسه/TECHCLASSIC/Spot پس از افزودن workflow استقرار: **۸۶ passed**.
- `compileall`، parse فایل YAML استقرار، `git diff --check` و قرارداد static «یک deployment mutation و صفر config/variable mutation» موفق بوده‌اند.
- برای import سبک در محیط ممیزی فاقد dependency، import `mplfinance` در `messages_v7.py` fail-soft شده؛ production همچنان آن را از `requirements.txt` نصب می‌کند.

## ۶) موارد ممیزی و بررسی فردا

کاربر در ۲۰۲۶-۱۰-۲۸ پس از مشاهدهٔ گزارش، صریحاً push و deploy را برای ممیزی فردا تأیید کرد؛ commit/push/deploy و probe نهایی کامل شده‌اند. موارد زیر برای بررسی بصری فردا ثبت‌اند و وضعیت موفق استقرار را نقض نمی‌کنند:

1. کنترل چشمی ledger اطلاعات معامله روی نمونه‌های شلوغ تا روی کندل/ابزار قرار نگیرد.
2. بازبینی کیفیت watermark/brand و footer ستاپ‌ها و Spot با خروجی واقعی.
3. ساخت و ارائهٔ نمونهٔ سیاه‌وسفید ستاپ برای تصمیم طراحی.
4. رندر واقعی pattern-by-pattern در timeframeهای لازم؛ بررسی anchor، extension، تعداد خطوط و bearish box.
5. تهیهٔ گالری before/after و گزارش فارسی ممیزی.

## ۷) پاک‌سازی workspace در ۲۰۲۶-۱۰-۲۸

- کپی قدیمی و مستقل `/home/user/smc-scanner2` (حدود ۱۰۹MB) حذف شد؛ ریپوی فعال `Zaramonad1-work` مستقل و سالم است.
- `backup_build` موقت که شامل نسخه‌های قدیمی فایل‌های حساس بود حذف شد؛ secrets فعال دست‌نخورده‌اند.
- cacheهای Python/pytest و artifact قابل‌بازسازی `visual_scan.pkl` حذف شدند.
- payload تشخیصی loose و گزارش انگلیسی تکراری حذف شدند.
- mode اجرایی دو script ریلی به حالت Git بازگردانده شد تا diff کاذب پاک شود.
- رسیدها و گزارش‌های معتبر حذف نشدند؛ در پوشه‌های evidence مربوط مرتب شدند.
- `/home/user/uploads`، سه پوشهٔ شواهد تصویری، `railway-evidence-20261027`، بستهٔ تحویلی `zhiva` و `.viva_secrets` حفظ شدند.
- حجم قابل‌مشاهدهٔ workspace حداقل حدود ۱۱۰MB سبک‌تر شد.

## ۸) فایل‌های اصلی تغییرکرده

- جدید: `analysis/principal_geometry.py`
- جدید: `analysis/wick_doctrine.py`
- جدید: `tests/test_pattern_geometry_calibration_20261028.py`
- جدید: `.github/workflows/railway-approved-deploy-20261028-pattern-geometry.yml` (exact-tag، یک mutation، بدون تغییر config/variables)
- تغییرکرده: `analysis/indicators.py`
- تغییرکرده: `analysis/pattern_engine.py`
- تغییرکرده: `analysis/pattern_law.py`
- تغییرکرده: `analysis/pinval.py`
- تغییرکرده: `analysis/prebreak_lane.py`
- تغییرکرده: `analysis/setups_experimental.py`
- تغییرکرده: `analysis/snapshot_lock.py`
- تغییرکرده: `analysis/spot_engine.py`
- تغییرکرده: `analysis/tlbreak.py`
- تغییرکرده: `analysis/viva_geometry.py`
- تغییرکرده: `bot/messages_v7.py`
- تغییرکرده: `database/candidate_store.py`
- تغییرکرده: `main.py`
- تغییرکرده: `tools/render_spot_cryptocove.py`

## ۹) خط قرمزهای ادامهٔ کار

- حدس جای evidence را نمی‌گیرد؛ گزارش و ارتباط با کاربر فارسی باشد.
- TLBREAK engine دست نخورد؛ فقط downstream presentation adapter مجاز است.
- هر timeframe فقط pattern/pivot متعلق به خودش را می‌کشد؛ MTF صرفاً متن context است.
- یک شناسه/مرحله فقط یک artifact immutable دارد و در retry/destination همان artifact reuse می‌شود.
- TECHCLASSIC فقط به کانال‌های intended خودش برود؛ ترافیک ALBROX/TLBREAK/mid-term نشت نکند.
- هیچ secret یا token نمایش داده نشود.
- Railway روی 1GB پایدار و 2GB بیش از کافی است؛ 4GB پیشنهاد نشود.
- production variables، Supabase، Telegram، replica، limit، serverless و cadence بدون تأیید کاربر تغییر نکنند.
