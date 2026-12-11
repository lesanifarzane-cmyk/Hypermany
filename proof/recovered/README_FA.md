# بازیابی کیفیت Spot — شاهد محلی، بدون انتشار

> وضعیت: فقط clone کاری. هیچ commit، push، deploy یا write در Supabase انجام نشده است.

## ریشهٔ زمانی

- `9b3fe2b0f3aceee33be8e0f9c7d02a2ca313a2eb` در ۲۷ نوامبر قرارداد بصری پذیرفته‌شده را داشت: tape با marginهای طبیعی حداقل ۶۰٪ پنل می‌ماند و فقط ادامهٔ target دور clip می‌شد.
- مسیر **مجزای** `MACRO_INSIDE` با تابع `detect_spot_macro_patterns` اولین‌بار در `ebf30365daca4e1fa70906d04121d221b8fd76a8` در ۲۹ نوامبر وارد شد. deploy همان commit شکست خورد؛ نخستین descendant موفق production، `1bb7175c17b85749e7701b46ed04303820ece6f0` بود.
- detector/adapter مبنای پذیرفته‌شده در `2223e277b53ad4b3b29cf02f321feda668b5d789` تثبیت شد.
- `973c8095df32456e61f20aeea6d401cbb5593013` در ۴ دسامبر دو تغییر مسئله‌ساز را هم‌زمان وارد کرد: renderer قانون ۶۰٪ را برعکس کرد (کندل حداکثر ۶۰٪ و target همیشه کامل) و restore شدن adapter به 2223، quality gateهای بعدی macro را حذف کرد؛ در نتیجه rank قدیمیِ span-first دوباره بلندترین جفت را حتی با دو ضلع متعلق به دوره‌های متفاوت انتخاب می‌کرد.

## اصلاح محدود

1. قانون viewport پذیرفته‌شدهٔ 9b3 بازگردانده شد: target دور clip، tape حداقل ۶۰٪.
2. فاصلهٔ فیزیکی ۲ سانتی‌متر از محور زمان و ۲٫۷۵ سانتی‌متر از محور قیمت حفظ شد؛ اگر floor-space لازم باشد، viewport با span ثابت جابه‌جا می‌شود، نه اینکه tape کوچک شود.
3. x آینده همچنان داخل future strip فشرده می‌شود، ولی y خط اکنون روی **display x** محاسبه می‌شود؛ بنابراین rail در live candle زاویه عوض نمی‌کند.
4. انتخاب LIVE دست‌نخورده ماند. فقط lane ماکرو یک selection mode مجزا گرفت:
   - overlap زمانی دو ضلع حداقل ۰٫۵؛
   - عمر ضلع ضعیف حداکثر نصف span شواهد (با کف ۳۰ bar)؛
   - containment روی معادلات بدون refit/trim؛
   - band روی crop طبیعی renderer، بدون دست‌کاری خط یا touch؛
   - rank بر اساس coherence و freshness قبل از raw span.
5. PIEVERSE از broadening نامرتبط به `CHANNEL_ASCENDING` منسجم با overlap=`0.9291` اصلاح شد.
6. PIPPIN هیچ macro دوخطی reference-grade ندارد و به‌درستی ساکت می‌ماند؛ fixture پذیرفته‌شدهٔ قدیمی همچنان single upper rail است.

## replay واقعی lifecycle

`proof/recovered/lifecycle_scan.json` خروجی مستقیم `scan_spot_alerts` روی tapeهای frozen است:

- BEATUSDT 1d: `LIVE / BREAK_DOWN / CHANNEL_DESCENDING`
- XLMUSDT 1d: `LIVE / NEAR_BREAK / BROADENING_DESCENDING`
- PIEVERSEUSDT 1d: `MACRO / MACRO_INSIDE / CHANNEL_ASCENDING`
- FARTCOINUSDT 1d: `LIVE / NEAR_BREAK / BROADENING_DESCENDING`
- PIPPINUSDT: بدون خروج public

رندرهای مستقیم همین lifecycle در `proof/recovered/lifecycle_renders/` هستند. `contact_lifecycle.jpg` contact sheet آن‌هاست.

## اعداد مستقل

`proof/recovered/metrics.json`:

- همهٔ پنج proof تصویری: `composition_allowed=true`
- tape fraction: `0.60 .. 1.00`
- band fraction: `0.141 .. 0.369` با cap=`0.40`
- فاصلهٔ محور قیمت: دقیقاً `2.75cm`
- فاصلهٔ محور زمان: حداقل `2.00cm`
- خطای شیب لگاریتمی projection: کمتر از `2e-16` (بدون kink)
- BEAT target: `target_clipped=true`
- PIEVERSE macro: overlap=`0.9291`، weak-edge age=`126` در span=`376`

## اعتبارسنجی نهایی

- suite متمرکز Spot: `146 passed`
- subset سخت‌سازی provenance/proof پس از آخرین تغییر test-only: `15 passed`
- کل repository با dependencyهای pin‌شده در `requirements.txt`: `2213 passed, 5 skipped` در `200.52s`
- `python -m py_compile` برای sourceهای تغییرکرده: موفق
- `git diff --check`: موفق

## فایل‌های شاهد

- `contact_recovered.jpg`: پنج render تشخیصی (شامل 4h و 1d)
- `contact_lifecycle.jpg`: چهار render واقعی lifecycle
- `metrics.json`: viewport/composition/spacing/slope و SHA-256ها
- `lifecycle_scan.json`: خروجی raw lifecycle
- `render_records/`: commandهای immutable هر case و suppression رکورد PIPPIN
- `chronology.json`: provenance زمانی machine-readable و تأیید نبود commit/push/deploy/write
