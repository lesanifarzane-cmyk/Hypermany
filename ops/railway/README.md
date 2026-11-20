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

- `RAILWAY_API_TOKEN`: account token حساب جدید؛ فقط برای resolver/deploy صریح.
- `RAILWAY_TOKEN`: project token محدود production؛ برای access/backup.
- `BACKUP_PASSPHRASE`: کلید مستقل archiveهای backup.

## قانون deploy

- push معمولی deployment ایجاد نمی‌کند.
- `.github/workflows/railway-deploy.yml` فقط روی ref `release` و با تأیید دقیق
  `DEPLOY` یک `serviceInstanceDeployV2` برای همان SHA اجرا می‌کند.
- `.github/workflows/railway-ops.yml` deploy ندارد و فقط access/usage/backup است.
- اتصال اولیهٔ source فقط پس از تأیید GitHub OAuth حساب جدید انجام می‌شود.

## تنظیمات runtime

`railway.json` منبع تنظیمات build/start/health است. lifecycle production و
sandbox پیش از اتصال source با یک replica، `/health`، timeout 120 و policy
`ON_FAILURE` با 10 retry بازیابی شده است.
