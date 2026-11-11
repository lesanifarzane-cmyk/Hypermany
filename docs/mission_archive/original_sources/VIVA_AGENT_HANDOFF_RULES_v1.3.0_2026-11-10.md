# VIVA SIGNALS PRO — Agent Handoff & Locked Engineering Rules
**نسخه:** 1.3.0  
**تاریخ تهیه:** 2026-11-10  
**مبنای مستندات:** `VIVA_SIGNAL_RULES_CHECKLIST_v1.2.0_2026-11-09.json`، `VIVA_TEST_HANDOFF_v1.2.0_2026-11-09.md` و گزارش `report (1).md`  
**وضعیت مجوز:** فقط بررسی، اصلاح و تست در محیط ایزوله؛ Push / Merge / Production Deploy مجاز نیست مگر با تأیید صریح و جداگانه مالک.

---

## 0. دستور شروع برای ایجنت

این سند را همراه فایل‌های زیر بخوان و آن‌ها را مرجع پروژه بدان:
1. `VIVA_SIGNAL_RULES_CHECKLIST_v1.2.0_2026-11-09.json`
2. `VIVA_TEST_HANDOFF_v1.2.0_2026-11-09.md`
3. `report (1).md`
4. `manifest.json` و تمام فایل‌های نمونه/PNG/داده خامی که کنار گزارش قرار دارند.
5. در خود Repository: `CHAT_CONTEXT.md`، `WORKLOG.md`، `CHANGELOG.md`، `SNAPSHOT-INFO-FA.md` و `analysis/pattern_law.py` (اگر موجودند).

**هیچ‌یک از فایل‌های بالا را صرفاً از روی نام فرض نکن؛ وجود، نسخه و محتوای واقعی آن‌ها را بررسی کن.** اگر فایل یا تصویر نمونه در دسترس نیست، آن را صریحاً Missing ثبت کن و وانمود نکن بررسی شده است.

هدف: ابتدا وضعیت واقعی GitHub و Railway را شناسایی کن، سپس baseline و تست‌ها را در workspace ایزوله آماده کن، مشکلات اثبات‌شده را اصلاح کن و گزارش قابل بازبینی تحویل بده. هیچ Production action انجام نده.

---

## 1. هویت پروژه و جلوگیری از اشتباه Repository

اطلاعات ثبت‌شده در مستندات مرجع:
- GitHub repository: `lesanifarzane-cmyk/Zaramonad1`
- Default branch گزارش‌شده: `main`
- Railway production service گزارش‌شده: `Zaramonad1`
- SHA مشاهده‌شده در ممیزی قبلی Railway: `bfc5e09440d778021d35792ec1fd4e8a0b713701`
- Commit گزارش تست تصویری مورخ 2026-11-10: `6b31e607921a50673d77c3bc3dd6f0d86737a514`
- Railway config مشاهده‌شده در ممیزی قبلی: `RAILPACK`، start command=`python combined_service.py`، healthcheck=`/health`، timeout=120s، region=`europe-west4-drams3a`، replicas=1.

**هشدار مهم درباره SHAها:** این دو SHA نقش یکسان و قطعی ندارند. `bfc5...` در ممیزی قبلی به‌عنوان SHA مشاهده‌شده Production ثبت شده؛ `6b31...` commit تحت آزمایش در گزارش تست تصویری است. هیچ‌کدام را بدون بررسی وضعیت فعلی، HEAD یا Production base فرض نکن. قبل از هر تغییر، SHA جاری Production، HEAD شاخه اصلی، وضعیت Remote و ارتباط commitها را مجدداً verify کن.

**جلوگیری از اشتباه پروژه:** اگر workspace یا credential به Repository دیگری مانند `vahidlesani/smc-scanner2` اشاره می‌کند، متوقف شو. آن پروژه را با `lesanifarzane-cmyk/Zaramonad1` ادغام یا جایگزین نکن. فقط وقتی کاربر صریحاً Repository دیگری را تعیین کرد، مسیر پروژه را تغییر بده.

---

## 2. فرمان‌های شروع و شناسایی (بدون تغییر Remote یا Production)

در ترمینال workspace ایجنت اجرا و خروجی‌ها را در گزارش ثبت کن:

```bash
pwd
git --version
python --version
python -m pip --version
gh auth status
gh repo view lesanifarzane-cmyk/Zaramonad1 \
  --json nameWithOwner,defaultBranchRef,url
```

اگر `gh` نصب/احراز هویت نیست، از credential manager یا اتصال GitHub از قبل پیکربندی‌شده محیط استفاده کن؛ از کاربر نخواه Token/Password/Secret را در چت قرار دهد.

Clone فقط در پوشه کاری ایزوله:

