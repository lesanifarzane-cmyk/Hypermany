# Hypermony — runbook و وضعیت مهاجرت (برای هر ایجنت/سشن جدید)

> این فایل را قبل از هر دیپلوی یا تغییر Railway بخوان. اولویت: دستور مستقیم مالک > `LAWS_AND_REQUIREMENTS.md` > این فایل > `PROJECT_HANDOFF.md` (که بخشی‌اش قدیمی است).
> آخرین به‌روزرسانی: 2027-01-01 (بعد از مهاجرت Setup 4 → Hypermony).

## ۱) وضعیت واقعی زیرساخت (بعد از مهاجرت)

| مورد | مقدار |
|---|---|
| حساب Railway | `asmael.lesani@gmail.com` (حساب جدید) |
| پروژهٔ Railway فعال | **Hypermony** — ID `eb49f49d-57ac-4a39-9db6-282c20d750cd` |
| Environment | `production` — ID `9b321b94-7e48-4fd6-bc07-8782b945a1d9` |
| Service | `hypermany` — ID `36fe53d1-7385-486b-b470-098e0144dd5b` |
| دامنهٔ فعال | `hypermany-production.up.railway.app` (در GitHub: `RAILWAY_PRODUCTION_DOMAIN`) |
| پروژهٔ قدیمی | **Setup 4** — ID `1ef1601b-c550-4fa4-b6f7-7b11ed4aacc9`؛ سرویس `f0a68da0-…` **خاموش** (deployment متوقف شد، دامنه ۵۰۲). برای rollback نگه داشته شده؛ **هرگز** روشن یا حذف نشود مگر مالک صریح بگوید. |
| دیتابیس | Supabase پروژهٔ `smc-scanner2` (ref `esxjzxktsiacglnbzlyu`)؛ Railway فقط کد را اجرا می‌کند. |
| کد production | **`8ea5135d31af904fd709b778b7f25ef904f18db0`** (PR #176) — از طریق Railway CLI آپلود شد (`railway up`)، نه از GitHub provider. `BUILD_INFO=c3d049bc6`. |
| وضعیت زنده (2027-01-01 ~۰۰:۵۰ UTC) | سرویس بالا، `/health` = 200، `database.durable=true`. |

### سوئیچ‌های زنده روی سرویس Hypermony (تصمیم مالک، نه کد)
- **والت‌ها / Hyperliquid / اسمارت‌مانی: خاموش** — `SMART_MONEY_ENABLED=0`، `SMART_MONEY_TELEGRAM_ENABLED=0`، `SMART_MONEY_PUBLICATION_PAUSED=1`. (مالک: «والت‌ها خاموش بمانند».) گیت `telegram_publication_ready` فقط گزارش است و ارسال را مسدود نمی‌کند.
- **اسپات: خاموش** — `SPOT_ENGINE_ENABLED=0` (مقدار snapshot قدیمی هم `0` بود). مالک گفته «اسپات روشن است» — **با تأیید مالک** این مورد باید بررسی و در صورت نیاز با دستور صریح روشن شود.
- **اسکن اصلی سیگنال (setup deep scan): خاموش** — `SETUP_DEEP_SCAN_ENABLED` در Railway تعریف نشده، پس پیش‌فرض کد `0`. کامنت کد: «Owner decision 2026-12-13 … Set SETUP_DEEP_SCAN_ENABLED=1 only by explicit owner instruction.» به همین دلیل discovery اجرا نمی‌شود و `scans=0` است. **تا دستور صریح مالک، روشن نشود.**
- **نتیجه:** مانیتور هر ۳ دقیقه روی کاندیدهای قدیمی می‌چرخد؛ سیگنال جدیدی تولید نمی‌شود. دیتابیس: آخرین `signals` در ۱۴ دسامبر، آخرین `publication_outbox` در ۳۰ دسامبر ۱۷:۰۰ UTC. یعنی سکوت پیش از مهاجرت هم بوده.
- `SPOT_SYMBOL_LIMIT=200` روی سرویس است ولی کد فقط `100` را قبول می‌کند (لاگ: `Invalid integer environment variable SPOT_SYMBOL_LIMIT`). تغییر آن فقط با تصمیم مالک.
- `CHAT_ID_VIVA_SIGNALS` خالی است (عمدی). `details chat` مطابق لاگ `-1004445510338` با عنوان `📈 VIVA-HYPE-PERP` است؛ هشدار title mismatch هنوز باز است.

## ۲) GitHub — ریپو، شاخه‌ها، Secrets و Variables

- ریپو: `lesanifarzane-cmyk/Hypermony` (نام قبلی `Hypermany`؛ **در قانون مالک نام ریپو Hypermany ذکر شده — هنوز تأیید نشده که نام نهایی کدام باشد**).
- **وضعیت visibility: PUBLIC** (در زمان نوشتن این فایل). قانون: public فقط برای دیپلوی/پوش لازم است و مالک دستی تغییر می‌دهد؛ ایجنت نمی‌تواند visibility را عوض کند (403).
- شاخه‌ها:
  - `main` — یکپارچه‌سازی. PR فیچر → `main`. push روی `main` **دیپلوی نمی‌کند**.
  - `release` — تنها شاخهٔ دیپلوی production. الان روی `83f4436` است (**هنوز production نیست**؛ production = `8ea5135`).
  - `arena/*-hypermany` — شاخه‌های کاری ایجنت‌ها.
- Secrets (فقط نام): `RAILWAY_TOKEN` (توکن پروژه)، `RAILWAY_API_TOKEN` (توکن حساب)، `BACKUP_PASSPHRASE`، `SETUP4_MIGRATION_PASSPHRASE`، `SMART_MONEY_EXISTING_VIVA_CHAT_ID`.
- Variables: `RAILWAY_PROJECT_ID`، `RAILWAY_ENVIRONMENT_ID`، `RAILWAY_SERVICE_ID` و `RAILWAY_PROJECT_NAME=Hypermony` و `RAILWAY_PRODUCTION_DOMAIN=hypermany-production.up.railway.app` — همه روی IDهای **Hypermony** هستند. **هرگز** آن‌ها را به IDهای Setup 4 برنگردانید.

## ۳) workflowها و کدام برای چیست

| فایل | کار | وضعیت |
|---|---|---|
| `.github/workflows/railway-deploy-hypermony.yml` | **دیپلوی Hypermony** (CLI upload + گیت‌ها + /health) | جدید. trigger: push روی `release` و `workflow_dispatch` با `confirm=DEPLOY`. |
| `.github/workflows/railway-deploy.yml` | دیپلوی **قدیمی Setup 4** (`EXPECTED_PROJECT_NAME: Setup 4`، manifest ۹۷ کلیدی، runtime controls) | **برای Hypermony استفاده نشود.** روی push به `ops/railway/deploy-request.json` اجرا می‌شود ولی job فقط روی `release` اجرا می‌شود و در preflight به‌خاطر نام Setup 4 متوقف می‌شود. |
| `.github/workflows/tests.yml` | pytest (`unit-tests`)؛ روی push و PR | باید سبز باشد. |
| `ops/railway/set_release_runtime_controls.py` | نوشتن ۹۷ runtime control روی Railway | **برای Hypermony اجرا نشود** (سوئیچ‌های مالک را بازنویسی می‌کند). |
| `ops/railway/env_mon_setup.manifest.json` | manifest قدیمی Setup 4 (`repository: Setup-4`) | به‌روز نشده؛ فعلاً به آن وابسته نیستیم. |

## ۴) قواعد دیپلوی (از LAWS §۱۰ + این مهاجرت)

1. کار روی شاخهٔ فیچر/`arena/*` → PR به `main` → CI (`unit-tests`) سبز.
2. `main` → `release` (PR یا merge). **این merge تنها راه دیپلوی production است.**
3. `railway-deploy-hypermony.yml` اجرا می‌شود: IDها باید به `Hypermony/production/hypermany` resolve شوند؛ CI همان SHA سبز باشد؛ `BUILD_INFO` = ۱۲ کاراکتر SHA؛ `railway up` (بدون تغییر متغیرها)؛ deployment به `SUCCESS` برسد؛ `/health` = 200 با `status=ok` و `database.durable=true`.
4. `ops/railway/deploy-request.json` (nonce) برای دیپلوی Hypermony الزامی نیست؛ nonce فقط برای workflow قدیمی است. اگر مالک بخواهد nonce برای Hypermony هم اعمال شود، باید تصمیم بگیرد.
5. **هرگز** `git add -A`. فقط مسیرهای صریح. `data/outcomes.jsonl`، `.venv_r`، فایل‌های تست محلی کامیت نشوند.
6. قبل از merge به `release` حتماً مالک تأیید کند (دیپلوی = تغییر production).
7. بعد از دیپلوی: `/health` را چک کنید و در `PROJECT_HANDOFF` وضعیت زنده را به‌روز کنید.

## ۵) چیزهایی که ممنوع‌اند (LAWS §۱۲ + مهاجرت)

- ❌ دیپلوی روی Setup 4 یا تغییر IDهای Variables به Setup 4.
- ❌ روشن‌کردن والت‌ها، اسپات، `SETUP_DEEP_SCAN_ENABLED` یا هر فلگ دیگری بدون دستور صریح مالک.
- ❌ نوشتن runtime controls روی Railway از طریق workflow.
- ❌ تغییر فرمت کارت Innovation (فریز مالک).
- ❌ حذف پروژه/سرویس قدیمی قبل از تأیید مالک (rollback window).
- ❌ ثبت مقدار Secret/متغیر در لاگ/چت (شناسه‌های عمومی مثل chat_id قابل نمایش‌اند).
- ❌ تغییر visibility ریپو توسط ایجنت.

## ۶) کارهای باز (در زمان نوشتن)

1. مالک: تأیید کند **SETUP_DEEP_SCAN_ENABLED** و **SPOT_ENGINE_ENABLED** روشن شوند یا خیر (فعلاً خاموش).
2. مالک: تأیید نام نهایی ریپو (`Hypermany` یا `Hypermony`).
3. مالک: revoke توکن‌های قدیمی Railway (`rlwy_wksp_…`، `rlwy_acct_vztf…`) و توکن‌هایی که در چت نمایش داده شده‌اند.
4. `SPOT_SYMBOL_LIMIT=200` → تصمیم مالک (`100` پیشنهاد کد).
5. هشدار `details chat title` (`VIVA-HYPE-PERP` ≠ `VIVASMC-Chanel`) — تأیید مالک روی `-1004445510338`.
6. `release` (83f4436) در مقابل `main` (61164f4): تصمیم مالک که کدام به production برود. تا آن زمان production = `8ea5135`.
7. نسخهٔ کد فعلی ایجنت‌ها `PROJECT_HANDOFF.md` بخش ۷ را به‌روز نکرده (nonce ۹۳ / `8ea5135`)؛ این فایل مرجع مهاجرت است.
