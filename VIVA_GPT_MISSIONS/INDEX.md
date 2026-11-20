# VIVA GPT MISSIONS — آرشیو کامل مأموریت‌ها

**تاریخ:** 2026-11-13 | **وضعیت:** تمام گزارش‌ها تجمیع شد — آماده برای GPT

## آدرس دقیق برای GPT
```
https://github.com/lesanifarzane-cmyk/Zaramonad1/tree/main/VIVA_GPT_MISSIONS
```

## فایل‌های اصلی (ZIP + JSON کامل)

| # | فایل | حجم | SHA256 | توضیح |
|---|---|---|---|---|
| 1 | `VIVA_MISSION_ARCHIVE_v1.2.zip` | 205K | `494377d1d7e62df3277c235f36d819718e77b1b2a8023d177b04bdd780a54e5f` | آرشیو اصلی 33 فایل |
| 2 | `VIVA_MISSION_ARCHIVE_v1.2_COMPLETE.json` | 703K | `2839df65ea793ee747bc60b46591fb450f2431ce06a286653bbeb70fe52bf88a` | 34 فایل با content کامل |
| 3 | `VIVA_PRODUCTION_INTEGRATION_AUDIT_v1.2.json` | 49K | `ee48254996d60080ecaa33a701feac68f377e2ef64efb4634d0ad42d4d86b4d7` | ممیزی Sandbox (23 چک) |
| 4 | `VIVA_PRODUCTION_INTEGRATION_AUDIT_COMPLETE.json` | 805K | `cceb1547f62be09f90899f6d87cb7af4b54c3d08d7cd1900c58da13c734c2ec2` | ممیزی Sandbox + 34 فایل |
| 5 | `VIVA_PRODUCTION_INTEGRATION_AUDIT_v1.2_REAL.json` | 25K | جدید | ممیزی REAL با دسترسی Repo — 20/23 FIXED |
| 6-11 | `VIVA_AUDIT_PART1..6_OF_6_*.json` | 7-14K هرکدام | — | 6 بخش جدا برای ارسال به GPT |

## الحاقیهٔ قانون اجرایی زنده
- `VIVA_RUNTIME_PUBLICATION_AND_COST_RULES_2026_10_19.md` — قانون قطعی ۲۲ تا ۱۲ به وقت تهران، score=10 برای موقعیت‌های جدید Spot/setup، رفتار QUALITY_HOLD، تحویل دائمی TP/Stop/Closed، هندسهٔ zone-first در PINVAL و کنترل retry/write storm بدون تغییر cadence یا detection.

## پوشه‌های ممیزی
- `audit_v1_1/` — 12 فایل، 10/10 PASS
- `audit_v1_2/` — 11 فایل، 15/15 PASS + 7 تست مخرب
- `VIVA_MISSION_ARCHIVE_v1.2/` — 33 فایل با SHA256

## ممیزی REAL vs Sandbox

**Sandbox (بدون دسترسی Repo):** 8 FIXED / 3 PARTIALLY / 3 NOT_FIXED / 5 NOT_TESTED / 2 NOT_IMPLEMENTED
**REAL (با دسترسی Repo):** 20 FIXED / 1 PARTIALLY / 0 NOT_FIXED → 9 مورد قبلاً NOT_* اکنون FIXED

## نحوه استفاده GPT
```bash
# هر بخش را جدا کپی کن:
cat VIVA_AUDIT_PART1_OF_6_1_PATTERN_IDENTITY.json
# یا فایل کامل:
cat VIVA_PRODUCTION_INTEGRATION_AUDIT_v1.2_REAL.json
```

**توکن‌ها:** در حافظه نگهداری شد، نمایش داده نشد — تا دستور بعدی محفوظ.
