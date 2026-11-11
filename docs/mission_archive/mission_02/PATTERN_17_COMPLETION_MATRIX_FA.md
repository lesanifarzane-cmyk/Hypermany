# ماتریس شواهد مستقل مأموریت ۰۲ — ۱۷ کارت

**هیچ ردیفی PASS پذیرش نهایی نیست.** آزمون‌های محدود هندسی با fixture کنترل‌شده‌اند، نه سیگنال واقعی؛ بازپخش OHLCV هم صرف هم‌نامی است نه Golden. پیش‌فرض قانون پروژه در خطوط نهایی دوضلع: ۳ تماس مستقل هر ضلع، provenance و pivot تأییدشده در همان TF، با بدنه معتبر؛ دو تماس watch است. برای neckline الگوهای پیوتی نباید سه بار تکرار خود شکل را خودسرانه شرط کرد. فایل کارت مأموریت ۰۱ در بسته شواهد، قرارداد و جزئیات هر عضو را دارد؛ جدول زیر نتیجه تازه و نواقص اختصاصی است.

| کارت | شاهد تازه ۰۲ | موارد باز و وضعیت |
|---|---|---|
| RISING_WEDGE | R5 در یکی از پنجره‌های بازپخش detect_patterns نام `WEDGE_RISING` دارد. | خروجی واقعی بودن داده به معنی تأیید تصویر، دو ضلع، سه تماس، شکست و zoom نیست؛ باز. |
| FALLING_WEDGE | طبقه‌بندی دو خط کنترل‌شده PASS؛ در R6 صحیح‌شده `WEDGE_FALLING` مشاهده شد. | باز: مقایسه مختصات Golden، تماس‌ها و lifecycle. |
| ASCENDING_TRIANGLE | طبقه‌بندی fixture PASS؛ R1/R2/R4 در بعضی پنجره‌ها همین برچسب را دارند. | باز: انطباق دستی با تصویر، دو خط و سه تماس مستقل. |
| DESCENDING_TRIANGLE | R1 پنجره ۱۵۰ در مسیر render این نام را برگرداند. | باز: مرجع واقعی نزولی و منفی/شکست مستقل. |
| SYMMETRICAL_TRIANGLE | طبقه‌بندی fixture PASS؛ R5 پنجره ۱۵۰ در render مشاهده شد. | باز: anchor، confirmation و zoom. |
| BULLISH_RECTANGLE | ورودی fixture با ۳ anchor برای هر dict در pair_metrics عدد صفر و `CHANNEL_FLAT` برگرداند؛ در Spot داده R2 پنجره ۱۵۰ `RECTANGLE_BULL`. | شکست fixture به‌تنهایی اثبات اثر تمام runtime نیست؛ انطباق تصویر و پذیرش باز. |
| BEARISH_RECTANGLE | همان مسئله شمارش dict؛ در Spot داده R4 پنجره ۱۰۰ `RECTANGLE_BEAR`. | باز: context، شکست، تماس و انطباق Golden. |
| ASCENDING_CHANNEL | طبقه‌بندی دو خط کنترل‌شده PASS. | باز: ۳+۳ تماس، real Golden و invalidation. |
| DESCENDING_CHANNEL | در چند بازپخش Spot خروجی channel نزولی مشاهده شد. | باز: provenance، صحت viewport و دو ضلع؛ برچسب اثبات نیست. |
| BULL_FLAG | در fixture هدف‌دار probe الگوی مورد انتظار به دست نیامد. | باز: pole واقعی، تفکیک از channel و false-positive. |
| BEAR_FLAG | در fixture هدف‌دار probe خروجی مورد انتظار به دست نیامد. | باز: قطب، جهت و قرارداد مشترک/Spot. |
| BULL_PENNANT | در fixture کنترل‌شده به جای مورد انتظار `FLAG_BEAR` ثبت شد. | باز: fixture/قرارداد باید مستقلاً داوری شوند؛ نتیجه ثابت نمی‌کند کل runtime غلط است. |
| BEAR_PENNANT | در fixture کنترل‌شده `PENNANT_BULL` ثبت شد. | باز: تأیید polarity و fixture مستقل. |
| HEAD_AND_SHOULDERS | کد مشترک `patterns16.detect_pivot_patterns` بازنشسته است، اما مسیر Spot `viva_geometry` جداست. | باز: آزمون مثبت/منفی مستقل و neckline بدون تعمیم سیاست بازنشستگی. |
| INVERSE_HEAD_AND_SHOULDERS | R5 پنجره ۱۵۰ مسیر Spot نام inverse را برگرداند. | باز: بررسی نقاط و تطبیق با مرجع حقیقی مستقل. |
| DOUBLE_TOP | fixture مسیر Spot خروجی DOUBLE_TOP و DOUBLE_BOTTOM؛ detector مشترک خالی. | باز: رفع ambiguity fixture و استقلال H/L، neckline و causal. |
| DOUBLE_BOTTOM | fixture مسیر Spot هر دو جهت را برگرداند؛ detector مشترک خالی. | باز: تمایز مثبت/منفی و مسیرهای رندر/Setup. |

منابع نتیجه جدید: `evidence/audit02_probe_math.json`, `audit02_probe_patterns.json`, `audit02_real_replay.json`, `audit02_pepe_normalized.json`, `pytest_geometry_targeted.log`. فهرست فوق پوشش ۱۷ اسم است، **نه پوشش کامل شاخه‌ها** و نه گواه موفقیت هر کارت.
