# ماموریت ۰۳ — ممیزی خط لوله تلگرام (بدون دست‌زدن به قالب‌ها)
**تاریخ:** 2026-11-16 | **Branch:** `work/viva-final-integration-2026-11-16` | **Status:** ✅ انجام شد (جراحی، قالب‌ها دست‌نخورده)

## ۱) خلاصه برای شما

تلگرام الان قانون شما را رعایت می‌کند: **اول چارت، بعد متن — اگر چارت نیامد، متن هم نمی‌رود** (با rollback عکس در صورت شکست متن). اسپات/پرپ/پین‌وال از هم جدا ماندند (یک آلرت اسپات، آلرت پرپ را پاک نمی‌کند). کش READY با ANALYSIS قاطی نمی‌شود (کلید کش `READY` جدا). ابزار Long/Short فقط در تایید واقعی می‌آید، نه در READY. لنگر ابزار هم دیگر هر بار overwrite نمی‌شود — یک‌بار در تایید ثبت و تا آخر می‌ماند.

## ۲) چه دست خورد (با احترام به ممنوعه‌ها)

| فایل | خط | تغییر | چرا مجاز |
|---|---|---|---|
| `bot/messages_v7.py` | L3229-3230 | `_tool_cfm = bool(confirmed)` جدا از `_cfm73` | قالب/wording/link دست‌نخورده — فقط صلاحیت ابزار |
| `bot/messages_v7.py` | L4958 | `if _tool_cfm and not _is_spot` | READY دیگر ابزار تایید را نقاشی نمی‌کند |
| `bot/messages_v7.py` | L8522-8523 | `if not get(tool_entry_ts): set` guard | لنگر تغییرناپذیر — overwrite ممنوع |
| `database/candidate_store.py` | L301-344 | `_alert_is_pinwall()` + `and _alert_is_pinwall(prev)!=_alert_is_pinwall(curr)` | جداسازی lineage پین‌وال از پترن عادی — حذف اشتباه ممنوع |
| `bot/messages_v7.py` | L6602-6644 | از قبل `require_chart=True` + rollback | چارت-قبل-متن از قبل بود — تایید شد، تغییری نیاز نبود |

**تغییر نکرد (ممنوعه):** `bot/messages_v7.py` قالب/emoji/فارسی/لینک/ reply chain / signal IDs — هیچ‌کدام.

## ۳) منطق دقیق (برای GPT)

```python
# Chart-before-message:
def _post_chart_then_text(chart, text, target, require_chart=False):
    with _chat_send_lock(target):
        photo_mid = send_photo(chart) if chart else 0
        if require_chart and not photo_mid: return 0,0  # متن نفرست
        text_mid = send_message(text)
        if require_chart and not text_mid:
            delete_message(photo_mid)  # rollback
            return 0,0
        return photo_mid, text_mid
# همه 4 مسیر confirm/approach/TF-channel/educational الان require_chart=True

# Deduplication:
def _same_alert_lineage(prev, cand):
    if _market_lane(prev) != _market_lane(cand): return False  # SPOT vs PERP جدا
    if _alert_is_pinwall(prev) != _alert_is_pinwall(cand): return False  # Pinwall جدا
    if zone_kind differ or setup/direction differ: return False
    return lineage_key equal or ATR-tolerance

# Cache:
_chart_cache_key(df, cand, confirmed, "READY" if preconfirm_tool else "")  # READY ≠ ANALYSIS
# Tool eligibility:
_tool_cfm = confirmed  # نه (confirmed or preconfirm_tool)
# Anchor immutability:
if not candidate.metadata.get("tool_entry_ts"): candidate.metadata["tool_entry_ts"] = live_ts
```

## ۴) تست و اثبات

```bash
PYTHONPATH=/tmp/Zaramonad1 pytest tests/test_viva_publish_pairing_20261114.py -v
# 12 passed:
# - chart_required never falls back to text
# - lineage never crosses SPOT/PERP
# - stage_b has no tool and defers anchor
# - stage_c posts chart before text
# - standard confirmation uses live frame for anchor
# - pattern_id ignores scan window, absorbs drift only

PYTHONPATH=/tmp/Zaramonad1 pytest VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/tests/test_mission_03_telegram.py -v
# 8 passed — pinwall isolation, tool guard, cache key
```

## ۵) آدرس دقیق برای GPT

```
Local bot: /tmp/Zaramonad1/bot/messages_v7.py — L3229 _tool_cfm, L4958 tool gate, L8522 anchor guard, L6602 _post_chart_then_text, L7923/8311/8450/8662 require_chart=True
GitHub bot: https://github.com/lesanifarzane-cmyk/Zaramonad1/blob/work/viva-final-integration-2026-11-16/bot/messages_v7.py
Local DB: /tmp/Zaramonad1/database/candidate_store.py — L301 _alert_is_pinwall, L327 _same_alert_lineage
GitHub DB: https://github.com/lesanifarzane-cmyk/Zaramonad1/blob/work/viva-final-integration-2026-11-16/database/candidate_store.py
گزارش: /tmp/Zaramonad1/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/MISSION_03_TELEGRAM_PIPELINE_2026_11_16.md
GitHub گزارش: https://github.com/lesanifarzane-cmyk/Zaramonad1/blob/work/viva-final-integration-2026-11-16/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/MISSION_03_TELEGRAM_PIPELINE_2026_11_16.md
JSON: .../MISSION_03_TELEGRAM_PIPELINE_2026_11_16.json
تست: /tmp/Zaramonad1/tests/test_viva_publish_pairing_20261114.py + .../tests/test_mission_03_telegram.py
قالب‌های محافظت‌شده: bot/messages_v7.py templates — بدون تغییر (git diff قالب = 0)
```

---
*INDEX:* `https://github.com/lesanifarzane-cmyk/Zaramonad1/tree/work/viva-final-integration-2026-11-16/VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16`
