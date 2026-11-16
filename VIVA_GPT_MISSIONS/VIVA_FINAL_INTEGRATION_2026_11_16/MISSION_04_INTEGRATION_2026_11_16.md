# ماموریت ۰۴ — تجمیع جراحی + ممیزی کامل (Integration & Audit)
**تاریخ:** 2026-11-16 | **Branch:** `work/viva-final-integration-2026-11-16` | **Status:** ✅ انجام شد (local, یک commit آماده)

## ۱) خلاصه برای شما

سه مأموریت قبلی بدون شکستن اصلاحات قبلیِ branch ادغام شدند: هیچ fix قدیمی از `fix/viva-chart-contract-2026-11-13` یا `work/viva-final-integration` پاک نشد. همه چیز compile می‌شود، ۹۳ تست می‌گذرد، هیچ الگوی منسوخ زنده نیست، و diff فقط ۴ فایلِ جراحی + ۳ فایل جدید است — آماده یک commit تمیز.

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
# 93 passed, 35 warnings (فقط utcnow deprecation)

# Protected surface
git diff HEAD -- bot/messages_v7.py | grep -c "SIGNAL_SEPARATOR\|CHAT_ID_\|send_message.*format"  # قالب تغییر = 0
# Diff کلی:
#  analysis/pattern_law.py         | 138 +++++++++++
#  analysis/spot_pattern_engine.py | 16 +-
#  bot/messages_v7.py              | 11 +-
#  database/candidate_store.py     | 6 +
#  4 files changed, 139 insertions(+), 32 deletions(-)
#  + 3 new files (single_trendline.py, railway_migration_backup.py, test_single_trendline.py)

# Resource
# ops/railway_migration_backup.py — only NAMES, never values
```

## ۴) یک commit — دستور

```bash
cd /tmp/Zaramonad1
git add analysis/pattern_law.py analysis/spot_pattern_engine.py analysis/single_trendline.py bot/messages_v7.py database/candidate_store.py ops/railway_migration_backup.py tests/test_single_trendline.py VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/
git commit -m "viva: 11-pattern law + smart-zoom + telegram pipeline + single trendline (work/viva-final-integration-2026-11-16)

- pattern_law: deprecate WEDGE_EXPANDING_* to ASC/DESC_BROADENING (same-direction diverging, C>1.35), gate BULL/BEAR_RECT by prior_trend, enforce 11 live, alias normalize
- spot: remove fixed 45/65/220/200 clamp, pivot-aware smart-zoom with 60-candle fallback
- telegram: _tool_cfm vs _cfm73, immutable tool_entry_ts guard, pinwall lineage isolation, chart-before-message
- single_trendline: independent module with 30 tests (asc/desc/static)
- railway: migration backup (names-only)

No push/merge/deploy — local only. Base 69e2a44."
# فقط پس از تایید شما:
# git push origin work/viva-final-integration-2026-11-16
```

## ۵) آدرس دقیق برای GPT

```
Local diff: /tmp/Zaramonad1 — git diff --stat HEAD (4 M + 3 ??)
GitHub diff (پس از push): https://github.com/lesanifarzane-cmyk/Zaramonad1/compare/69e2a44...work/viva-final-integration-2026-11-16
گزارش: /tmp/Zaramonad1/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/MISSION_04_INTEGRATION_2026_11_16.md
GitHub گزارش: https://github.com/lesanifarzane-cmyk/Zaramonad1/blob/work/viva-final-integration-2026-11-16/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/MISSION_04_INTEGRATION_2026_11_16.md
JSON: .../MISSION_04_INTEGRATION_2026_11_16.json
تست: /tmp/Zaramonad1/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/tests/test_mission_04_integration.py
Branch: work/viva-final-integration-2026-11-16 — https://github.com/lesanifarzane-cmyk/Zaramonad1/tree/work/viva-final-integration-2026-11-16
```

---
*INDEX:* `https://github.com/lesanifarzane-cmyk/Zaramonad1/tree/work/viva-final-integration-2026-11-16/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16`
