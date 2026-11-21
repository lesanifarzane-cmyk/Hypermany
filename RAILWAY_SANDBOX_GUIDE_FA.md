# راهنمای تاریخی Railway برای ایجنت (سامانهٔ قدیمی؛ اجرا نکنید)

> **منسوخ:** این سند وضعیت حساب/پروژهٔ قدیمی `Zaramonad1` در 2026-11-08 را ثبت کرده است. آن حساب و IDها بعداً بازنشسته شدند؛ دامنهٔ زیر اکنون `404 Application not found` می‌دهد و هیچ‌کدام برای `mon.setup` منبع وضعیت زنده نیستند. عملیات جاری فقط از `ops/railway/README.md` و workflowهای identity-bound انجام می‌شود.

**ساخته‌شده:** ۱۷ آبان ۱۴۰۵ / 2026-11-08
**وضعیت تاریخی آن روز:** فعال بود — `https://zaramonad1-sandbox-sandbox.up.railway.app`

---

## ۱) شناسنامهٔ محیط‌ها

| | Production | **Sandbox** |
|---|---|---|
| پروژه | `Zaramonad1` | `Zaramonad1` (همان) |
| Project ID | `1721e1bc-dd41-4058-a1f8-75da9248e174` | همان |
| Environment | `production` | **`sandbox`** |
| Environment ID | `7f21636c-9bcc-4830-85d8-aa6747b43fce` | **`d82aac68-a885-45ac-aa78-63eb7fc7c781`** |
| Service | `Zaramonad1` | **`Zaramonad1-sandbox`** |
| Service ID | `75094eb7-5a77-4e8d-9d6c-69bd345b07b3` | **`dea345cd-1bc5-47df-861c-a0839f28b701`** |
| شاخه | `main` | **`test/surgical-fix-2026-11-08`** |
| دامنه | (دامنهٔ زنده) | `https://zaramonad1-sandbox-sandbox.up.railway.app` |
| startCommand | `python combined_service.py` | همان |
| healthcheck | `/healthz` سبک (timeout 120) | همان؛ `/health` برای diagnostics دستی |
| replicas | 1 | 1 |
| متغیرها | ۹۵ | **۱۰۵** (۹۵ کپی + ۱۰ ایمنی) |

**توکن:** `~/.railway_token` (حالت `600`) — هرگز commit و هرگز چاپ نمی‌شود.
**Railway CLI:** `npm i -g @railway/cli` با prefix=`~/.npm-global` ⇒ `railway` در `PATH`.

---

## ۲) دستورات آماده (کپی-پیست)

### ▸ نگاه کردن به وضعیت هر دو محیط
```bash
cd /home/user/zaramonad
bash ops/railway/sb.sh status
```

### ▸ فقط اسم متغیرها (مقدارها هرگز چاپ نمی‌شود)
```bash
bash ops/railway/sb.sh vars                 # سندباکس
bash ops/railway/sb.sh vars 7f21636c-9bcc-4830-85d8-aa6747b43fce   # پروداکشن
```

### ▸ سلامت سندباکس
```bash
bash ops/railway/sb.sh health
curl -sS https://zaramonad1-sandbox-sandbox.up.railway.app/health | python3 -m json.tool
```

### ▸ لاگ سندباکس
```bash
bash ops/railway/sb.sh logs
```

### ▸ همگام‌سازی دوبارهٔ متغیرهای پروداکشن → سندباکس
```bash
python3 ops/railway/sb_sync_vars.py            # dry run (پیش‌فرض)
python3 ops/railway/sb_sync_vars.py --apply    # نوشتن + اثبات اینکه پروداکشن دست‌نخورده
```

### ▸ دیپلوی امن روی سندباکس
```bash
bash ops/railway/sb.sh deploy-sandbox <commitSha>
```

### ▸ دیپلوی پروداکشن (نیازمند کلمهٔ عبور صریح)
```bash
bash ops/railway/sb.sh deploy-prod ALLOW-PROD <commitSha>
```

### ▸ ساخت/بازسازی تریگر دنبال‌کردن شاخهٔ تست
```bash
bash ops/railway/sb.sh retrigger
```

### ▸ کمک
```bash
bash ops/railway/sb.sh          # فهرست کامل
```

---

## ۳) دستورات ایجنت GPT (MCP + Skill + CLI)

