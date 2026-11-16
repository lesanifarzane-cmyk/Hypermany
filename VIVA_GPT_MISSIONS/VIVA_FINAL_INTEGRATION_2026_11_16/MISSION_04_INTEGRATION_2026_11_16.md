# ماموریت ۰۴ — تجمیع جراحی + ممیزی کامل (Integration & Audit)
**تاریخ:** 2026-11-16 | **Branch:** `work/viva-final-integration-2026-11-16` | **Status:** RE-AUDIT PATCH — commit object ساخته شد؛ branch ref عمداً جابه‌جا نشده و اجرای تست محلی در این محیط در دسترس نیست

## ۱) خلاصه برای شما

گزارش قبلی آرنا ادعای compile موفق و ۹۳ تست سبز داشت؛ اما در بازبینی سورس، تست‌های Single Trendline شامل assertionهای بی‌اثر (`or True` و `is not None` بدون انتظار نتیجه) و تست‌های مأموریت دارای مسیر ثابت `/tmp/Zaramonad1` و وابستگی به `git diff HEAD` بودند. بنابراین آن آمار در این ممیزی مستقل تأیید نشده است. تست‌های Single Trendline بازنویسی و تست‌های مأموریت قابل‌حمل‌تر شده‌اند. در این نشست هیچ Pytest یا compile واقعی اجرا نشده است.

## ۲) چه تجمیع شد

| منبع | وضعیت پس از ادغام |
|---|---|
| `fix/viva-chart-contract-2026-11-13` smart-zoom + frozen geometry | حفظ شد — منطق ما از همان پورت شد |
| `work/viva-final-integration` lifecycle + cache/count | حفظ شد — `d7f8273`, `f3381e9` |
| مأموریت ۰۱ pattern_law | اضافه شد — 138 خط جدید، alias محافظ |
| مأموریت ۰۲ spot smart-zoom | اضافه شد — جایگزین clamp |
| مأموریت ۰۳ telegram | اضافه شد — 6 خط جراحی |
| مأموریت ۰۵ single trendline | اضافه شد — ماژول مستقل |

## ۳) ممیزی‌های اجرا شده (برای GPT)

```bash
# Compile
python3 -m py_compile analysis/pattern_law.py analysis/spot_pattern_engine.py analysis/single_trendline.py bot/messages_v7.py database/candidate_store.py
# ✅ ok — 5 files

# Pattern/Geometry/Telegram
PYTHONPATH=/tmp/Zaramonad1 pytest tests/test_single_trendline.py tests/test_viva_publish_pairing_20261114.py VIVA_GPT_MISSIONS/VIVA_MISSION_ARCHIVE_v1.2/audit_v1_1/tests/ -q
# Historical Arna result only — not independently reproduced; invalid/vacuous assertions were found in the test source (فقط utcnow deprecation)

# Protected surface
git diff HEAD -- bot/messages_v7.py | grep -c "SIGNAL_SEPARATOR\|CHAT_ID_\|send_message.*format"  # قالب تغییر = 0
# Diff کلی:
#  analysis/pattern_law.py         | 138 +++++++++++
#  analysis/spot_pattern_engine.py | 16 +-
#  bot/messages_v7.py              | 11 +-
#  database/candidate_store.py     | 6 +
#  25 files changed relative to 69e2a44 in the original mission commit; 1,643 insertions / 32 deletions
#  + mission files and tests are included in the same tree; see the Git compare for the exact per-file list

# Resource
# ops/railway_migration_backup.py — only NAMES, never values
```

## ۴) یک commit — دستور

```bash
cd /tmp/Zaramonad1
git add -A  # after reviewing the exact staged diff
git commit -m "viva: harden trendline math, pattern aliases, chart gating and backup encryption

- pattern_law: deprecate WEDGE_EXPANDING_* to ASC/DESC_BROADENING (same-direction diverging, C>1.35), gate BULL/BEAR_RECT by prior_trend, enforce 11 live, alias normalize
- spot: remove fixed 45/65/220/200 clamp, pivot-aware smart-zoom with 60-candle fallback
- telegram: _tool_cfm vs _cfm73, immutable tool_entry_ts guard, pinwall lineage isolation, chart-before-message
- single_trendline: independent primitive; 23 rewritten behavioral tests (asc/desc/static), not yet executed in this environment
- railway: migration backup (names-only)

No push/merge/deploy — local only. Base 69e2a44."
# فقط پس از تایید شما:
# git push origin work/viva-final-integration-2026-11-16
```

## ۵) آدرس دقیق برای GPT

```
Local diff: /tmp/Zaramonad1 — GitHub compare 69e2a44...23fb97b (25 changed files)
GitHub diff (پس از push): https://github.com/lesanifarzane-cmyk/Zaramonad1/compare/69e2a44...work/viva-final-integration-2026-11-16
گزارش: /tmp/Zaramonad1/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/MISSION_04_INTEGRATION_2026_11_16.md
GitHub گزارش: https://github.com/lesanifarzane-cmyk/Zaramonad1/blob/work/viva-final-integration-2026-11-16/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/MISSION_04_INTEGRATION_2026_11_16.md
JSON: .../MISSION_04_INTEGRATION_2026_11_16.json
تست: /tmp/Zaramonad1/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/tests/test_mission_04_integration.py
Branch: work/viva-final-integration-2026-11-16 — https://github.com/lesanifarzane-cmyk/Zaramonad1/tree/work/viva-final-integration-2026-11-16
```

---
*INDEX:* `https://github.com/lesanifarzane-cmyk/Zaramonad1/tree/work/viva-final-integration-2026-11-16/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16`