```bash
mkdir -p ~/work/viva-audit
cd ~/work/viva-audit
git clone https://github.com/lesanifarzane-cmyk/Zaramonad1.git
cd Zaramonad1

git remote -v
git status --short --branch
git branch -avv
git fetch --all --tags --prune
git log --oneline --decorate -20
git show -s --format=fuller HEAD
git ls-remote origin HEAD refs/heads/main
```

بررسی SHAها، بدون checkout کورکورانه:

```bash
git cat-file -t bfc5e09440d778021d35792ec1fd4e8a0b713701 2>/dev/null || true
git cat-file -t 6b31e607921a50673d77c3bc3dd6f0d86737a514 2>/dev/null || true
git merge-base --is-ancestor \
  bfc5e09440d778021d35792ec1fd4e8a0b713701 \
  6b31e607921a50673d77c3bc3dd6f0d86737a514
echo "merge-base exit=$?"
```

اگر SHA در clone موجود نبود، ابتدا fetch مناسب انجام بده؛ هیچ SHA یا branch را حدس نزن.

بعد از شناسایی Production base و main، یک branch محلی/remote-test مستقل بساز. نام پیشنهادی:

```bash
git switch -c agent/viva-pattern-geometry-audit
```

این دستور فقط branch محلی می‌سازد. تا تأیید صریح مالک، `git push` اجرا نکن.

### ممنوع تا تأیید صریح مالک
```text
git push
git push --force
git merge
gh pr merge
railway up
railway redeploy
railway down
هر نوع تغییر Railway Variables / Domains / Service Config
هر نوع تغییر Database / Supabase / Telegram / Gemini
```

---

## 3. پروتکل کار و تغییرات

1. ابتدا تمام اسناد مرجع و مسیر فراخوانی توابع را بخوان.
2. پیش از پچ، baseline را از همان commit ثبت کن: test results، log، OHLCV، geometry metadata و PNG.
3. هر ادعا را با کد و اجرای واقعی اثبات کن؛ کامنت، اسم تابع یا unit test سبز به‌تنهایی کافی نیست.
4. هر پچ باید کوچک، قابل برگشت، همراه regression test و گزارش فایل‌به‌فایل باشد.
5. قبل و بعد از پچ، دقیقاً همان ورودی‌ها و شرایط را اجرا و مقایسه کن.
6. ابتدا تست محلی/ایزوله؛ سپس گزارش. Production را برای آزمایش صدا نزن.
7. اگر دو قانون یا مستند با هم تعارض دارند، رفتار را حدس نزن؛ تعارض را ثبت و سؤال دقیق را برای مالک آماده کن.
8. تا زمانی که تمام تست‌های پذیرش و مقایسه تصویری تمام نشده، تغییر را Done اعلام نکن.
9. تعداد Commit نهایی ترجیحاً یک Commit واحد باشد؛ حداکثر سه Commit منطقی فقط اگر جداسازی واقعی و قابل دفاع لازم باشد. برای رسیدن به تعداد خاص، کار تأییدنشده را داخل Commit نگذار.
10. پیش از Commit نهایی، `git diff --check`، `git diff`، تست‌ها و فهرست فایل‌های تغییرکرده را بازبینی کن. Commit محلی نیز تا تأیید مالک مجاز نیست؛ ابتدا نتیجه را برای بازبینی ارائه کن.

---

## 4. قوانین قفل‌شده سراسری — تغییر بدون اجازه ممنوع

### 4.1 هویت و ظاهر چارت
- قالب، ابعاد، نسبت تصویر، layout، margin، grid، محورهای قیمت/زمان، پنل حجم، رنگ‌ها، فونت‌ها، عنوان‌ها و هویت بصری ثابت بمانند.
- واترمارک مرکزی باکیفیت، لوگوی کوچک بالای چارت کنار نام/برند و امضای سازنده باید حفظ شوند.
- لوگو/واترمارک را حذف، جابه‌جا، کوچک، تار یا بازطراحی نکن.
- گروه نام/برند سازنده باید طبق مرجع فعلی حدود ۲ سانتی‌متر از موقعیت چسبیده به لبه به چپ فاصله داشته باشد؛ فقط اگر baseline ثابت کرد فعلی غلط است، گزارش بده و بدون مجوز تغییر نده.
- خطوط Grid طوسی افقی/عمودی پشت کندل‌ها نباید برگردند.
- خط طوسی اضافی ALBROX را با grid، trendline و annotation اشتباه نگیر؛ ابتدا منبع دقیق آن را پیدا کن.
- حذف/تغییر لوگو، رنگ، فونت، layout یا هر دارایی برند نیازمند اجازه صریح است.
- اصلاحات مجاز چارت در این کار: منطق انتخاب داده، pivot، هندسه واقعی، مختصات خطوط، تعداد کندل/زوم و جایگاه ابزارهای معاملاتی؛ نه بازطراحی ظاهر.