### ▸ ۳-۱) MCP نصب شد — ۴۷ ابزار ریلوی برای ایجنت

```bash
# Codex        → /home/user/.codex/config.toml
# Claude Code  → /home/user/.claude.json
# Cursor       → /home/user/.cursor/mcp.json
# OpenCode     → /home/user/.config/opencode/opencode.json
cat /home/user/.cursor/mcp.json
```
```json
{
  "mcpServers": {
    "railway": { "command": "railway", "args": ["mcp", "local"] }
  }
}
```

> ⚠️ بعد از نصب MCP، ابزار ایجنت را **ری‌استارت** کنید تا ثبت شود.

**ابزارهای کلیدی در دسترس ایجنت (۴۷ تا):**
`environment_status` · `list_services` · `list_deployments` · `deploy` · `get_logs` ·
`list_variables` · `set_variables` · `get_service_config` · `update_service` ·
`create_environment` · `link_service` · `generate_domain` · `list_domains` ·
`service_metrics` · `http_error_rate` · `http_requests` · `http_response_time` ·
`scale_service` · `docs_search` · `docs_fetch` · `whoami` · …

### ▸ ۳-۲) Skill رسمی ریلوی نصب شد

```
/home/user/.agents/skills/use-railway/SKILL.md          (۳۲ کیلوبایت)
/home/user/.agents/skills/use-railway/references/       (۲۰ سند: deploy, operate,
                                                        configure, sandbox, tracing,
                                                        setup, databases, …)
/home/user/.agents/skills/use-railway/scripts/           (ابزار تحلیل DB، railway-api.sh)
```

ایجنت با گفتن «Railway» این skill را خودکار بار می‌کند.

### ▸ ۳-۳) تست دستی MCP از خط فرمان

```bash
export PATH="/home/user/.npm-global/bin:$PATH"
export RAILWAY_TOKEN="$(cat ~/.railway_project_token)"

printf '%s\n%s\n%s\n' \
 '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}' \
 '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
 '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"environment_status","arguments":{"projectId":"1721e1bc-dd41-4058-a1f8-75da9248e174","environmentId":"d82aac68-a885-45ac-aa78-63eb7fc7c781"}}}' \
 | railway mcp local 2>/dev/null
```

### ▸ ۳-۴) `railway api` — GraphQL تمیز با جستجوی اسکیما

```bash
export PATH="/home/user/.npm-global/bin:$PATH"
export RAILWAY_TOKEN="$(cat ~/.railway_project_token)"

railway api search "variables"                      # جستجوی اسکیما
railway api describe "VariableUpsertInput"          # شرح یک نوع
railway api 'query { environment(id:"d82aac68-…"){ name } }'
```

### ▸ ۳-۵) ایجنت Railway (دستیار داخلی ریلوی)

```bash
export PATH="/home/user/.npm-global/bin:$PATH"
export RAILWAY_TOKEN="$(cat ~/.railway_project_token)"

railway agent -p "وضعیت deployment سرویس Zaramonad1-sandbox چیست؟" \
  -e d82aac68-a885-45ac-aa78-63eb7fc7c781 \
  -s dea345cd-1bc5-47df-861c-a0839f28b701
```

### ▸ ۳-۶) دو توکن — کدام برای چه

| توکن | فایل | دامنه | کاربرد |
|---|---|---|---|
| Account token | `~/.railway_token` | کل حساب | ساخت env/service، مدیریت env، خواندن متغیرهای هر دو محیط |
| **Project token** | `~/.railway_project_token` | **فقط محیط sandbox** | MCP، `railway api`، `railway agent`، `railway variables` |

> Project token عمداً فقط به **محیط sandbox** محدود شده تا یک نشت، پروداکشن را تهدید نکند.

### ▸ ۳-۷) لینک کردن CLI (اختیاری)

```bash
export PATH="/home/user/.npm-global/bin:$PATH"
export RAILWAY_TOKEN="$(cat ~/.railway_account_token 2>/dev/null || cat ~/.railway_token)"
cd /home/user/zaramonad
railway link -p Zaramonad1 -e sandbox -s Zaramonad1-sandbox
railway status
```

---

## ۳-ب) دستورات مستقیم GraphQL (وقتی helper کافی نیست)

> ⚠️ `urllib` به GraphQL ریلوی **403 Cloudflare** می‌خورد. حتماً با `curl` و User-Agent مرورگر.

