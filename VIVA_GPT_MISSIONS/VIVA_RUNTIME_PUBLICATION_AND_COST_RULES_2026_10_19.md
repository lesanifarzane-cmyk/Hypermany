# قانون اجرایی VIVA — انتشار شبانه، هندسهٔ PINVAL و کنترل مصرف

**تصمیم کاربر:** 2026-10-19  
**منطقهٔ زمانی قطعی:** `Asia/Tehran`  
**دامنه:** Futures setupها، Spot، چرخهٔ Telegram، Supabase و Railway

## 1) قانون قطعی ساعت ۲۲ تا ۱۲

1. بازه از ساعت `22:00` (شامل) تا `12:00` روز بعد (غیرشامل)، به وقت `Asia/Tehran` است.
2. در این بازه فقط موقعیت با امتیاز واقعی `10` می‌تواند یکی از مرزهای عمومی زیر را رد کند:
   - هشدار اولیه (`alert`)
   - نزدیک‌شدن/آماده‌سازی (`approach`, `ready`)
   - تأیید ورود (`confirmation`)
   - هشدار موقعیت Spot (`spot_watch`)
3. موقعیت امتیاز ۸ یا ۹ حذف تشخیصی نمی‌شود؛ با وضعیت داخلی `QUALITY_HOLD` نگهداری و مانیتور می‌شود.
4. عبور ساعت از ۱۲ به‌تنهایی مجوز ارسال پیام عقب‌افتاده نیست. موقعیتِ نگه‌داشته‌شده فقط اگر در ارزیابی تازه واقعاً به امتیاز ۱۰ ارتقا یافت، همان سناریو را منتشر می‌کند.
5. تأییدِ امتیاز پایین stage نمی‌شود؛ اگر نسخهٔ قبلی قبلاً `AWAITING_PUBLICATION` ساخته باشد، به `QUALITY_HOLD` منتقل می‌شود و ظرفیت Portfolio/Result را مصرف نمی‌کند.
6. بعد از close معتبرِ کندل، موقعیت امتیاز ۱۰ هیچ تأخیر مصنوعی زمانی ندارد؛ همان مسیر confirmation اجرا می‌شود.
7. پیام‌های مدیریت موقعیتِ از قبل عمومی‌شده—TP، Stop، Closed، ابطال و verdict—در تمام ساعات تحویل داده می‌شوند و مشمول محدودیت شبانه نیستند.
8. یک hold کاملاً خصوصی که هیچ receipt عمومی ندارد، هنگام expiry/ابطال نیز پیام ناگهانی تولید نمی‌کند.
9. اگر انتشار هشدار اولیه شکست بخورد اما confirmation قبلاً در DB stage شده باشد، وضعیت نمایشی `UNPOSTED` حق ندارد recovery را از active monitor حذف کند؛ evidence پایدار `technical_confirmation_complete + persistence_staged/publication_pending` مالک retry است.

## 2) مرز امتیاز عمومی

- کف همیشگی انتشار عمومی `8` است و متغیر محیطی نمی‌تواند آن را پایین بیاورد.
- در بازهٔ شبانه، کف مرزهای «موقعیت جدید» برابر `10` است.
- ارزیابی در `analysis/publication_policy.py` و دوباره در پایین‌ترین مرز Telegram انجام می‌شود؛ بنابراین مسیر جانبی نباید آن را دور بزند.

## 3) هندسهٔ بومی PINVAL

- PINVAL ذاتاً zone-first است. FVG، FLIP، Order Block یا Pivot/Polarity zone می‌تواند هندسهٔ اصلی و معتبر خود setup باشد، حتی اگر trendline یا pattern خطی نداشته باشد.
- zone فقط زمانی قابل انتشار است که همهٔ موارد زیر برقرار باشند:
  - `pin_authorizing_zone` دارای `bottom/top` معتبر و مثبت باشد؛
  - `bias` یکی از `SUPPLY/DEMAND` باشد؛
  - `kind`، `source` و anchor زمانی/اندیسی موجود باشند؛
  - `pin_setup_owned_zones=true` و `pin_zone_locked=true` باشند؛
  - نسخهٔ منطبق در `render_zones` دارای `setup_owned=true` و `pin_authorizing=true` باشد.