### 4.2 پیام‌ها و Telegram
- ترتیب هر هشدار: ابتدا چارت، بلافاصله متن کامل همان هشدار.
- تصویر و متن باید به همان `signal_id` عمومی متصل باشند.
- قالب متن، زبان، ترتیب فیلدها، پیام‌های Approach/Confirmed/TP/SL/Result، تعداد TPها، مدیریت سرمایه، کانال‌ها و reply chain را تغییر نده.
- Unique IDها را بازتولید یا ساده‌سازی نکن.
- زنجیره پیام از Approach تا Confirmed و سپس TP/Stop/Result حفظ شود.
- هر چارت در هر مرحله lifecycle فقط یک بار رندر شود؛ همان binary یا Telegram `file_id` برای تمام کانال‌های مقصد reuse شود. برای هر کانال دوباره render نکن.
- اگر ارسال عکس شکست خورد، متن را به‌عنوان هشدار کامل و مستقل ارسال نکن؛ failure را ثبت و lifecycle را مطابق رفتار موجود reconcile کن.
- idempotency پایدار و timeout reconciliation برای جلوگیری از پیام تکراری لازم است.
- هیچ پیام واقعی به کانال‌های Telegram در تست ارسال نشود.

### 4.3 بازار Spot
- Spot فقط هشدار معاملاتی اجرایی LONG دارد.
- سناریوی نزولی فقط تحلیل/توضیح است؛ SHORT اجرایی Spot ممنوع.
- روی چارت Spot باکس Supply/Demand اضافه نکن.
- باکس هدف/شکست مجاز است، اما باید دقیقاً از Live candle یا کندل Break/اولین Touch معتبر anchor شود.
- عرض باکس‌های Spot طبق قانون فعلی حداقل ۱۲ کندل آینده است.
- Duplicate Spot alert باید با idempotency پایدار کنترل شود؛ کلید symbol/timeframe به‌تنهایی کافی نیست.
- سیاست فعلی Updateهای متن‌فقط را حفظ کن.

### 4.4 استقلال منطق Setupها
منطق Setupها نباید به یک موتور عمومی با gate مشترک و رفتار یکسان تبدیل شود:

| Setup | قانون اختصاصی قفل‌شده |
|---|---|
| PINWALL / PINVAL | اولویت با ناحیه است؛ شکست معتبر خط/Pattern نیز می‌تواند معتبر باشد. |
| PINWALL QUALITY | کیفیت‌دهنده PINWALL است؛ نباید به موتور موازی برای veto بی‌دلیل سیگنال پایه تبدیل شود. |
| ALBROX | شکست Trendline اولویت دارد؛ تأیید معتبر ناحیه نیز مجاز است. |
| TECHCLASSIC / TECHCLASS | هندسه اختصاصی خود را دارد؛ بدون تأیید مالک، Zone gate جدید برای ورود تحمیل نکن. |
| TLBREAK | خط شکست اختصاصی خود را دارد؛ Supply/Demand عمومی را به آن تحمیل نکن. |

- پنج Setup فوق باید از نظر detection، geometry، entry، confirmation، scoring و renderer trace مستقل و قابل audit باشند.
- هر Setup می‌تواند از ابزار مشترک محاسباتی استفاده کند، اما rule و veto یک Setup نباید ناخواسته بر دیگری اثر بگذارد.
- هر تغییر مشترک باید تست رگرسیون جداگانه برای همه Setupها داشته باشد.

---

## 5. قانون مالکیت تایم‌فریم (MTF) — بسیار مهم

**Trigger timeframe مالک تمام اشیای چارت است.**

- هر Zone، Trendline، Pattern، Pivot و anchor باید metadata شامل `owner_tf` داشته باشد.
- renderer فقط شیئی را رسم کند که `owner_tf == chart_tf` باشد.
- خطوط/زون‌های تایم بالاتر یا پایین‌تر را روی چارت تایم جاری وارد نکن.
- MTF می‌تواند ساختارها را مقایسه کند و بهترین Trigger TF واجد شرایط را انتخاب کند؛ اما بعد از انتخاب، هندسه همان TF باید freeze شود.
- pipeline مورد انتظار:
  1. Fetch/cache OHLCV مستقل برای هر TF.
  2. Pivot detection مستقل برای هر TF.
  3. Pattern/trendline candidate مستقل برای هر TF.
  4. مقایسه کیفیت هندسه و کامل بودن ساختار.
  5. انتخاب Trigger TF واجد شرایط.
  6. Freeze کردن TF و geometry در signal snapshot.
  7. کالیبره‌کردن pivot، anchor، history، zoom و tool placement.
  8. رسم فقط اشیای متعلق به Trigger TF.
  9. اجرای entry/confirmation rules همان Setup.
  10. ارسال چارت و متن منطبق با snapshot.