```bash
export RAILWAY_TOKEN="$(cat ~/.railway_token)"

# وضعیت کلی پروژه
curl -sS -H "Authorization: Bearer $RAILWAY_TOKEN" \
  -H "Content-Type: application/json" \
  -H "User-Agent: Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36" \
  -d '{"query":"query($p:String!){ project(id:$p){ name environments{edges{node{id name}}} services{edges{node{id name}}} } }","variables":{"p":"1721e1bc-dd41-4058-a1f8-75da9248e174"}}' \
  https://backboard.railway.app/graphql/v2 | python3 -m json.tool
```

```bash
# متغیرهای یک سرویس (نام + مقدار) — فقط برای env مشخص
curl -sS -H "Authorization: Bearer $RAILWAY_TOKEN" \
  -H "Content-Type: application/json" \
  -H "User-Agent: Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36" \
  -d '{"query":"query($p:String!,$e:String!,$s:String){ variables(projectId:$p,environmentId:$e,serviceId:$s) }","variables":{"p":"1721e1bc-dd41-4058-a1f8-75da9248e174","e":"d82aac68-a885-45ac-aa78-63eb7fc7c781","s":"dea345cd-1bc5-47df-861c-a0839f28b701"}}' \
  https://backboard.railway.app/graphql/v2 | python3 -m json.tool
```

```bash
# دیپلوی سندباکس روی یک commit مشخص
curl -sS -H "Authorization: Bearer $RAILWAY_TOKEN" \
  -H "Content-Type: application/json" \
  -H "User-Agent: Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36" \
  -d '{"query":"mutation($s:String!,$e:String!,$c:String!){ serviceInstanceDeployV2(serviceId:$s,environmentId:$e,commitSha:$c) }","variables":{"s":"dea345cd-1bc5-47df-861c-a0839f28b701","e":"d82aac68-a885-45ac-aa78-63eb7fc7c781","c":"<SHA>"}}' \
  https://backboard.railway.app/graphql/v2
```

---

## ۴) قوانین ایمنی سندباکس (خودکار اعمال می‌شود)

| متغیر | مقدار سندباکس | چرا |
|---|---|---|
| `CHAT_ID*` (۹ کلید) | `0` | سندباکس **هرگز** به چت‌های تلگرام پروداکشن پیام نمی‌دهد |
| `TELEGRAM_ENABLED` | `false` | خاموش‌کردن کامل ارسال |
| `VIVA_TELEGRAM_ENABLED` | `false` | همان، لایهٔ دوم |
| `SEND_ENABLED` | `false` | همان |
| `DRY_RUN` / `VIVA_DRY_RUN` | `1` | اجرای آزمایشی |
| `VIVA_SANDBOX_MODE` | `1` | نشانگر محیط سندباکس |
| `VIVA_SANDBOX_READONLY` | `1` | فقط‌خواندنی |
| `VIVA_SANDBOX_NO_TRADES` | `1` | هیچ معامله‌ای ثبت نمی‌شود |
| `VIVA_PREBREAK_ENABLED` | `false` | پیش‌شکست (کانال Telegram) خاموش |
| `VIVA_SPOT_CHAIN_CHARTS` | `false` | زنجیرهٔ چارت Spot خاموش |
| `RAILWAY_ENVIRONMENT*` | خود Railway | به‌صورت خودکار `sandbox` |

**پروداکشن دست‌نخورده است** — این را `sb_sync_vars.py` بعد از هر نوشتن **می‌خواند و مقایسه می‌کند** و اگر تغییری دیده شود خطا می‌دهد.

---

## ۵) دروازهٔ امنیتی پروداکشن (خیلی مهم)

وقتی سندباکس اضافه شد، **سه workflow** که سرویس را با «تعداد» انتخاب می‌کردند می‌شکستند:

| فایل | مشکل | وضعیت |
|---|---|---|
| `railway-approved-deploy-2026-11-07-pattern-selection.yml` | `len(services) != 1` | ✅ **اصلاح شد** — حالا با **نام** انتخاب می‌کند |
| `railway-approved-deploy-20261028-pattern-geometry.yml` | همان | ✅ اصلاح شد |
| `railway-approved-deploy-20261027.yml` | از قبل با نام فیلتر می‌کرد | ✅ فقط کامنت شد |
| `railway-deploy.yml` | از قبل با نام فیلتر می‌کرد | ✅ دست‌نخورده |

