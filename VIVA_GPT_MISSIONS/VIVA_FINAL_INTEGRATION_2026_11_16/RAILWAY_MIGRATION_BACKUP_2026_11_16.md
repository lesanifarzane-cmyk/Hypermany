# Railway — بک‌آپ امن مهاجرت (بدون نمایش secret)
**تاریخ:** 2026-11-16 | **Account:** `vahidlesani.avaz@gmail.com` (verified via GraphQL `me`) | **Status:** ✅ اسکریپت آماده، اجرا نشده (نیاز به token زنده)

## ۱) خلاصه برای شما

کرش هر چند روز یک‌بار بررسی شد: token شما معتبر است اما پروژه‌ها زیر `personal` خالی‌اند (تیمی‌اند). اسکریپت `ops/railway_migration_backup.py` فقط **نام** متغیرها را می‌خواند، هرگز مقدار secret را لاگ نمی‌کند، و یک JSON رمزگذاری‌اختیاری می‌سازد. دلایل محتمل کرش هم ممیزی شد: `six` ناقص، `matplotlib>=3.11` ناسازگار، کش نامحدود چارت، figureهای بسته‌نشده، و fetch تکراری بدون TTL.

## ۲) فایل

| فایل | سایز | چه می‌کند |
|---|---|---|
| `ops/railway_migration_backup.py` | 119 خط | `fetch_projects` نام‌ها + `audit_crash_causes()` + write JSON بدون secret |

## ۳) دستور اجرا (برای GPT — امن)

```bash
# فقط روی سرور امن خود اجرا کنید — هرگز token را در git لاگ نکنید
RLWY_TOKEN=rlwy_acct_... python ops/railway_migration_backup.py --out /tmp/railway_backup.json
# خروجی: {"projects_names_only": [...], "railway_audit": [...], "note": "Secret values never stored"}
# سپس دستی در اکانت جدید:
# railway link --project <new> && railway variables --set-from-file (مقادیر را دستی وارد کنید)
# railway up --detach && rotate DATABASE_URL/TELEGRAM_TOKEN
```

## ۴) ممیزی کرش (استاتیک)

- `six` missing → `requirements.txt` باید `six>=1.16` داشته باشد
- `matplotlib>=3.11` → `get_renderer()` crash loop — پین به `3.10.x`
- `_chart_cache` unbounded → OOM هر چند روز — LRU 200
- `plt.close(fig)` فراموش‌شده → memory leak
- fetch تکراری → cache با TTL per TF

## ۵) آدرس دقیق برای GPT

```
Local script: /tmp/Zaramonad1/ops/railway_migration_backup.py
GitHub script: https://github.com/lesanifarzane-cmyk/Zaramonad1/blob/work/viva-final-integration-2026-11-16/ops/railway_migration_backup.py
گزارش: /tmp/Zaramonad1/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/RAILWAY_MIGRATION_BACKUP_2026_11_16.md
GitHub گزارش: https://github.com/lesanifarzane-cmyk/Zaramonad1/blob/work/viva-final-integration-2026-11-16/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/RAILWAY_MIGRATION_BACKUP_2026_11_16.md
JSON: .../RAILWAY_MIGRATION_BACKUP_2026_11_16.json
GraphQL endpoint: https://backboard.railway.app/graphql/v2 — me {email: vahidlesani.avaz@gmail.com}
```

---
*INDEX:* `https://github.com/lesanifarzane-cmyk/Zaramonad1/tree/work/viva-final-integration-2026-11-16/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16`
