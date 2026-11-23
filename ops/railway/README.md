# عملیات امن Railway — mon.setup

وضعیت فعال این repository:

- GitHub: `lesanifarzane-cmyk/mon.setup`
- Railway project/service: `mon.setup`
- production branch: `release`
- sandbox service: `mon.setup-sandbox`

حساب و project قدیمی Railway حذف شده‌اند. workflowها و helperهای دارای ID یا نام
حساب قدیمی از شاخهٔ فعال حذف شده‌اند و فقط در تاریخچهٔ Git باقی می‌مانند.

## متغیرها

production دقیقاً ۸۴ variable کاربر دارد. نام کلیدها در
`env_mon_setup.manifest.json` ثبت شده، اما هیچ مقدار محرمانه‌ای در repository
وجود ندارد. مقادیر از recovery archive تأییدشده مستقیماً با
`variableCollectionUpsert(..., skipDeploys=true)` بازیابی شدند.

GitHub Actions secrets فعال:

- `RAILWAY_API_TOKEN`: account token حساب جدید؛ برای resolver، deploy صریح و mutation ثابت cadence.
- `RAILWAY_TOKEN`: project token محدود production؛ برای access/backup.
- `BACKUP_PASSPHRASE`: کلید مستقل archiveهای backup.

## تغییر محافظت‌شدهٔ cadence عمیق

تنها mutation فعالِ متغیرها یک عملیات ثابت و غیرعمومی است:
`set-deep-cadence-15`. این مسیر فقط روی شاخهٔ `release` و با تأیید دقیق
`SET-DEEP-CADENCE-15` اجرا می‌شود، هویت `mon.setup/production` و مجموعهٔ کامل
۸۴ کلید کاربر را پیش از نوشتن بررسی می‌کند (و ۱۱ کلید runtime تزریق‌شدهٔ Railway
را با allowlist دقیق، نه wildcard، جداگانه می‌شناسد)، فقط `TIER_DEEP_MINUTES` و
`TIER_SPOT_DEEP_MINUTES` را با `skipDeploys=true` روی ۱۵ می‌گذارد، و سپس ثابت
می‌کند مقدارهای نامرتبط و شناسهٔ deployment فعال تغییر نکرده‌اند.

## قانون deploy

- push معمولی deployment ایجاد نمی‌کند؛ فقط تغییر صریح فایل
  `ops/railway/deploy-request.json` می‌تواند مسیر درخواست production را فعال کند
  و `base_sha` آن باید دقیقاً parent همان commit درخواست باشد تا درخواست یک‌بارمصرف بماند.
- `.github/workflows/railway-deploy.yml` فقط روی ref `release` و با تأیید دقیق
  `DEPLOY` کار می‌کند، تا ایجاد tag موفق CI برای **همان SHA** منتظر می‌ماند، سپس
  یک `serviceInstanceDeployV2` اجرا می‌کند و موفقیت Railway، commit hash،
  `/healthz` و cadence مؤثر ۱۵/۱۵ را پیش از ثبت proof tag بررسی می‌کند.
- `.github/workflows/railway-ops.yml` deploy ندارد؛ access/usage/backup/runtime-audit و توقفِ محافظت‌شدهٔ sandbox را دارد.
- `stop-sandbox` فقط با تأیید دقیق `STOP-MON-SETUP-SANDBOX` اجرا می‌شود، شناسهٔ سرویس را از inventory احرازشده resolve می‌کند، تفاوت آن را با ID تولید چک می‌کند و فقط deployment سرویس `mon.setup-sandbox` را با `railway down` برمی‌دارد؛ خود سرویس/تنظیمات برای redeploy بعدی باقی می‌ماند.
- اتصال اولیهٔ source فقط پس از تأیید GitHub OAuth حساب جدید انجام می‌شود.

## تنظیمات runtime

`railway.json` منبع تنظیمات build/start/health است. lifecycle production و
sandbox با یک replica، probe سبک `/healthz`، timeout 120 و policy
`ON_FAILURE` با 10 retry تعریف شده است؛ `/health` برای diagnostics دستی باقی است.
هر دو health surface شناسهٔ boot و فقط دو کنترل غیرمحرمانهٔ cadence عمیق را برای
اثبات runtime منتشر می‌کنند.