- پس از freeze شدن snapshot، در مراحل بعدی lifecycle هندسه/TF را عوض نکن؛ فقط Live price/candle/frame را مطابق رفتار فعلی refresh کن.

---

## 6. Pivot، Pattern و Trendline — معیار هندسی

### 6.1 Pivot
هر Pivot باید حداقل این metadata را داشته باشد:
- index
- timestamp
- price
- timeframe
- pivot_type / HIGH / LOW
- confirmed یا provisional
- source / exchange / dataset identity
- wick یا body basis
- دلیل پذیرفته/رد شدن و spike treatment

قواعد:
- سقف/کف باید به wick یا body طبق قانون مستند و یکسان متصل باشد.
- Wick touch را از Body close break جدا محاسبه کن.
- wickهای isolated spike را فقط با قانون robust مستند و قابل تست مدیریت کن؛ قانون r58 مربوط به تنزل pivot اسپایک از wick به body را بدون بررسی تغییر نده.
- Pivot dots/scatter روی چارت اضافه نکن.
- pivot از TF دیگر را وارد هندسه این چارت نکن.

### 6.2 Trendline
- Trendline نهایی حداقل سه برخورد مستقل و معتبر داشته باشد.
- خط دو pivot فقط WATCH/PROVISIONAL است و نباید به‌عنوان خط نهایی/سیگنال قطعی نمایش داده شود.
- خط نباید از بدنه کندل عبور غیرمجاز داشته باشد.
- برخورد wick با عبور body اشتباه نشود.
- خطوط هم‌پوشان/تکراری deduplicate شوند.
- خطی که به Live ارتباط ساختاری ندارد یا انتهای آن از نظر زمانی/ATR بسیار دور است، ساختار فعال تلقی نشود.
- خطوط خارج از محدوده داده یا شروع‌شونده از خارج فریم چارت ممنوع.
- خط اصلی، projection و خط فرعی باید از نظر metadata و style قابل تفکیک باشند.

### 6.3 Pattern geometry
- نام Pattern، توضیح متن، canonical detection object و خطوط رسم‌شده باید از یک منبع واحد بیایند.
- Falling Wedge نباید Channel نامیده شود و برعکس.
- Triangle، Flag، Channel و Wedge باید با معیار هندسی واقعی طبقه‌بندی شوند، نه صرفاً شیب یک خط.
- دو ضلع Pattern باید pivotهای مستقل، بازه زمانی مشترک و رابطه هندسی معتبر داشته باشند.
- Pattern ناقص یا هندسه نامعتبر را با خط مصنوعی تکمیل نکن.
- `argmax/argmin` fallback، adaptive fit، polyfit یا fit مخصوص renderer نباید جایگزین هندسه تأییدشده موتور شود.
- اگر هندسه معتبر وجود ندارد، خط را رسم نکن و `reason_code` قابل audit ثبت کن.
- Trendline/Patternی که از بیرون فریم وارد چارت می‌شود یا از anchor خارج از داده فعلی استفاده می‌کند، FAIL است.

### 6.4 Projection و تعارض باز
- بخش واقعی خط از اولین pivot معتبر تا آخرین نقطه اعتبار هندسی solid باشد.
- Projection پس از پایان اعتبار، style متمایز داشته باشد.
- تعداد کندل مجاز برای ادامه solid بعد از Live در اسناد قدیمی تعارض دارد؛ این قانون را خودسرانه انتخاب نکن. تعارض را گزارش کن و تا تعیین تکلیف مالک، رفتار فعلی را حفظ کن.

---

## 7. Candle count و Smart Zoom

قانون LOCKED:
- حداقل کندل نمایشی: **۹۰**.
- سقف ثابت یا سقف مصنوعی per-timeframe ممنوع.
- اگر ساختار معتبر کمتر از ۹۰ کندل است، حداقل ۹۰ کندل نمایش بده.
- اگر ساختار بیشتر از ۹۰ کندل span دارد، کل ساختار به‌علاوه context قبل از آن را نمایش بده؛ ساختار را truncate نکن.
- نمونه‌های ۷۰→۹۰، ۱۱۰→حدود ۱۲۰، ۲۵۰→حدود ۲۶۰ فقط مثال‌اند، نه جدول hard-coded.
- context قبل از شروع Pattern: برای ساختار کوتاه‌تر حدود ۲۰ کندل؛ برای ساختار بلندتر حدود ۱۰ تا ۲۰ کندل، با منطق adaptive.
- تعداد کندل واقعی رندرشده باید در metadata ثبت شود.
- فضای آینده برای باکس/ابزار معاملاتی جزو تعداد کندل تاریخی نیست.
- قاب تا Live candle بیاید؛ ساختار فعال سمت راست خوانا باشد.
- حداقل ۹۰ نباید باعث stretch یا له‌شدن کندل‌ها شود؛ horizontal zoom و vertical candle-height با هم تنظیم شوند.
- Pattern detector، pivot selector، geometry validator، candle-count selector، horizontal zoom و vertical scale یک pipeline هماهنگ باشند.
- تست spanهای ۴۰، ۷۰، ۹۰، ۱۰۰، ۱۱۰، ۱۲۰، ۲۵۰ و ۳۰۰ کندل لازم است.
- برای 1D/3D/Weekly از داده کافی استفاده کن؛ این TFها را به علت محدودیت lookback حذف نکن.
- مرجع فشردگی و تعداد کندل روزانه/سه‌روزه/هفتگی: نمونه‌های CryptoCove که مالک ارائه کرده است؛ بدون تصویر مرجع ادعای تطبیق کامل نکن.

