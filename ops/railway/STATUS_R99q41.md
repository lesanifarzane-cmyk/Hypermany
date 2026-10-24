# وضعیت مهاجرت Railway — Zaramonad1

> این سند جایگزین یادداشت موقت R99q41 شده است. اعداد ۶۲/۶۷ متغیر و مقصد
> `viva-signals`/`smc-scanner2` دیگر معتبر نیستند.

## مقصد قطعی

| مورد | مقدار |
|---|---|
| Repository | `lesanifarzane-cmyk/Zaramonad1` |
| Deploy branch | `release` فقط |
| Railway project | `Zaramonad1` |
| Railway service | `Zaramonad1` |
| Environment | `production` |
| Healthcheck | `/health`، timeout=120s |
| Replica | 1 |

مخزن اصلی `vahidlesani/vivasignals-pro` دست‌نخورده باقی می‌ماند و مقصد این
مهاجرت نیست.

## متغیرها

- مرجع پیوست‌شده: ۸۰ مقدار غیرمحرمانه.
- رمزها: ۴ مقدار (`TELEGRAM_TOKEN`, `DATABASE_URL`, `GEMINI_API_KEY`,
  `VIVA_APP_PASSWORD`).
- جمع user-managed: **۸۴**.
- Railway-provided values جداگانه و خودکار تزریق می‌شوند.
- payload قابل استقرار در Git فقط به شکل
  `ops/railway/env_zaramonad1.json.enc` است.
- فهرست بدون مقدار و تصمیم‌های audit در
  `ops/railway/env_zaramonad1.manifest.json` ثبت شده است.

چهار calibration جدید نسبت به فایل مرجع:

```text
EXPERIMENTAL_TLBREAK_ENABLED=false
P1234_MIN_ADX=20
PINWALL_QUALITY_ENABLED=true
PINWALL_QUALITY_MIN_SCORE=60
```

`VIVA_TLBREAK_ENABLED=true` مستقل است و مسیر معتبر Trendline Break را روشن نگه
می‌دارد. `EXPERIMENTAL_P1234_ENABLED=false` است؛ ADX=20 فقط guard آمادهٔ مرحلهٔ
آزمایشی آینده است.

## کنترل هزینه بدون افزایش شمارش Variable

پنج cache control از defaultهای همان کد استفاده می‌کنند. Deployment teardown
در `railway.json` با `overlapSeconds=0` و `drainingSeconds=10` ثبت شده است.
در نتیجه مجموعهٔ Railway همچنان دقیقاً ۸۴ مقدار user-managed دارد.

## وضعیت آمادگی پلتفرم

ملاک آمادگی فقط `platformStatus.isStable` نیست. `watch_status.py` علاوه بر آن،
متن اعلان‌های **فعال** صفحهٔ رسمی را می‌خواند. تا وقتی عبارتی مانند «new signups
remain paused» وجود داشته باشد:

- `ready=false`؛
- `projectCreate` اجرا نمی‌شود؛
- هیچ Variable نوشته و هیچ Deploy آغاز نمی‌شود.

پس از رفع واقعی محدودیت، watcher ده‌دقیقه‌ای bootstrap را فراخوانی می‌کند.
Bootstrap یک bulk upsert با `skipDeploys=true` و فقط یک deployment trigger روی
`release` دارد و نتیجه را به مقصد خصوصی تلگرام گزارش می‌کند.