> بدون این اصلاح، دیپلوی بعدی پروداکشن **با خطا متوقف می‌شد** (چون حالا ۲ سرویس در پروژه است).

---

## ۶) وضعیت فعلی

| مورد | وضعیت |
|---|---|
| محیط سندباکس | ✅ ساخته شد (`d82aac68-…`) |
| سرویس سندباکس | ✅ ساخته شد (`dea345cd-…`) |
| متغیرها | ✅ ۱۰۵ متغیر (۹۵ کپی + ۱۰ ایمنی) |
| کانفیگ نمونه | ✅ آینهٔ پروداکشن (start/health/replicas) |
| تریگر شاخهٔ تست | ✅ روی `test/surgical-fix-2026-11-08` |
| دامنه | ✅ `zaramonad1-sandbox-sandbox.up.railway.app` |
| سلامت | ✅ HTTP 200 روی `/health` |
| دیپلوی فعلی | `main` @ `bfc5e09` (همان SHA پروداکشن) |
| **پروداکشن** | ✅ **دست‌نخورده** — deployment `cdf90357`، SHA `bfc5e09`، همان زمان |

### ⚠️ وضعیت نهایی — هر دو مشکل حل شد

**۱) مشکل «تغییر معلق ۱۸۵ موردی» → حل شد.**
علت: `environmentCreate` با `sourceEnvironmentId: production` یک **کلون** ساخت که با
پیام «New environment based on production» روی **شناسهٔ سرویس پروداکشن** (`75094eb7-…`)
stage شده بود — یعنی ۸۵ تغییر که همه به سرویس Production اشاره می‌کردند.

راه‌حل: پچ را با `environmentStageChanges` با کانفیگ پاک **باز-key** شد
(روی `dea345cd-…` = سرویس سندباکس) و شاخهٔ منبع به شاخهٔ تست تغییر کرد.

| | قبل | بعد |
|---|---|---|
| تغییرات ارجاع‌دهنده به **سرویس Production** | **۸۵** | **۰** ✅ |
| تغییرات ارجاع‌دهنده به **سرویس Sandbox** | ۰ | ۷۴ ✅ |

**۲) مشکل «شاخه روی GitHub نیست (404)» → حل شد.**
شاخهٔ `test/surgical-fix-2026-11-08` به GitHub push شد ⇒ **HTTP 200** (کنترل‌شده).

| | مقدار |
|---|---|
| کامیت جدید | **`f24d368cc42da35c462c281a9fc63b5631680f98`** |
| Auto-deploy | ✅ خودکار اجرا شد (BUILDING → SUCCESS) |
| `boot_sha` روی `/health` | **`f24d368cc42d`** ✅ |

**۳) پروداکشن دست‌نخورده (اثبات):**

| | Production | Sandbox |
|---|---|---|
| Deployment | `SUCCESS` | `SUCCESS` |
| SHA | `bfc5e09` (**تغییری نکرد**) | `f24d368` ✅ کد جدید |
| Branch | `main` | `test/surgical-fix-2026-11-08` |
| زمان | `2026-11-07T20:48:21Z` (همان) | `2026-11-09T01:28:00Z` |
| Pending ops | **۰** | ۱ (۷۴ تغییر ← فقط سندباکس) |

**۴) ایمنی در حال اجرا تأیید شد** (از متغیرهای زندهٔ سندباکس):
`CHAT_ID*` (۹ کلید) = `0` · `TELEGRAM_ENABLED=false` · `SEND_ENABLED=false` ·
`DRY_RUN=1` · `VIVA_SANDBOX_READONLY=1` · `VIVA_SANDBOX_NO_TRADES=1`

---

## ۷) توکن‌ها

| توکن | کجاست | وضعیت |
|---|---|---|
| Railway (`rlwy_acct_…`) | `~/.railway_token` (600) | ✅ نگه‌داری شد، commit نشده، چاپ نشده |
| GitHub (`ghp_…`) | `~/.gh_token` (600) | ✅ همان |
| Railway CLI | `~/.npm-global/bin/railway` | نصب شد (CLI فقط **project token** می‌پذیرد؛ با account token کار نمی‌کند — برای همین همه‌چیز از راه GraphQL انجام شد) |
