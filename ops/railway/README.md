# استقرار امن Railway — Zaramonad1

این پوشه مسیر عملیاتی مخزن قانونی همسر کاربر را نگه می‌دارد:

- GitHub: `lesanifarzane-cmyk/Zaramonad1`
- Railway project/service: `Zaramonad1`
- Environment: `production`
- تنها شاخهٔ قابل استقرار: `release`

مخزن اصلی `vahidlesani/vivasignals-pro` صرفاً منبع تاریخی است و این فرایند هیچ تغییری در آن نمی‌دهد.

## شمارش و منبع متغیرها

فایل مرجع کاربر ۸۰ مقدار غیرمحرمانه دارد. چهار مقدار محافظت‌شدهٔ
`TELEGRAM_TOKEN`، `DATABASE_URL`، `GEMINI_API_KEY` و `VIVA_APP_PASSWORD` مجموعه را
به **۸۴ متغیر user-managed** می‌رسانند. Railway متغیرهای سیستمی خودش را جداگانه
تزریق می‌کند.

پنج کنترل cache دقیقاً با default کد اجرا می‌شوند و Variable جدا نمی‌گیرند:

- `BOT_KV_CACHE_MAX_ENTRIES=4096`
- `BOT_KV_CACHE_SECONDS=900`
- `CANDIDATE_ACTIVE_CACHE_SECONDS=900`
- `PHANTOM_SWEEP_SECONDS=900`
- `REALTIME_DB_CACHE_SECONDS=60`

دو کنترل lifecycle نیز به‌جای مصرف slot متغیر، در `railway.json` ثبت شده‌اند:
`overlapSeconds=0` و `drainingSeconds=10`.

فهرست کلیدها و تصمیم‌ها در `env_zaramonad1.manifest.json` است. مقدارها هرگز در
Git نیستند؛ `env_zaramonad1.json.enc` فقط ciphertext با AES-256-CBC + PBKDF2 است.
توکن تلگرام داخل ciphertext هم تکرار نشده و هنگام اجرا از GitHub Actions Secret
تزریق می‌شود.

## وضعیت واچر پس از اتصال دستی

`watch_status.py` همچنان هر دو منبع مستقل را درست بررسی می‌کند:

1. `platformStatus.isStable` و نبود maintenance؛
2. نبود اعلان فعالِ توقف signup / registration / project provisioning در
   `status.railway.com`.

در ۲۶ اکتبر ۲۰۲۶ مخزن به‌صورت دستی به سرویس موجود Railway متصل شد. از آن لحظه
واچر ده‌دقیقه‌ای و dispatch خودکار bootstrap بازنشسته شدند تا هیچ build یا
runtime تکراری ساخته نشود. workflow `railway-readiness-watch.yml` اکنون فقط با
`workflow_dispatch` یک گزارش read-only می‌گیرد و هیچ mutation، پیام یا deploy
انجام نمی‌دهد.

## قانون یک Upsert / یک Deploy

`railway-bootstrap.yml` این ترتیب را enforce می‌کند:

1. بررسی دوبارهٔ readiness درست پیش از mutation؛
2. ساخت idempotent پروژه، محیط و سرویس خالی؛
3. **یک** `variableCollectionUpsert` برای دقیقاً ۸۴ مقدار با
   `skipDeploys=true`؛
4. یک replica، healthcheck `/health` و دامنهٔ Railway؛
5. `serviceConnect` به `lesanifarzane-cmyk/Zaramonad1@release` به‌عنوان تنها
   trigger ساخت اولیه؛ هیچ mutation دوم deploy/redeploy ارسال نمی‌شود؛
6. بررسی SUCCESS/ACTIVE و سپس HTTP 200 روی `/health`.

اگر از قبل حتی یک Deployment وجود داشته باشد، guard از trigger دوم جلوگیری
می‌کند و گزارش خطا را به تلگرام می‌فرستد.

## اجرای محلی اضطراری

فقط با فایل plaintext خصوصی و خارج از Git:

```bash
export RAILWAY_API_TOKEN='<account token>'
python ops/railway/migrate_r99q41.py \
  --apply --deploy \
  --repo lesanifarzane-cmyk/Zaramonad1 \
  --branch release \
  --env-file /secure/path/env_zaramonad1.json
```

اسکریپت محلی نیز شمارش دقیق ۸۴، repo/branch و one-deploy guard را بررسی می‌کند.
هیچ‌گاه فایل plaintext یا توکن را commit نکنید.
