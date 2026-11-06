# ۱۴ آبان — پچ‌های جراحی Gemini-4 + ده رندر واقعی اوربیت

تاریخ اجرا: 2026-11-06 · شاخه: `audit-release` · دیتا: **Ourbit (اسپات، کندل واقعی)**

---

## ۱) دامنهٔ تغییر (فقط ۶ فایلِ اعلام‌شده)

| فایل | تعداد پچ | چه چیزی |
|---|---|---|
| `bot/messages_v7.py` | ۲۰ | زوم LAW-01، خط افقی ساختگی، دایرهٔ پیوت، رنگ/خط‌چین LAW-10، لنگر باکس و ابزار LAW-05، خوشه LAW-04، ۲ تی‌پی ۷۰/۳۰ LAW-07، حذف خط تکراری LAW-11 |
| `tools/render_spot_cryptocove.py` | ۱ | حذف کامل لوگوی طلایی پایین‌راست (جراحی ۱) |
| `tools/render_perp_white.py` | ۳ | شکل‌دهی فارسی سرصفحه (جراحی ۲) + قفل ylim روی هندسهٔ رسم‌شده (LAW-03) |
| `analysis/spot_engine.py` | ۱ | تارگت ساختاری از تایم بالاتر وقتی در تایم فعلی سقف/کف نیست (LAW-06) |
| `analysis/pattern_engine.py` | ۲ | حذف وتوی ماهیت: هر دو ضلع مجاز + فلگ `counter_trend_trade` (LAW-07) |
| `analysis/quality_engine.py` | ۳ | ALBROX در pure-break (LAW-08) + کلوز قاطع = تأیید فوری (LAW-09) |

هیچ تغییری در لینک‌چین پیام، `public_code`، دیتابیس، جدول‌های ورود/خروج و تم گرافیکی انجام نشد.
اسکریپت قابل بازبینی: `tools/patch_14aban.py` (۲۸ جای‌گذاری، هر کدام با assert یکتا).

### انحراف‌های آگاهانه از متن پچ (با دلیل)

1. **LAW-08 ALBROX شرطی شد** — متن پچ می‌گفت ALBROX را بی‌قید به `_pure_break_setup` اضافه کن. با تست‌ها ثابت شد این کار زنجیرهٔ ALBROX را از مسیر «تأیید نواحی» بیرون می‌اندازد و کد رد را از `COUNTER_TREND` به `WAIT_FIRST_CLOSE_BREAK` تغییر می‌دهد. الان فقط وقتی ALBROX خط روند/پترن دارد به خانوادهٔ pure-break می‌پیوندد (همان قید خودِ JSON: «در زمانی که خط روند/پترن دارد»).
2. **LAW-09 آستانهٔ فاصله گرفت** — «بدنه ≥ ۰٫۲۰ ATR» تنها کافی نبود: ستارهٔ فیک‌اوت ۱۲:۱۵ در تست DOT (بدنه ۰٫۲۵ ATR، کلوز فقط ۰٫۱۵ ATR بالای خط) تأیید می‌شد و قانون فیک‌اوت را می‌کشت. شرط نهایی: بدنه ≥ ۰٫۲۰ ATR **و** کلوز ≥ ۰٫۳۵ ATR فراتر از خط → تأیید فوری، بدون انتظار.
3. **LAW-11 یک‌خط‌درهر‌ضلع** — پچ فقط می‌گفت حلقه‌های کمکی skip شوند؛ ولی شاهد واقعی (ETH 1h) نشان داد **دو خط HIGH از خودِ `render_patterns`** می‌آید (شیب ۱٫۵۸۶ و ۱٫۳۱۳). تابع `_one_line_per_side` اضافه شد: در هر ضلع فقط قوی‌ترین خط می‌ماند (بیشترین پیوت، بعد نزدیک‌ترین به قیمت لایو).

---

## ۲) ده رندر — `renders_ourbit_14aban/`

دیتا: `https://api.ourbit.com/api/v3/klines` — ۱۵m/۳۰m/۶۰m/۴h/۸h/۱d بومی، ۲h/۱۲h/۳d/۱w ری‌سمپل سخت (بدون forward-fill). هیچ کندل ساختگی نیست؛ `manifest.json` ونو و OHLC را ثبت کرده است.