### Spot timeframes
- 4h و 8h: کوتاه‌مدت
- 12h و 1D: میان‌مدت
- 3D و Weekly: بلندمدت
- کشف break تایم‌فریم‌های بالاتر در Spot مهم است؛ ولی اشیای TF دیگر روی چارت Trigger TF رسم نشوند.

---

## 8. Position tools و چرخه هشدار

### Pre-alert / Approaching
- فقط تحلیل/هشدار نزدیک‌شدن.
- ابزار Long/Short و پنل Entry/Stop/TP خالی یا ناقص رسم نشود.
- پیام Approach نباید به‌عنوان ورود قطعی یا Filled تعبیر شود.

### Final alert
- ابزار کامل position شامل Entry، Stop، TPها، Live price و labelهای زمان/قیمت طبق قالب فعلی رسم شود.
- Final alert یعنی ورود در انتظار Touch است، نه اینکه معامله حتماً پر شده باشد.
- مختصات ابزار باید دقیقاً از خروجی محاسباتی موتور باشد؛ renderer قیمت Entry/SL/TP را مستقل نسازد.
- عرض ابزار Setup طبق قانون قبلی ۹ کندل؛ باکس Spot طبق قانون Spot حداقل ۱۲ کندل.

### First touch / Confirmation
- مستند قبلی می‌گوید با اولین Touch معتبر، pipeline تأیید همان Setup فوراً آغاز شود و منتظر close نامرتبط نماند.
- اما confirmation دقیق می‌تواند بین Setupها intrabar first-touch یا close/retest باشد. قبل از تغییر رفتار فعلی، آن را با lifecycle موجود و خواسته مالک تطبیق بده؛ این یک **clarification gate** است.
- MTF-selected timeframe نباید بدون روشن‌شدن lifecycle مالکیت، جای Trigger timeframe اولیه را بگیرد؛ این نیز clarification gate است.
- هیچ تغییر سراسری در confirmation cadence یا late veto بدون trace کامل مسیر و تست Setup-specific انجام نشود.

### Confirmation / Results
- TF و هندسه snapshot اصلی حفظ شوند.
- فقط Live price/candle/frame طبق lifecycle موجود به‌روزرسانی شود.
- پیام‌ها، IDها و reply chain دقیقاً حفظ شوند.

---

## 9. یافته‌های قطعی آخرین گزارش تست تصویری (2026-11-10)

گزارش `report (1).md` می‌گوید تست از مسیر زنده Ourbit و مسیرهای زیر انجام شده:
```text
data.fetcher.get_market_bundle()
→ analysis.quality_engine.scan_bundle()
→ analysis.render_kit.enrich_render()
→ bot.messages_v7.generate_chart()
```

گزارش مدعی است پیام تلگرام، سیگنال واقعی، Production variable، فایل پروژه، Push و Deploy تغییر نکرده‌اند. این ادعا را در صورت نیاز با log و git status تأیید کن؛ آن را به‌عنوان مجوز تغییر Production تلقی نکن.

### نتایج نمونه‌ها
نتیجه اصلاح‌شده گزارش: **1 PASS و 4 FAIL**، نه 5/5.

| نمونه | Setup / Symbol | Pattern اعلام‌شده | نتیجه اصلی |
|---|---|---|---|
| 1 | TLBREAK / RIFUSDT | TRENDLINE | FAIL: خط با بدنه 16 از 211 کندل (7.6%) تداخل غیرمجاز داشته است. |
| 2 | ALBROX / GRTUSDT | WEDGE_FALLING | FAIL: هندسه با نام Falling Wedge نمی‌خواند و 11 از 150 کندل (7.3%) تداخل بدنه گزارش شده است؛ شکل بیشتر شبیه Channel تقریباً موازی توصیف شده است. |
| 3 | PINVAL / ANKRUSDT | CHANNEL_FLAT | FAIL: نام/هندسه با هم منطبق نیستند. |
| 4 | ALBROX / DASHUSDT | WEDGE_FALLING | FAIL: 4 از 5؟ گزارش جدول نهایی می‌گوید تداخل خط با بدنه وجود دارد؛ جزئیات دقیق را از بخش کامل گزارش و PNG استخراج کن. |
| 5 | PINVAL / INJUSDT | TRIANGLE_ASCENDING | PASS در گزارش اصلاح‌شده. |

