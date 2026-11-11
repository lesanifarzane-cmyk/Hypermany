# مشخصات پیشنهادی ریاضی ۱۷ کارت — Mission 03 (غیرپذیرفته / بدون Patch)

**منبع اسامی دقیق:** ماتریس Mission 02، نه نام‌های اختراعی. شرایط زیر طرح قرارداد قابل آزمون است، نه ادعای انطباق پیاده‌سازی فعلی یا عدد نهایی. reference library اصلی همراه تصویرها در `GPT2.zip → GPT 2/input/GPT_complete_20261111T181230Z.zip → archives/pattern_mission_evidence.zip → docs/pattern_reference_library/` است؛ manifest آن برای تک‌تک تصویرها و attribution را بخوان. برای کانال‌ها مرجع تصویری مستقل در کتابخانه قبلی کامل نبوده است. مراجع آموزشی: [TMGM reversal](https://www.tmgm.com/en/academy/trading-academy/reversal-chart-patterns)، [TMGM continuation](https://www.tmgm.com/en/academy/trading-academy/continuation-pattern)، [TMGM triangle](https://www.tmgm.com/en/academy/trading-academy/symmetrical-triangle-chart-pattern)، [TradingView H&S](https://www.tradingview.com/support/solutions/43000653213-chart-pattern-head-and-shoulders/)، [TradingView double top](https://www.tradingview.com/support/solutions/43000653211-chart-pattern-double-top/). منابع آموزشی thresholdهای خود را دارند؛ قانون مالک برای خطوط نهایی ۳ تماس مستقل در هر ضلع است.

## قرارداد مشترک و مقیاس

برای قیمت متناهی مثبت `p`, `y=ln(p)`, شاخص سراسری کندل `i`، دو ضلع `U(i)=a_u*i+b_u`, `L(i)=a_l*i+b_l`, و دامنه معتبر مشترک `[s,e]` تعریف شود. `w(i)=U(i)-L(i)>0`, `Δa=a_u-a_l`, `ρ=w(e)/w(s)`, `κ=(w(s)-w(e))/(e-s)` در واحد log/bar. اگر `a_u≠a_l` آنگاه `i_apex=(b_l-b_u)/(a_u-a_l)`؛ خطوط موازی تقاطع متناهی ندارند. `i_apex` فقط برون‌یابی ریاضی است، نه مدرک برخورد، breakout یا مجوز امتداد solid.

`ε_s`, `ε_parallel`, `ε_w`, `ε_pivot`, `ε_body`, `ε_wick`, حداقل فاصله زمانی `gap_min`, و حداقل ارتفاع `h_min` پارامترهای **تصویب‌نشده** هستند؛ بر حسب log و ATR نرمال‌شده به‌صورت صریح نسخه‌گذاری و کالیبره شوند. ارتفاع ساختار می‌تواند با `w(s)/ATR_log` سنجیده شود؛ `ATR_log` و timestamp/TF تعریف و آزمون شود. هیچ مقدار واحد عددی به صورت مصوبه مالک جعل نشده است. برای دوضلع trendline نهایی `touch_u>=3 && touch_l>=3`، تماس‌های متوالی یک cluster، pivot تأییدشده و از همان market/TF، دامنه قابل مشاهده و عدم crossing مجاز؛ خط دو anchor فقط provisional. رفتار تایید سمت بالا و پایین به‌ترتیب `close_log > U+ε` و `close_log < L-ε` است؛ زمان نهایی/first-touch، false-break بعد از بازگشت، تعدد close، tolerance و invalidation باید به قرارداد جداگانه هر setup واگذار و تأیید شوند. به‌کارگیری `ln` در قرارداد، تبدیل `log10` از طریق `ln(10)*x` لازم دارد؛ هرگز coefficientهای base10 و ln را بدون تبدیل مخلوط نکن.

برای H&S و double، خطوط حرکتی پیوت و neckline متفاوت از دو trendline محصورکننده‌اند؛ اجبار سه touch برای خود neck بدون تصمیم مالک/مرجع اضافه نشده. خطی که نهایی به‌عنوان trendline منتشر می‌شود تابع قانون سه تماس است؛ تفاوت با تعدد سر/شانه یا قله محفوظ است. وضعیت همه ۱۷ مورد زیر حداقل PARTIAL یا DUPLICATE_OR_CONFLICTING است و **هیچ‌کدام IMPLEMENTED_AND_VERIFIED نیستند**.

| # | نام دقیق / شماتیک خلاصه | شرایط اختصاصی بر علاوه قرارداد مشترک | قبل و شکست متعارف؛ نزدیک‌ترین افتراق | وضعیت فعلی |
|---|---|---|---|---|
| 1 | RISING_WEDGE `/ /` همگرا | `a_l>a_u>ε_s`, `0<ρ<1`, `κ>0`, apex معتبر | می‌تواند پس از روند صعودی reversal یا روند نزولی continuation باشد؛ close زیر L. فرق Ascending Channel: نسبت عرض در کانال نزدیک ثابت و سرعت‌ها نزدیک‌اند. | PARTIAL |
| 2 | FALLING_WEDGE `\\ \\` همگرا | `a_u<a_l<-ε_s`, `0<ρ<1` | معمولاً close بالای U؛ کانال نزولی باید عرض نسبتاً ثابت و خطوط تقریباً موازی داشته باشد. | PARTIAL |
| 3 | ASCENDING_TRIANGLE `— /` | `|a_u|≤ε_s`, `a_l>ε_s`, `ρ<1` | اغلب ادامه صعود؛ close بالای U؛ با rising wedge هر دو ضلع صعودی‌اند. | PARTIAL |
| 4 | DESCENDING_TRIANGLE `\\ —` | `a_u<-ε_s`, `|a_l|≤ε_s`, `ρ<1` | اغلب ادامه نزول؛ close زیر L؛ کف falling wedge نزولی است نه افقی. | PARTIAL |
| 5 | SYMMETRICAL_TRIANGLE `\\ /` | `a_u<-ε_s`, `a_l>ε_s`, `ρ<1` | روند قبلی و breakout هر سو؛ pennant نیازمند pole واقعی و فشردگی/دوره مستقل است. | PARTIAL |
| 6 | BULLISH_RECTANGLE `— —` | `|a_u|,|a_l|≤ε_s`, `ρ≈1`; دو ضلع جدا، context صعودی | روند صعودی قبل؛ close بالای U؛ با channel کج تفاوت شیب. direction از context، نه صرف اسم. | PARTIAL |
| 7 | BEARISH_RECTANGLE `— —` | همان هندسه ۶ با context نزولی مستقل | close زیر L؛ با ۶ صرفاً در روند/شکست متفاوت است، نه هندسه ساخته‌شده. | PARTIAL |
| 8 | ASCENDING_CHANNEL `/ /` موازی | `a_u,a_l>ε_s`, `|Δa|≤ε_parallel`, `|ρ-1|≤ε_w` | شکست هر ضلع حسب lifecycle؛ wedge با کوچک‌شدن مستمر عرض افتراق دارد. | PARTIAL |
| 9 | DESCENDING_CHANNEL `\\ \\` موازی | `a_u,a_l<-ε_s`, `|Δa|≤ε_parallel`, `|ρ-1|≤ε_w` | شکست هر سو؛ با falling wedge افتراق نرخ همگرایی. | PARTIAL |
| 10 | BULL_FLAG `↑ pole + \\ \\` | pole صعودی واقعی با displacement و زمان ثبت‌شده، pause کوتاه و دو ضلع نزدیک موازی با شیب خلاف pole یا محدوده افقی | close بالای U؛ کانال تصادفی فاقد pole یا بدون فاصله ساختار است. | PARTIAL |
| 11 | BEAR_FLAG `↓ pole + / /` | pole نزولی، pause کوتاه/فشرده با دو ضلع نزدیک موازی خلاف pole یا افقی | close زیر L؛ channel بدون pole نام flag نگیرد. | PARTIAL |
| 12 | BULL_PENNANT `↑ pole + \\ /` | pole صعودی واقعی و consolidation همگرا (`ρ<1`)، مدت و نسبت height/pole نسخه‌گذاری‌شده | close بالای U؛ مثلث متقارن بدون pole، pennant نیست. | PARTIAL |
| 13 | BEAR_PENNANT `↓ pole + \\ /` | pole نزولی واقعی و consolidation همگرا؛ شروط مثل ۱۲ با جهت برعکس | close زیر L؛ pole و فشردگی باید مستقل تست شوند. | PARTIAL |
| 14 | HEAD_AND_SHOULDERS `H L H L H` | `head>shoulders`، دو shoulder تقریباً هم‌تراز؛ neckline از دو low میانی؛ pivot و chronology واقعی | روند قبلی صعود، close زیر neckline؛ از Double Top با سه peak و head بالاتر افتراق دارد. | DUPLICATE_OR_CONFLICTING |
| 15 | INVERSE_HEAD_AND_SHOULDERS `L H L H L` | `head<shoulders` و neck از highهای میانی | روند قبلی نزول، close بالای neckline؛ مثل ۱۴ اما معکوس. | DUPLICATE_OR_CONFLICTING |
| 16 | DOUBLE_TOP `H L H` | دو high نزدیک در log به تلورانس pivot، low میانی و neckline مستقل؛ حداقل فاصله زمانی | روند قبلی صعود، close زیر neck؛ با H&S سه قله متفاوت است. | DUPLICATE_OR_CONFLICTING |
| 17 | DOUBLE_BOTTOM `L H L` | دو low نزدیک و high میانی و neckline؛ min gap | روند قبلی نزول، close بالای neck؛ با شکل معکوس سه‌پیوتی افتراق دارد. | DUPLICATE_OR_CONFLICTING |

`DUPLICATE_OR_CONFLICTING` در ۱۴–۱۷ به اختلاف مشاهده‌شده بین common detector بازنشسته و مسیر جداگانه `viva_geometry.detect_pivot_patterns` اشاره دارد، نه اثبات صدور متناقض در تمام Production.

## Fixture مثبت/منفی: وضعیت انجام

اجرای ۰۳ فقط یک fixture زوج `FALLING_WEDGE / DESCENDING_CHANNEL` را در `evidence/test_m03_isolated.py` با دو ورودی مستقیم `pair_metrics` آزموده و پاس کرده است. این fixture از بازار واقعی نیست و end-to-end OHLCV/pivots/renderer را اثبات نمی‌کند. سایر **۱۶ کارت هنوز fixture مثبت و چند منفی مستقل مأموریت ۰۳ ندارند**؛ فهرست پیشنهادی در جدول فوق است، نه ادعای اجرای تست. تست‌های ۰۲ را به‌عنوان تست ۰۳ ارائه نکن. برای هر کارت ابتدا مشخصات تأییدشده، fixture ثبت‌شده و انتظار دقیق، سپس سنجش path واقعی باید اجرا شود.