| # | فایل | ستاپ | نماد/تایم | پترن | بریک |
|---|---|---|---|---|---|
| ۱ | `PINVAL_BTCUSDT_1h.png` | PINVAL | BTC 1h | BROADENING_WEDGE_ASC | INSIDE |
| ۲ | `PINVAL_ETHUSDT_4h.png` | PINVAL | ETH 4h | CHANNEL_DESCENDING | INSIDE |
| ۳ | `TECHCLASSIC_LINKUSDT_4h.png` | TECHCLASSIC | LINK 4h | CHANNEL_DESCENDING_BROAD | INSIDE |
| ۴ | `TECHCLASSIC_BTCUSDT_1d.png` | TECHCLASSIC | BTC 1d | CHANNEL_DESCENDING | INSIDE |
| ۵ | `ALBROX_ADAUSDT_4h.png` | ALBROX | ADA 4h | CHANNEL_DESCENDING | FALSE_BREAK_DOWN |
| ۶ | `ALBROX_XRPUSDT_1h.png` | ALBROX | XRP 1h | BROADENING_WEDGE_DESC | INSIDE |
| ۷ | `TLBREAK_ETHUSDT_1h.png` | TLBREAK | ETH 1h | BROADENING_WEDGE_DESC | INSIDE |
| ۸ | `TLBREAK_BTCUSDT_4h.png` | TLBREAK | BTC 4h | CHANNEL_DESCENDING | INSIDE |
| ۹ | `SPOT_ENAUSDT_4h.png` | اسپات | ENA 4h | TRENDLINE | BREAK_DOWN |
| ۱۰ | `SPOT_XLMUSDT_1w.png` | اسپات | XLM 1w | TRENDLINE | BREAK_DOWN |

`CONTACT_SHEET.png` = هر ده چارت در یک تصویر. نسخهٔ قبل از پچ‌ها برای مقایسه: `renders_prepatch_14aban/`.

### چه چیزی در چشم دیده می‌شود (تأیید چشمی)

- **حذف لوگوی طلایی پایین**: در هیچ‌کدام از ۱۰ چارت نیست (تستِ مارک هم به همین دلیل منسوخ شد).
- **حذف خط تکراری**: ETH 1h قبلاً دو خط قرمز موازی داشت → الان یکی. ADA 4h هم دیگر خطِ شکسته/کینک‌دار ندارد.
- **لنگر ابزار لانگ/شورت**: مقایسهٔ BTC 4h قبل/بعد: باکس ابزار از حدود ۳۰ کندل عقب به لبهٔ کندل لایو آمد و تا ۶ کندل آینده ادامه دارد.
- **باکس اسپات از کندل لایو**: ENA 4h و XLM 1w باکس را دقیقاً از کندل لایو شروع می‌کنند، لیبل قرمز زیر باکس.
- **بدون پیوت معلق**: دایره‌های پیوت در ۱۰ چارت همه روی کندلِ همان تایم نشسته‌اند (گارد `0.5·ATR`).

---

## ۳) موارد باز (بازرسی چشمی، عمداً دست‌نخورده)

1. **برچسب «BINANCE SPOT» در چارت اسپات** — با دیتای اوربیت هم همان واژه چاپ می‌شود (`render_spot_cryptocove` خط ~۹۰۳، رشتهٔ ثابت). باکس جراحی به آن نرسیده بود؛ اگر بفرمایید در یک پچ جدا همان‌جا به ونو داینامیک وصل می‌شود.
2. **باکس اسپات در 1w غول می‌شود** — `_min_h14 = |level| · max(d_span·0.35, 0.012)` (خط ۷۴۷): در تایم هفتگی دامنهٔ لاگ بزرگ است، پس کف باکس از تارگت خیلی پایین‌تر می‌افتد (۰٫۰۳۸ در برابر تارگت ۰٫۱۵۰۹). لیبل هم زیر جدول ورود/خروج می‌افتد.
3. **ضلع بالا در بعضی ستاپ‌ها غایب است** — TLBREAK BTC 4h و ALBROX XRP 1h فقط ضلع پایین دارند. علت: `render_patterns` برای آن نماد فقط خط LOW می‌دهد (در نسخهٔ قبل از پچ هم همین بود، پس رگرسیون نیست) — یعنی ریشه در آشکارساز است، نه رندر.
4. **پنج تست منسوخ** (کد طبق قانون شما مانده، تست حرف قدیمی را می‌زند):
   - `test_round21_pattern_nature.py` (۳ تست) و `test_round24_nature.py` → فرض «یک‌ماهیتی» که LAW-07 آن را برداشت.
   - `test_r99q30_spot_quality_and_cadence.py::test_the_mark_is_resampled_and_the_brand_sits_beside_it` → شمردن ۳ فراخوانِ `lanczos` که یکی‌اش لوگوی حذف‌شده بود.

   بقیهٔ مجموعه: **۱۶۲۰ passed, ۱ skipped**.

---

## ۴) بازتولید

```bash
python tools/patch_14aban.py            # پچ‌ها (idempotent نیست: از درخت تمیز اجرا شود)
python tools/audit_render_ourbit_10.py  # ده رندر + manifest
python -m pytest -q                     # ۱۶۲۰ passed / ۵ منسوخ
```