- یک zone عمومیِ صرفاً دارای bottom/top کافی نیست.
- وجود geometry با owner خارجی (برای نمونه ALBROX تحت عنوان PINVAL) همچنان veto قطعی است.
- این اصلاح renderer fallback یا خط ساختگی اضافه نمی‌کند؛ فقط هندسهٔ detector-owned خود PINVAL را به‌عنوان first-class geometry می‌پذیرد.

## 4) قانون هزینه بدون افت تشخیص

1. cadence اسکن، مانیتور ۱۰ثانیه‌ای، detection، close-confirmation، CAS و snapshot immutability تغییر نمی‌کنند.
2. `publication_outbox` schema در boot ساخته می‌شود؛ عملیات enqueue/pending/fail/ack دیگر در hot path دستور `CREATE TABLE/INDEX IF NOT EXISTS` اجرا نمی‌کنند.
3. retry outbox دارای exponential backoff با jitter پایدار است:
   - پایه: ۳۰ ثانیه
   - سقف فاصله: ۳۶۰۰ ثانیه
   - سقف تلاش: ۳۲
4. پس از سقف تلاش، payload حذف نمی‌شود؛ status به `QUARANTINED` می‌رود تا retry storm متوقف و امکان repair/manual replay حفظ شود.
5. successor در انتظار predecessor، failure مستقل محسوب نمی‌شود و attempts آن در هر tick افزایش نمی‌یابد.
6. snapshot روی هر tick اعمال می‌شود اما wall-clock stamp متغیر نمی‌نویسد؛ در نتیجه snapshot صحیح باعث UPDATE کامل payload نمی‌شود.
7. در retry انتشار، `activation_price` از ticker هر ۱۰ ثانیه بازنویسی نمی‌شود؛ evidence همان close تأیید باقی می‌ماند.
8. `signals.signal_id` با unique index محافظت می‌شود تا race دو insert هویت تکراری نسازد.

## 5) مقادیر پیش‌فرض عملیاتی

این قانون بدون نیاز به افزودن variable جدید فعال است:

```text
VIVA_SCORE10_WINDOW_ENABLED=1
VIVA_SCORE10_WINDOW_TZ=Asia/Tehran
VIVA_SCORE10_WINDOW_START_HOUR=22
VIVA_SCORE10_WINDOW_END_HOUR=12
OUTBOX_RETRY_BASE_SECONDS=30
OUTBOX_RETRY_MAX_SECONDS=3600
OUTBOX_RETRY_MAX_ATTEMPTS=32
```

متغیرها escape hatch عملیاتی‌اند؛ مقدار پیش‌فرض داخل کد همان تصمیم قطعی بالاست.

## 6) علت رخداد production که این قانون اصلاح می‌کند

پس از deploy هندسهٔ detector-owned، سه PINVAL تأیید فنی شدند اما در `AWAITING_PUBLICATION` ماندند. هر سه zone بومی و قفل‌شده داشتند، ولی policy فقط pattern خطی را geometry معتبر می‌دانست. نتیجه:

- INJ با score=10 نیز پشت geometry gate متوقف شد؛
- دو NEAR با score=8/9 نیز متوقف شدند، ولی قانون شبانهٔ صریح هنوز در کد وجود نداشت؛
- retry مانیتور payload را با timestamp/activation price متغیر بازنویسی می‌کرد.

اصلاح حاضر سه مسئله را جدا می‌کند: zone بومی معتبر پذیرفته می‌شود، score=10 شبانه مستقل و غیرقابل‌دورزدن اعمال می‌شود، و retry/write storm بدون تغییر detection یا cadence مهار می‌گردد.
