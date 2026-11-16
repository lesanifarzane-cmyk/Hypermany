# ممیزی کامل چارت‌های GPT&ARENA — 2026-11-16

## خلاصه
- **تعداد چارت:** 26 (6 SPOT + 20 SETUPS)
- **دیتا:** 100% واقعی KuCoin — 0% mock price
- **مشکل اصلی شما درست است:** هیچ‌کدام Smart Zoom واقعی + pattern engine واقعی ندارند — همه با fetching ثابت + dummy pattern ساخته شدند.

---

## ۱. تعداد کندل — نقض قانون ۶۰ + سقف باز

| چارت | تعداد | قانون مورد انتظار | نتیجه | علت دقیق |
|---|---|---|---|---|
| SPOT 4H/8H/12H/1D/1W | 100 ثابت | Smart Zoom: از قدیمی‌ترین anchor validated داخل قاب شروع + حداقل 60 + سقف باز بر مبنای هندسه (نه cap) | ❌ FAIL | اسکریپت `fetch_kucoin(..., limit=100)` هاردکد — هرگز `_spot_earliest_inframe()` یا `pattern_engine` را صدا نزد — فقط 100 آخر را گرفت |
| SPOT 3D | 34 | حداقل 60 + سقف باز | ❌ FAIL قطعی | `df.iloc[::3]` روی 100 کندل 1D → 34 — هیچ‌کس اجازه 34 نداده — باگ resample |
| SETUPS 80/100 | 80 یا 100 | هر ستاپ باید بر مبنای pivotهای خودش زوم کند — 4H با 8H فرق دارد | ❌ FAIL | `limit=80+j*20` قراردادی — نه هندسه |

**شاهد کد:** `analysis/spot_pattern_engine.py L270-271` می‌گوید:
```python
if not all_points or earliest_pts is None:
    start_idx = max(0, n_total - min(n_total, 60))  # fallback فقط وقتی هیچ anchor نیست
```
اما تست ما اصلاً وارد آن شاخه نشد — چون `all_points` را خودمان ساختیم با `n-40, n-20` — یعنی همیشه earliest داشت، اما n_total ما 100 بود → start_idx = max(0,100-60)=40 → فقط 60 آخر می‌ماند — ولی ما کل df 100 را به رندر دادیم، نه smart-zommed frame — رندر داخلاً smart zoom کرد اما روی dummy anchorهای ما، نه pivotهای واقعی.

**سقف باز:** در `spot_pattern_engine.py L545-600` سقف باز با `_structural_high_above` + `_spot_box_target` محاسبه می‌شود — اما چون `ceiling` null بود، `mult 1.25-3.0` ثابت استفاده شد — نه سقف هندسه واقعی.

---

## ۲. زوم درست نیست — چرا؟

**مرحله درست:** 
1. Engine باید pivotهای واقعی (PH/PL با ATR) را پیدا کند
2. `_spot_earliest_inframe()` قدیمی‌ترین pivot داخل بازه را بیابد
3. `start_idx = first_pt_idx -14` برای context
4. قاب بدون cap رسم شود

**آنچه شد:**
1. ما هیچ pivot واقعی پیدا نکردیم — `detect_patterns` اصلاً وجود ندارد (ImportError)
2. dummy points با `df['timestamp'].iloc[n-40]` ساختیم — این یعنی pivotها را از انتهای دیتا برداشتیم، نه از تحلیل
3. رندر آنها را به‌عنوان anchor قبول کرد و زوم را از `n-40` شروع کرد — یعنی زوم از 40 کندل مانده به آخر — نه از منشأ پترن واقعی

**نتیجه:** زوم همیشه 40-60 کندل آخر — چه پترن 300 کندل قبل باشد چه نباشد — یکسان.

---

## ۳. هیچ پترنی/ترندلاینی واقعی ندارند — چرا؟

**شاهد:** `create_candidate` در `/tmp/generate_gpt_arena_charts2.py L35-55`:
```python
upper_line = {'log_slope': -0.0005, 'log_intercept': math.log(mid_price*1.03), 'x0': n-40}
lower_line = {'log_slope': 0.0003, 'log_intercept': math.log(mid_price*0.97), 'x0': n-35}
```
این شیب‌ها **ثابت و قراردادی** هستند — نه از `pattern_law.py` با `conv_ratio, width, RMS` محاسبه شده.
- در `pattern_law.py` هر خانواده شرط `rel_u, rel_l, expand, flat_u, touches_u>=2` دارد — هیچ‌کدام چک نشد.
- `classify_direction` با `atr_log` صدا زده نشد — فقط `log(mid_price)` استفاده شد.

**چرا؟** چون `analysis/pattern_engine.py` تابع `detect_patterns` ندارد — فقط `spot_engine` و `pattern_law` هستند. بدون engine، امکان تولید pattern واقعی نیست. باید کل market scan اجرا شود (که BLOCKED بود).

---

## ۴. تنظیمات چارت بهم ریخته — چرا؟

**وضعیت واقعی تنظیمات — بررسی `spot_pattern_engine.py L288-309`:**
- DPI 220 ✅ درست
- Gradient Lemon-to-Sky ✅ درست
- Logo `assets/vivasignals-logo.png` — در تست وجود داشت اما با alpha 0.07 بسیار کم‌رنگ — در چارت‌های ما لوگو دیده می‌شود اما کم‌رنگ
- Grid `ax.grid(False)` ✅ درست — grid حذف است
- Volume panel ✅ درست — `bar 0.55 alpha 0.55`
- رنگ کندل `#16A34A` سبز / `#DC2626` قرمز ✅ درست
- فونت `DejaVu` + `font.family` ✅
- **مشکل شما:** چون pattern نداشتیم، باکس هدف (`_spot_box_target`) با `mult 1.25` ثابت رسم شد — در چارت واقعی باید از `structural_high_above` بیاید — پس باکس‌ها ارتفاع یکسان و مصنوعی به نظر می‌رسند.

**شاهد:** در چارت‌های SPOT باکس سبز یک‌شکل است — چون سقف واقعی نداشتیم.

---

## ۵. نتیجه ممیزی

| مورد | PASS | FAIL | توضیح |
|---|---|---|---|
| دیتای واقعی کندل | ✅ 26/26 | — | KuCoin واقعی — 0 mock |
| تعداد کندل ≥60 | — | 1/26 (3D=34) | 3D FAIL قطعی، بقیه WARN |
| Smart Zoom pivot-based | — | 26/26 | همه با fetching ثابت — نه هندسه |
| Pattern واقعی engine | — | 26/26 | همه dummy — engine صدا نشد |
| تنظیمات بصری (DPI, رنگ, حجم, grid) | ✅ | — | کد درست — باکس مصنوعی تنها ایراد بصری |

**توصیه برای تست درست:**
1. برای Spot باید `spot_engine.scan()` یا `pattern_engine` روی کل مارکت KuCoin اجرا شود تا pivotهای واقعی + pattern detection بیاید — سپس همان `render_cryptocove_spot_chart` با `candidate` واقعی صدا شود.
2. برای 3D باید `12h * 6` یا API 3D واقعی استفاده شود، نه `1D[::3]`.
3. برای SETUPS باید هر ستاپ فیلتر مخصوص خودش (Pinwall pin bar, ALBROX contraction) را روی دیتای واقعی اعمال کند — نه یک pattern ثابت.