گزارش می‌گوید در مجموع ۷۸ pivot بررسی شده و pivot جعلی پیدا نشده؛ این موضوع به معنی سالم بودن هندسه خطوط نیست. Pivot correctness و line/body-crossing دو معیار مستقل‌اند.

### نقص‌های evidence و سازگاری
- نسخه اولیه گزارش به اشتباه 5/5 PASS داده بود؛ نتیجه بعداً به 1 PASS / 4 FAIL اصلاح شد. هرگونه خلاصه قدیمی 5/5 را باطل بدان.
- اختلاف بین `manifest.json` و `report (1).md` ثبت شده: مجموعه نمادها/ترتیب/TFها در بخش‌های مختلف یکسان نیست (از جمله BNB/AAVE/UNI/IMX/ZEC در برابر RIF/GRT/ANKR/DASH/INJ). ابتدا manifest، raw OHLCV، تصاویر و report را به یک run ID و dataset hash واحد reconcile کن.
- evidence نمونه ۵ باید از نظر freshness/cache، منبع واقعی داده و timestamp کامل شود.
- تعداد هدف‌های تست‌شده در گزارش اولیه با حداقل پوشش مورد انتظار هم‌خوانی نداشته؛ حداقل ۳ target/نمونه مستقل برای معیارهای position-tool/geometry باید پوشش داده شود.
- اجرای ۴۰۰ کندل ثابت به‌تنهایی Smart Zoom را ثابت نمی‌کند؛ باید spanهای مختلف و انتخاب پویا آزمایش شوند.
- گزارش باید هر نتیجه را از روی داده و تصویر تأیید کند؛ ادعای «۰ خطای pivot» نباید جای بررسی تداخل خط با بدنه و تطابق نوع Pattern را بگیرد.
- خطاهای clutter، pivot selection، خطوط بی‌ربط HTF و فضای کافی position tool نیز در audit قبلی OPEN مانده‌اند.

**اولویت فوری اصلاح Pattern engine:** تشخیص درست Pattern، انتخاب Pivot و Anchor، جلوگیری از crossing با body، و تطابق نام/هندسه. تا وقتی این موارد درست نشده‌اند، به افزایش تعداد سیگنال یا تغییرات scoring اولویت نده.

---

## 10. تست پذیرش اجباری

برای هر test case این داده‌ها ثبت شود:
- source/exchange و endpoint یا منبع OHLCV
- symbol و market (Spot/Perpetual)
- timeframe و chart timeframe
- UTC start/end و آخرین candle timestamp
- تعداد کندل و سن آخرین candle
- dataset hash و cache hit/miss یا cache-bypass status
- commit SHA و نسخه کد
- pivot list و anchor coordinates
- Pattern canonical type و classification metrics
- line/body intersection metrics و wick-touch metrics
- owner_tf برای تمام اشیا
- geometry validation reason codes
- Entry/SL/TP محاسباتی و مقادیر رسم‌شده
- PNG اصلی و مقایسه تصویری قبل/بعد
- زمان eventهای Approach/Touch/Confirm/Result
- logهای مرتبط و هر warning/error

### ماتریس تست
1. هر Setup به‌صورت مستقل: PINWALL، PINWALL QUALITY، ALBROX، TLBREAK، TECHCLASSIC.
2. Spot و Perpetual جداگانه؛ هرگز نتیجه یک بازار را به بازار دیگر تعمیم نده.
3. تایم‌فریم‌های کوتاه، متوسط و بلند؛ از جمله 1D/3D/Weekly برای Spot.
4. Pattern families: wedge صعودی/نزولی، triangle صعودی/نزولی/متقارن، channel صعودی/نزولی/خنثی، flag صعودی/نزولی، trendline.
5. حداقل ۳ نمونه واقعی مستقل برای هر معیار کلیدی geometry/position tool؛ موارد مثبت و منفی.
6. candle spans: 40، 70، 90، 100، 110، 120، 250، 300.
7. owner_tf: تست منفی برای رد هر شیء متعلق به TF دیگر.
8. chart visual regression: لوگو، واترمارک، امضا، grid، حجم، فونت، ابعاد و رنگ‌ها.
9. message regression: exact text/template، image-first، signal_id، reply chain، تعداد TP و idempotency؛ بدون ارسال به کانال واقعی.
10. dependency/build test در venv تمیز.

