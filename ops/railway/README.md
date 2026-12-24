# عملیات امن Railway — Setup 4

وضعیت فعال این repository پس از مهاجرت:

- GitHub: `lesanifarzane-cmyk/Setup-4` (private)
- Railway project/service: `Setup 4`
- environment: `production`
- branch: `release`
- domain: مقدار repository variable به نام `RAILWAY_PRODUCTION_DOMAIN`
- روش deploy: source upload محلی با Railway CLI؛ بدون GitHub provider/repository source/trigger

project مبدأ فعلی حذف نشده و تا پایان دورهٔ rollback محفوظ می‌ماند. domain قدیمی
`setup-4-production.up.railway.app` دیگر endpoint فعال production نیست.
اسکریپت‌های `setup4_migration_backup.py` و `setup4_retire_source_account.py` فقط
قراردادهای هویت‌بستهٔ project تاریخی `mon.setup` هستند و هرگز نباید برای project
مبدأ فعلی یا مقصد اجرا شوند.

## متغیرها

production پس از activation رادار و افزودن سه runtime control دقیقاً ۹۳ variable
کاربر دارد. نام کلیدها و سه مقدار غیرمحرمانه در
`env_mon_setup.manifest.json` ثبت شده است (نام فایل برای سازگاری تاریخی حفظ شده)،
اما metadata همان manifest اکنون به `Setup 4` اشاره می‌کند و هیچ مقدار محرمانه‌ای
در repository وجود ندارد. متغیرهای اصلی از recovery archive تأییدشده بازیابی شدند؛
سه control با mutation محدود و `variableCollectionUpsert(..., skipDeploys=true)`
اعمال و با حفظ شناسهٔ deployment و تمام مقدارهای نامرتبط تأیید می‌شوند.

GitHub Actions secrets فعال:

- `RAILWAY_API_TOKEN`: account token حساب مقصد؛ برای resolver، identity proof و queryهای deploy.
- `RAILWAY_TOKEN`: project token محدود production؛ برای source upload و عملیات read-only.
- `BACKUP_PASSPHRASE`: کلید مستقل archiveهای backup.

GitHub Actions variables فعال:

- `RAILWAY_PROJECT_ID`
- `RAILWAY_ENVIRONMENT_ID`
- `RAILWAY_SERVICE_ID`
- `RAILWAY_PROJECT_NAME=Setup 4`
- `RAILWAY_PRODUCTION_DOMAIN`

مقدار tokenها هرگز نباید در repository، artifact بدون رمز، log یا پاسخ منتشر شود.

## تغییر محافظت‌شدهٔ cadence عمیق

mutation محافظت‌شدهٔ cadence با نام `set-deep-cadence-15` فقط
روی شاخهٔ `release` و با تأیید دقیق `SET-DEEP-CADENCE-15` اجرا می‌شود، هویت
`Setup 4/production` و مجموعهٔ کامل ۹۳ کلید کاربر را پیش از نوشتن بررسی می‌کند،
فقط `TIER_DEEP_MINUTES` و `TIER_SPOT_DEEP_MINUTES` را با `skipDeploys=true` روی
۱۵ می‌گذارد، و سپس ثابت می‌کند مقدارهای نامرتبط و شناسهٔ deployment فعال تغییر
نکرده‌اند.

## قانون deploy

- push معمولی deployment ایجاد نمی‌کند.
- `.github/workflows/railway-deploy.yml` فقط روی ref `release` و با تأیید دقیق
  `DEPLOY` کار می‌کند و تا ایجاد tag موفق CI برای همان SHA منتظر می‌ماند.
- preflight باید هویت دقیق `Setup 4/production`، دامنه، مجموعهٔ دقیق ۹۳ متغیر،
  نبود GitHub provider، نبود repository source و نبود deployment trigger را ثابت کند؛
  قبل از upload سه runtime control با مقادیر ثابت و `skipDeploys=true` اعمال و
  بدون تغییر مقدارهای نامرتبط یا deployment فعال راستی‌آزمایی می‌شوند. activation
  رادار نیز proof خواندنی کانال VIVA-MON-SIGNALS و خاموشی journal قدیمی دارد.
- deploy از checkout دقیق همان SHA با `railway up` و project token انجام می‌شود؛
  بنابراین مقصد برای build به اتصال GitHub نیاز ندارد.
- workflow تنها یک upload/deployment می‌فرستد و سپس Railway success، boot SHA،
  cadence مؤثر ۱۵/۱۵، دامنهٔ عمومی، حذف results surface و اتصال durable database
  را پیش از ثبت proof tag بررسی می‌کند.
- `.github/workflows/railway-ops.yml` deploy ندارد؛ فقط access/usage/backup،
  runtime-audit و cadence ثابت را ارائه می‌دهد. مقصد sandbox ندارد.

## تنظیمات runtime

سه کلید ثابت در manifest برای release ثبت شده‌اند:

- `SPOT_ENGINE_ENABLED=0`
- `GEMINI_ADVISOR_ENABLED=0`
- `TECHCLASSIC_PATTERN_TFS=30m,1h,2h,4h`

`set_release_runtime_controls.py` آن‌ها را فقط پس از preflight هویت دقیق، با
`replace=false` و `skipDeploys=true` اعمال می‌کند؛ سپس مجموعهٔ ۹۳ کلید، تمام
مقادیر نامرتبط و شناسهٔ deployment فعال را اثبات می‌کند. خود deploy بعد از آن
تغییرات، یک بار انجام می‌شود تا مقادیر در runtime فعال شوند.

`railway.json` منبع تنظیمات build/start/health است. production با یک replica،
probe سبک `/healthz`، timeout 120 و policy `ON_FAILURE` با 10 retry تعریف شده است.
`/health` برای diagnostics دستی باقی است و فقط verdict غیرمحرمانهٔ اتصال database
را منتشر می‌کند؛ URL، credential، host، driver error و نتیجهٔ query منتشر نمی‌شوند.