### دستورات پایه تست محیط Python
از داخل repo و فقط در venv ایزوله:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip check
python -m pip show six mplfinance matplotlib numpy pandas
```

در گزارش 2026-11-10 ثبت شده بود:
- `six==1.17.0` و `six.moves.zip` سالم
- `mplfinance==0.12.10b0`
- `matplotlib==3.10.9`
- `numpy==2.5.4` و `pandas==2.3.3`
- `pip check`: `No broken requirements found.`
- `requirements.txt` در commit آزمایش‌شده `six>=1.16,<2` داشته است.

این موارد فقط وضعیت همان commit و همان محیط‌اند؛ دوباره در commit مبنا اجرا کن. رفع crash تاریخی `six` را بدون بررسی مجدد علت/نسخه، تغییر نده.

---

## 11. Railway، هزینه و جداسازی Sandbox

### قفل Production
- Production scanner طبق وضعیت قبلی باید روشن بماند؛ WebApp طبق تصمیم قبلی خاموش بماند.
- به Production service، متغیرها، database، Telegram و Gemini دست نزن.
- Production را برای تست صدا نزن.
- SHA و وضعیت فعلی Production را فقط با روش read-only و دسترسی مجاز بررسی کن؛ اطلاعات قدیمی را current فرض نکن.
- هیچ secret value را در log، گزارش، screenshot یا چت چاپ نکن؛ فقط نام متغیر و وضعیت موجود/ناموجود یا MATCH/MISMATCH/UNUSED/UNKNOWN را ثبت کن.

### Sandbox واقعی
- Sandbox باید از Production کاملاً جدا باشد.
- `DATABASE_URL`، `TELEGRAM_TOKEN` و `GEMINI_API_KEY` در Sandbox نباید به credentialهای Production اشاره کنند.
- در handoff قبلی درخواست شده بود این متغیرها در Sandbox خالی/غیرفعال باشند؛ وضعیت فعلی را فقط read-only بررسی کن و بدون اجازه تغییر نده.
- Sandbox نباید پیام واقعی Telegram بفرستد، دیتابیس Production را بخواند/بنویسد یا Gemini Production را مصرف کند.
- اگر محیط ایزوله واقعی در دسترس نیست، قبل از هر اجرای کد وابسته به سرویس خارجی متوقف شو و blocker را گزارش کن.

### کاهش مصرف Railway
هدف مرجع هزینه عادی: حدود **۱۵ سنت در ۲۴ ساعت**؛ مصرف بالاتر باید با داده بررسی شود، نه حدس.
بررسی کن:
- render تکراری یک چارت برای چند کانال
- fetchهای OHLCV تکراری و cache miss غیرضروری
- full scan / monitor cadence و overlap
- worker/thread/replica اضافه
- background loops، retry storm، healthcheck و restart loop
- persistence یا DB writes غیرضروری
- WebApp/endpointهایی که برخلاف تصمیم قبلی فعال شده‌اند
- دانلود/محاسبه مجدد داده و PNG در هر مقصد
- logging حجیم یا تکراری

هر chart render باید در هر stage یک بار تولید و reuse شود. هر بهینه‌سازی باید خروجی signal/chart/message را عیناً حفظ کند.

### Railway env audit
برای هر env مؤثر این ستون‌ها را تکمیل کن:
`name | source default | parser | runtime value (non-secret) | scope | consumer | market | setup | timeframe | effect | status`

status فقط یکی از این‌ها:
- `MATCH`
- `MISMATCH`
- `UNUSED`
- `UNKNOWN`

خانواده‌های اولویت‌دار:
- `VIVA_LATE_ENTRY_VETO`
- `VIVA_STALE_CONFIRM_BARS`
- `VIVA_FRAME_MAX_AGE_MULT`
- `VIVA_LIVECLOSE_MAX_PCT`
- `VIVA_CONFIRM_LIVE_TOL_PCT`
- `VIVA_SPOT_CANDLE_MIN`
- `VIVA_SETUP_CANDLE_MIN`
- `VIVA_SETUP_CANDLE_MAX`
- `VIVA_CANDLE_MIN`
- `VIVA_PREBREAK_*`
- `MONITOR_MINUTES`
- `FULL_SCAN_MINUTES`
- `MAX_SIGNALS_PER_SYMBOL_TRIGGER`
- `SKIP_DEAD_GATE_CANDIDATES`
- `PORTFOLIO_GUARD_ENABLED`
- `TIER_GUARD_ENABLED`
- `PINVAL_ENABLED`
- `ALBROX_ENABLED`
- `TECHCLASSIC_ENABLED`
- `TLBREAK_ENABLED`

متغیر ناشناخته یا ظاهراً بدون مصرف را حذف یا تغییر نده؛ ابتدا call-site و اثر runtime را بررسی و سپس از مالک سؤال کن.

---

## 12. وضعیت دسترسی و صداقت گزارش

در handoff قبلی ثبت شده بود:
- GitHub API access قابل مشاهده بوده، اما `git clone` در runtime قبلی به دلیل DNS ناموفق شده بود.
- Railway Sandbox / CHAT_SANDBOX در آن workspace در دسترس نبوده است.
- بنابراین در آن مرحله clone واقعی، اجرای تست واقعی یا regression در آن محیط انجام نشده بود.
- هیچ فایل repo، commit remote، push یا Production change در آن مرحله ثبت نشده بود.

این محدودیت‌ها ممکن است در ایجنت جدید رفع شده باشند؛ **دوباره بررسی کن**. اگر دسترسی جدید کار می‌کند، شواهد واقعی ارائه بده. اگر کار نمی‌کند، صریحاً Blocked اعلام کن. هرگز اجرای تست یا clone را جعل نکن.

---

## 13. موارد نیازمند تأیید مالک — خودسرانه تصمیم نگیر

1. برای هر Setup، confirmation دقیق در اولین touch به‌صورت intrabar است یا close/retest؟ ابتدا رفتار موجود را trace کن؛ بعد فقط موارد مبهم را سؤال کن.
2. آیا MTF مجاز است Trigger TF اولیه را عوض کند یا فقط برای مقایسه/انتخاب پیش از freeze استفاده شود؟ تا تعیین تکلیف، lifecycle موجود را حفظ کن.
3. قانون طول solid line و projection پس از Live به علت تعارض مستندات هنوز نهایی نیست.
4. هر تغییری در entry/SL/TP، risk، TP count، money management، zone gate یا signal cadence نیازمند تأیید مالک است.
5. هر تغییر در چارت، لوگو، واترمارک، Telegram template، ID، reply chain یا channel نیازمند تأیید صریح است.

---

## 14. قالب گزارش نهایی اجباری

گزارش نهایی باید این بخش‌ها را داشته باشد:

1. **Identity:** repo، branch، Production SHA فعلی (read-only)، base SHA تست، commit SHA.
2. **Access:** GitHub/Railway/Sandbox دسترسی داشت یا نه؛ چه چیزی واقعاً اجرا شد.
3. **Baseline:** تست‌ها، PNGها، logها، dataset hashes و مشکلات قبل از تغییر.
4. **Findings:** هر مشکل با severity، فایل/تابع/line، root cause و evidence.
5. **Changes:** فهرست فایل‌ها و تغییرات دقیق، دلیل و ریسک.
6. **Tests:** ماتریس کامل PASS/FAIL/BLOCKED؛ تعداد نمونه و دلیل هر شکست.
7. **Visual regression:** قبل/بعد با PNGهای قابل مشاهده و تأیید حفظ هویت بصری.
8. **Setup isolation:** نتیجه جداگانه هر پنج Setup و Spot/Perpetual.
9. **MTF ownership:** شواهد `owner_tf == chart_tf` برای تمام اشیای رسم‌شده.
10. **Telegram regression:** مقایسه دقیق متن/ID/reply chain، بدون ارسال واقعی.
11. **Railway cost:** مصرف قبل/بعد در بازه زمانی هم‌طول، همراه evidence؛ ادعای کاهش هزینه بدون داده ممنوع.
12. **Open issues:** موارد حل‌نشده و clarificationهای لازم.
13. **Git:** diff stat، نام branch، commitهای محلی (اگر مجاز و انجام شده)، SHA؛ صریحاً اعلام کن push انجام نشده.
14. **Release readiness:** فقط یکی از `READY FOR OWNER REVIEW`، `BLOCKED` یا `NOT READY`. هرگز `DEPLOYED` ننویس مگر واقعاً با مجوز مالک deploy شده باشد.

### معیار Done
کار فقط وقتی Done است که:
- خطاهای هندسی اثبات‌شده رفع شده باشند؛
- Pattern name و geometry منطبق باشند؛
- خط از بدنه کندل‌ها عبور غیرمجاز نکند؛
- اشیای foreign timeframe روی چارت رسم نشوند؛
- Smart Zoom با spanهای متنوع ثابت شده باشد؛
- ابزار Entry/SL/TP با محاسبات موتور یکسان باشد؛
- تمام قفل‌های بصری و پیام‌ها regression pass داشته باشند؛
- هزینه/تعداد renderها با evidence بررسی شده باشد؛
- گزارش کامل و قابل بازبینی تحویل شده باشد.

**در پایان کار متوقف شو و منتظر تأیید مالک بمان. Push، Merge یا Production Deploy بخشی از این مأموریت نیست.**
