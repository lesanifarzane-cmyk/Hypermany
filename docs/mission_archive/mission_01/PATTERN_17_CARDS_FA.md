# ۱۶ خانواده / ۱۷ خروجی مستقل — کارت‌های حسابرسی

**قرارداد هدف و نه اثبات اجرا:** در الگوهای دوضلع حداقل ۳ تماس مستقل به ازای هر ضلع برای خط نهایی؛ دو تماس فقط provisional؛ حداقل شش تماس در مجموع، لزوماً نه الزام تناوب سخت در داده واقعی. Pivotهای مجاور یک swing نباید تکرار شمرده شوند. Anchorهای معنادار از pivotهای همان TF و در بازه داده، هر خط با slope/intercept، شناسه و تأیید pivot، residual و محدوده؛ بدون price مثبت متناهی شکل معتبر صادر نشود. Wick-touch جدا از عبور جهت‌دار body است. پنجره مشاهده = اشتراک بازه evidence دو خط، projection خارج از آن evidence نیست. شکست بعد از یک close معتبر و پیش از آن حالت شکل‌گیری است؛ invalidation باید با lifecycle و جهت و Setup تطبیق داده شود؛ retest الزام همگانی ثابت نشده. حداقل/تلورانس عددی هیچ مرجع بر تمام بازارها تحمیل نشده است.

**مبنای وضعیت:** PARTIAL یعنی مسیر مرتبط در کد پیدا شده، اما کل قرارداد، همه شاخه‌های Runtime و acceptance اثبات نشده است؛ برای اعضای pivot-only، renderer مشترک بازنشسته ولی موتور Spot دیگری در `analysis/viva_geometry.py:676–795` منطق مستقل دارد. توالی H/L شروع آزاد است مگر عضو با توالی ثابت. پیوت/خط گردن در الگوهای معکوس جداگانه تعریف شده؛ سه تماس برای هر trendline نهایی، به معنی سه بار تکرار سر و شانه نیست.

## RISING_WEDGE — PARTIAL

- **توپولوژی:** 0<a_upper<a_lower؛ عرض log مثبت و کاهنده.
- **Pivot / ترتیب:** H,L,H,L.... نقاط دو ضلع باید مستقل و هر pivot در زمان صحیح تأیید موجود باشد؛ شانه/گردن ساختاری، نه anchor مصنوعی.
- **Anchor و پنجره:** pivotهای همان TF در محدوده مشترک و ثبت timestamp، global index، source و confirmation؛ pivotهای خارج فریم دلیل حذف یا بزرگ‌ترکردن پنجره هستند، نه انتقال به لبه. Residual، prominence و تماسِ خوشه‌بندی‌شده باید ثبت شود.
- **تماس و crossing:** wick نزدیک خط با تلورانس نسبی کالیبره؛ body crossing جهت‌دار، جدا از wick. دو تماس watch؛ در خطوط نهایی سه تماس مستقل بر هر ضلع.
- **تأیید/ابطال:** LOW / بسته‌شدن زیر حمایت؛ پیش از شکست CONFIRMED نیست. شکست مخالف، بازگشت نامعتبر یا خروج از محدوده ساختاری نیازمند lifecycle و تعریف Setup است، نه پیش‌فرض قطعیت.
- **خطای رایج:** اشتباه با CHANNEL_ASCENDING؛ همچنین خط تک‌ضلع، دو swing یک خوشه، anchor خارج پنجره و ادعای pole بدون جابه‌جایی کافی.
- **کد و شاهد:** `WEDGE_RISING`؛ در `pattern_law.pair_metrics:317–427` و `classify_pair:481–700` شاخه وجود دارد؛ `render_kit.detect_patterns:582–1225` و/یا `engine_spot.best_pattern:99–129` مصرف‌کننده هستند. نام تابع به‌تنهایی اثبات پذیرش نهایی نیست.
- **آزمون باقیمانده:** مثبت/منفی مستقل، اسپات/پرپ، pivot provenance و close/invalidation؛ آزمون named-geometry با OHLCV کنترل‌شده، zoom و data-window؛ بدون ابداع آستانه جدید.

## FALLING_WEDGE — PARTIAL

- **توپولوژی:** a_upper<a_lower<0؛ عرض log مثبت و کاهنده.
- **Pivot / ترتیب:** H,L,H,L.... نقاط دو ضلع باید مستقل و هر pivot در زمان صحیح تأیید موجود باشد؛ شانه/گردن ساختاری، نه anchor مصنوعی.
- **Anchor و پنجره:** pivotهای همان TF در محدوده مشترک و ثبت timestamp، global index، source و confirmation؛ pivotهای خارج فریم دلیل حذف یا بزرگ‌ترکردن پنجره هستند، نه انتقال به لبه. Residual، prominence و تماسِ خوشه‌بندی‌شده باید ثبت شود.
- **تماس و crossing:** wick نزدیک خط با تلورانس نسبی کالیبره؛ body crossing جهت‌دار، جدا از wick. دو تماس watch؛ در خطوط نهایی سه تماس مستقل بر هر ضلع.
- **تأیید/ابطال:** HIGH / بسته‌شدن بالای مقاومت؛ پیش از شکست CONFIRMED نیست. شکست مخالف، بازگشت نامعتبر یا خروج از محدوده ساختاری نیازمند lifecycle و تعریف Setup است، نه پیش‌فرض قطعیت.
- **خطای رایج:** اشتباه با CHANNEL_DESCENDING؛ همچنین خط تک‌ضلع، دو swing یک خوشه، anchor خارج پنجره و ادعای pole بدون جابه‌جایی کافی.
- **کد و شاهد:** `WEDGE_FALLING`؛ در `pattern_law.pair_metrics:317–427` و `classify_pair:481–700` شاخه وجود دارد؛ `render_kit.detect_patterns:582–1225` و/یا `engine_spot.best_pattern:99–129` مصرف‌کننده هستند. نام تابع به‌تنهایی اثبات پذیرش نهایی نیست.
- **آزمون باقیمانده:** مثبت/منفی مستقل، اسپات/پرپ، pivot provenance و close/invalidation؛ آزمون named-geometry با OHLCV کنترل‌شده، zoom و data-window؛ بدون ابداع آستانه جدید.

## ASCENDING_TRIANGLE — PARTIAL

- **توپولوژی:** upper تقریباً افقی؛ lower صعودی؛ higher lows.
- **Pivot / ترتیب:** H,L,H,L.... نقاط دو ضلع باید مستقل و هر pivot در زمان صحیح تأیید موجود باشد؛ شانه/گردن ساختاری، نه anchor مصنوعی.
- **Anchor و پنجره:** pivotهای همان TF در محدوده مشترک و ثبت timestamp، global index، source و confirmation؛ pivotهای خارج فریم دلیل حذف یا بزرگ‌ترکردن پنجره هستند، نه انتقال به لبه. Residual، prominence و تماسِ خوشه‌بندی‌شده باید ثبت شود.
- **تماس و crossing:** wick نزدیک خط با تلورانس نسبی کالیبره؛ body crossing جهت‌دار، جدا از wick. دو تماس watch؛ در خطوط نهایی سه تماس مستقل بر هر ضلع.
- **تأیید/ابطال:** HIGH / بسته‌شدن بالای مقاومت؛ پیش از شکست CONFIRMED نیست. شکست مخالف، بازگشت نامعتبر یا خروج از محدوده ساختاری نیازمند lifecycle و تعریف Setup است، نه پیش‌فرض قطعیت.
- **خطای رایج:** اشتباه با RISING_WEDGE؛ همچنین خط تک‌ضلع، دو swing یک خوشه، anchor خارج پنجره و ادعای pole بدون جابه‌جایی کافی.
- **کد و شاهد:** `TRIANGLE_ASCENDING`؛ در `pattern_law.pair_metrics:317–427` و `classify_pair:481–700` شاخه وجود دارد؛ `render_kit.detect_patterns:582–1225` و/یا `engine_spot.best_pattern:99–129` مصرف‌کننده هستند. نام تابع به‌تنهایی اثبات پذیرش نهایی نیست.
- **آزمون باقیمانده:** مثبت/منفی مستقل، اسپات/پرپ، pivot provenance و close/invalidation؛ آزمون named-geometry با OHLCV کنترل‌شده، zoom و data-window؛ بدون ابداع آستانه جدید.

## DESCENDING_TRIANGLE — PARTIAL

- **توپولوژی:** lower تقریباً افقی؛ upper نزولی؛ lower highs.
- **Pivot / ترتیب:** L,H,L,H.... نقاط دو ضلع باید مستقل و هر pivot در زمان صحیح تأیید موجود باشد؛ شانه/گردن ساختاری، نه anchor مصنوعی.
- **Anchor و پنجره:** pivotهای همان TF در محدوده مشترک و ثبت timestamp، global index، source و confirmation؛ pivotهای خارج فریم دلیل حذف یا بزرگ‌ترکردن پنجره هستند، نه انتقال به لبه. Residual، prominence و تماسِ خوشه‌بندی‌شده باید ثبت شود.
- **تماس و crossing:** wick نزدیک خط با تلورانس نسبی کالیبره؛ body crossing جهت‌دار، جدا از wick. دو تماس watch؛ در خطوط نهایی سه تماس مستقل بر هر ضلع.
- **تأیید/ابطال:** LOW / بسته‌شدن زیر حمایت؛ پیش از شکست CONFIRMED نیست. شکست مخالف، بازگشت نامعتبر یا خروج از محدوده ساختاری نیازمند lifecycle و تعریف Setup است، نه پیش‌فرض قطعیت.
- **خطای رایج:** اشتباه با FALLING_WEDGE؛ همچنین خط تک‌ضلع، دو swing یک خوشه، anchor خارج پنجره و ادعای pole بدون جابه‌جایی کافی.
- **کد و شاهد:** `TRIANGLE_DESCENDING`؛ در `pattern_law.pair_metrics:317–427` و `classify_pair:481–700` شاخه وجود دارد؛ `render_kit.detect_patterns:582–1225` و/یا `engine_spot.best_pattern:99–129` مصرف‌کننده هستند. نام تابع به‌تنهایی اثبات پذیرش نهایی نیست.
- **آزمون باقیمانده:** مثبت/منفی مستقل، اسپات/پرپ، pivot provenance و close/invalidation؛ آزمون named-geometry با OHLCV کنترل‌شده، zoom و data-window؛ بدون ابداع آستانه جدید.

## SYMMETRICAL_TRIANGLE — PARTIAL

- **توپولوژی:** a_upper<0<a_lower؛ عرض کاهنده.
- **Pivot / ترتیب:** H,L,H,L.... نقاط دو ضلع باید مستقل و هر pivot در زمان صحیح تأیید موجود باشد؛ شانه/گردن ساختاری، نه anchor مصنوعی.
- **Anchor و پنجره:** pivotهای همان TF در محدوده مشترک و ثبت timestamp، global index، source و confirmation؛ pivotهای خارج فریم دلیل حذف یا بزرگ‌ترکردن پنجره هستند، نه انتقال به لبه. Residual، prominence و تماسِ خوشه‌بندی‌شده باید ثبت شود.
- **تماس و crossing:** wick نزدیک خط با تلورانس نسبی کالیبره؛ body crossing جهت‌دار، جدا از wick. دو تماس watch؛ در خطوط نهایی سه تماس مستقل بر هر ضلع.
- **تأیید/ابطال:** هر ضلع / close خارج آن؛ جهت از قبل نامعلوم؛ پیش از شکست CONFIRMED نیست. شکست مخالف، بازگشت نامعتبر یا خروج از محدوده ساختاری نیازمند lifecycle و تعریف Setup است، نه پیش‌فرض قطعیت.
- **خطای رایج:** اشتباه با PENNANT بدون pole؛ همچنین خط تک‌ضلع، دو swing یک خوشه، anchor خارج پنجره و ادعای pole بدون جابه‌جایی کافی.
- **کد و شاهد:** `TRIANGLE_SYMMETRICAL`؛ در `pattern_law.pair_metrics:317–427` و `classify_pair:481–700` شاخه وجود دارد؛ `render_kit.detect_patterns:582–1225` و/یا `engine_spot.best_pattern:99–129` مصرف‌کننده هستند. نام تابع به‌تنهایی اثبات پذیرش نهایی نیست.
- **آزمون باقیمانده:** مثبت/منفی مستقل، اسپات/پرپ، pivot provenance و close/invalidation؛ آزمون named-geometry با OHLCV کنترل‌شده، zoom و data-window؛ بدون ابداع آستانه جدید.

## BULLISH_RECTANGLE — PARTIAL

- **توپولوژی:** دو ضلع تقریباً افقی و عرض log ثابت؛ context صعودی.
- **Pivot / ترتیب:** H,L,H,L.... نقاط دو ضلع باید مستقل و هر pivot در زمان صحیح تأیید موجود باشد؛ شانه/گردن ساختاری، نه anchor مصنوعی.
- **Anchor و پنجره:** pivotهای همان TF در محدوده مشترک و ثبت timestamp، global index، source و confirmation؛ pivotهای خارج فریم دلیل حذف یا بزرگ‌ترکردن پنجره هستند، نه انتقال به لبه. Residual، prominence و تماسِ خوشه‌بندی‌شده باید ثبت شود.
- **تماس و crossing:** wick نزدیک خط با تلورانس نسبی کالیبره؛ body crossing جهت‌دار، جدا از wick. دو تماس watch؛ در خطوط نهایی سه تماس مستقل بر هر ضلع.
- **تأیید/ابطال:** HIGH / close بالا؛ پیش از شکست CONFIRMED نیست. شکست مخالف، بازگشت نامعتبر یا خروج از محدوده ساختاری نیازمند lifecycle و تعریف Setup است، نه پیش‌فرض قطعیت.
- **خطای رایج:** اشتباه با BEARISH_RECTANGLE و افقی؛ همچنین خط تک‌ضلع، دو swing یک خوشه، anchor خارج پنجره و ادعای pole بدون جابه‌جایی کافی.
- **کد و شاهد:** `RECTANGLE / CHANNEL_FLAT`؛ در `pattern_law.pair_metrics:317–427` و `classify_pair:481–700` شاخه وجود دارد؛ `render_kit.detect_patterns:582–1225` و/یا `engine_spot.best_pattern:99–129` مصرف‌کننده هستند. نام تابع به‌تنهایی اثبات پذیرش نهایی نیست. `pair_metrics:397–398` برای dictها نقاط را با getattr می‌خواند؛ تست مستقل با ۳+۳ anchor، `CHANNEL_FLAT` به جای `RECTANGLE` داد؛ نوع bullish/bearish در این شاخه به تنهایی مستقل اثبات نشده.
- **آزمون باقیمانده:** مثبت/منفی مستقل، اسپات/پرپ، pivot provenance و close/invalidation؛ آزمون named-geometry با OHLCV کنترل‌شده، zoom و data-window؛ بدون ابداع آستانه جدید.

## BEARISH_RECTANGLE — PARTIAL

- **توپولوژی:** دو ضلع تقریباً افقی و عرض log ثابت؛ context نزولی.
- **Pivot / ترتیب:** L,H,L,H.... نقاط دو ضلع باید مستقل و هر pivot در زمان صحیح تأیید موجود باشد؛ شانه/گردن ساختاری، نه anchor مصنوعی.
- **Anchor و پنجره:** pivotهای همان TF در محدوده مشترک و ثبت timestamp، global index، source و confirmation؛ pivotهای خارج فریم دلیل حذف یا بزرگ‌ترکردن پنجره هستند، نه انتقال به لبه. Residual، prominence و تماسِ خوشه‌بندی‌شده باید ثبت شود.
- **تماس و crossing:** wick نزدیک خط با تلورانس نسبی کالیبره؛ body crossing جهت‌دار، جدا از wick. دو تماس watch؛ در خطوط نهایی سه تماس مستقل بر هر ضلع.
- **تأیید/ابطال:** LOW / close پایین؛ پیش از شکست CONFIRMED نیست. شکست مخالف، بازگشت نامعتبر یا خروج از محدوده ساختاری نیازمند lifecycle و تعریف Setup است، نه پیش‌فرض قطعیت.
- **خطای رایج:** اشتباه با BULLISH_RECTANGLE و افقی؛ همچنین خط تک‌ضلع، دو swing یک خوشه، anchor خارج پنجره و ادعای pole بدون جابه‌جایی کافی.
- **کد و شاهد:** `RECTANGLE / CHANNEL_FLAT`؛ در `pattern_law.pair_metrics:317–427` و `classify_pair:481–700` شاخه وجود دارد؛ `render_kit.detect_patterns:582–1225` و/یا `engine_spot.best_pattern:99–129` مصرف‌کننده هستند. نام تابع به‌تنهایی اثبات پذیرش نهایی نیست. `pair_metrics:397–398` برای dictها نقاط را با getattr می‌خواند؛ تست مستقل با ۳+۳ anchor، `CHANNEL_FLAT` به جای `RECTANGLE` داد؛ نوع bullish/bearish در این شاخه به تنهایی مستقل اثبات نشده.
- **آزمون باقیمانده:** مثبت/منفی مستقل، اسپات/پرپ، pivot provenance و close/invalidation؛ آزمون named-geometry با OHLCV کنترل‌شده، zoom و data-window؛ بدون ابداع آستانه جدید.

## ASCENDING_CHANNEL — PARTIAL

- **توپولوژی:** هر دو شیب مثبت؛ موازی در تلورانس کالیبره.
- **Pivot / ترتیب:** H,L,H,L.... نقاط دو ضلع باید مستقل و هر pivot در زمان صحیح تأیید موجود باشد؛ شانه/گردن ساختاری، نه anchor مصنوعی.
- **Anchor و پنجره:** pivotهای همان TF در محدوده مشترک و ثبت timestamp، global index، source و confirmation؛ pivotهای خارج فریم دلیل حذف یا بزرگ‌ترکردن پنجره هستند، نه انتقال به لبه. Residual، prominence و تماسِ خوشه‌بندی‌شده باید ثبت شود.
- **تماس و crossing:** wick نزدیک خط با تلورانس نسبی کالیبره؛ body crossing جهت‌دار، جدا از wick. دو تماس watch؛ در خطوط نهایی سه تماس مستقل بر هر ضلع.
- **تأیید/ابطال:** هر ضلع، جهت وابسته به close/context؛ پیش از شکست CONFIRMED نیست. شکست مخالف، بازگشت نامعتبر یا خروج از محدوده ساختاری نیازمند lifecycle و تعریف Setup است، نه پیش‌فرض قطعیت.
- **خطای رایج:** اشتباه با RISING_WEDGE؛ همچنین خط تک‌ضلع، دو swing یک خوشه، anchor خارج پنجره و ادعای pole بدون جابه‌جایی کافی.
- **کد و شاهد:** `CHANNEL_ASCENDING`؛ در `pattern_law.pair_metrics:317–427` و `classify_pair:481–700` شاخه وجود دارد؛ `render_kit.detect_patterns:582–1225` و/یا `engine_spot.best_pattern:99–129` مصرف‌کننده هستند. نام تابع به‌تنهایی اثبات پذیرش نهایی نیست.
- **آزمون باقیمانده:** مثبت/منفی مستقل، اسپات/پرپ، pivot provenance و close/invalidation؛ آزمون named-geometry با OHLCV کنترل‌شده، zoom و data-window؛ بدون ابداع آستانه جدید.

## DESCENDING_CHANNEL — PARTIAL

- **توپولوژی:** هر دو شیب منفی؛ موازی در تلورانس کالیبره.
- **Pivot / ترتیب:** H,L,H,L.... نقاط دو ضلع باید مستقل و هر pivot در زمان صحیح تأیید موجود باشد؛ شانه/گردن ساختاری، نه anchor مصنوعی.
- **Anchor و پنجره:** pivotهای همان TF در محدوده مشترک و ثبت timestamp، global index، source و confirmation؛ pivotهای خارج فریم دلیل حذف یا بزرگ‌ترکردن پنجره هستند، نه انتقال به لبه. Residual، prominence و تماسِ خوشه‌بندی‌شده باید ثبت شود.
- **تماس و crossing:** wick نزدیک خط با تلورانس نسبی کالیبره؛ body crossing جهت‌دار، جدا از wick. دو تماس watch؛ در خطوط نهایی سه تماس مستقل بر هر ضلع.
- **تأیید/ابطال:** هر ضلع، جهت وابسته به close/context؛ پیش از شکست CONFIRMED نیست. شکست مخالف، بازگشت نامعتبر یا خروج از محدوده ساختاری نیازمند lifecycle و تعریف Setup است، نه پیش‌فرض قطعیت.
- **خطای رایج:** اشتباه با FALLING_WEDGE؛ همچنین خط تک‌ضلع، دو swing یک خوشه، anchor خارج پنجره و ادعای pole بدون جابه‌جایی کافی.
- **کد و شاهد:** `CHANNEL_DESCENDING`؛ در `pattern_law.pair_metrics:317–427` و `classify_pair:481–700` شاخه وجود دارد؛ `render_kit.detect_patterns:582–1225` و/یا `engine_spot.best_pattern:99–129` مصرف‌کننده هستند. نام تابع به‌تنهایی اثبات پذیرش نهایی نیست.
- **آزمون باقیمانده:** مثبت/منفی مستقل، اسپات/پرپ، pivot provenance و close/invalidation؛ آزمون named-geometry با OHLCV کنترل‌شده، zoom و data-window؛ بدون ابداع آستانه جدید.

## BULL_FLAG — PARTIAL

- **توپولوژی:** pole مثبت قوی؛ کانال کوتاه نزولی تقریباً موازی.
- **Pivot / ترتیب:** pole UP سپس H,L.... نقاط دو ضلع باید مستقل و هر pivot در زمان صحیح تأیید موجود باشد؛ شانه/گردن ساختاری، نه anchor مصنوعی.
- **Anchor و پنجره:** pivotهای همان TF در محدوده مشترک و ثبت timestamp، global index، source و confirmation؛ pivotهای خارج فریم دلیل حذف یا بزرگ‌ترکردن پنجره هستند، نه انتقال به لبه. Residual، prominence و تماسِ خوشه‌بندی‌شده باید ثبت شود.
- **تماس و crossing:** wick نزدیک خط با تلورانس نسبی کالیبره؛ body crossing جهت‌دار، جدا از wick. دو تماس watch؛ در خطوط نهایی سه تماس مستقل بر هر ضلع.
- **تأیید/ابطال:** HIGH / close در جهت pole؛ پیش از شکست CONFIRMED نیست. شکست مخالف، بازگشت نامعتبر یا خروج از محدوده ساختاری نیازمند lifecycle و تعریف Setup است، نه پیش‌فرض قطعیت.
- **خطای رایج:** اشتباه با DESCENDING_CHANNEL بدون pole؛ همچنین خط تک‌ضلع، دو swing یک خوشه، anchor خارج پنجره و ادعای pole بدون جابه‌جایی کافی.
- **کد و شاهد:** `FLAG_BULL`؛ در `pattern_law.pair_metrics:317–427` و `classify_pair:481–700` شاخه وجود دارد؛ `render_kit.detect_patterns:582–1225` و/یا `engine_spot.best_pattern:99–129` مصرف‌کننده هستند. نام تابع به‌تنهایی اثبات پذیرش نهایی نیست. `patterns16.detect_flag_pennant:307–445` شاخه render مستقل با polyfit price-space و pole/width دارد؛ بعد از refit، کنترل دوباره موازی‌بودن/همگرایی و body crossing در همان تابع دیده نمی‌شود.
- **آزمون باقیمانده:** مثبت/منفی مستقل، اسپات/پرپ، pivot provenance و close/invalidation؛ آزمون named-geometry با OHLCV کنترل‌شده، zoom و data-window؛ بدون ابداع آستانه جدید.

## BEAR_FLAG — PARTIAL

- **توپولوژی:** pole منفی قوی؛ کانال کوتاه صعودی تقریباً موازی.
- **Pivot / ترتیب:** pole DOWN سپس L,H.... نقاط دو ضلع باید مستقل و هر pivot در زمان صحیح تأیید موجود باشد؛ شانه/گردن ساختاری، نه anchor مصنوعی.
- **Anchor و پنجره:** pivotهای همان TF در محدوده مشترک و ثبت timestamp، global index، source و confirmation؛ pivotهای خارج فریم دلیل حذف یا بزرگ‌ترکردن پنجره هستند، نه انتقال به لبه. Residual، prominence و تماسِ خوشه‌بندی‌شده باید ثبت شود.
- **تماس و crossing:** wick نزدیک خط با تلورانس نسبی کالیبره؛ body crossing جهت‌دار، جدا از wick. دو تماس watch؛ در خطوط نهایی سه تماس مستقل بر هر ضلع.
- **تأیید/ابطال:** LOW / close در جهت pole؛ پیش از شکست CONFIRMED نیست. شکست مخالف، بازگشت نامعتبر یا خروج از محدوده ساختاری نیازمند lifecycle و تعریف Setup است، نه پیش‌فرض قطعیت.
- **خطای رایج:** اشتباه با ASCENDING_CHANNEL بدون pole؛ همچنین خط تک‌ضلع، دو swing یک خوشه، anchor خارج پنجره و ادعای pole بدون جابه‌جایی کافی.
- **کد و شاهد:** `FLAG_BEAR`؛ در `pattern_law.pair_metrics:317–427` و `classify_pair:481–700` شاخه وجود دارد؛ `render_kit.detect_patterns:582–1225` و/یا `engine_spot.best_pattern:99–129` مصرف‌کننده هستند. نام تابع به‌تنهایی اثبات پذیرش نهایی نیست. `patterns16.detect_flag_pennant:307–445` شاخه render مستقل با polyfit price-space و pole/width دارد؛ بعد از refit، کنترل دوباره موازی‌بودن/همگرایی و body crossing در همان تابع دیده نمی‌شود.
- **آزمون باقیمانده:** مثبت/منفی مستقل، اسپات/پرپ، pivot provenance و close/invalidation؛ آزمون named-geometry با OHLCV کنترل‌شده، zoom و data-window؛ بدون ابداع آستانه جدید.

## BULL_PENNANT — PARTIAL

- **توپولوژی:** pole صعودی؛ تراکم دو ضلع همگرا.
- **Pivot / ترتیب:** pole UP سپس H,L.... نقاط دو ضلع باید مستقل و هر pivot در زمان صحیح تأیید موجود باشد؛ شانه/گردن ساختاری، نه anchor مصنوعی.
- **Anchor و پنجره:** pivotهای همان TF در محدوده مشترک و ثبت timestamp، global index، source و confirmation؛ pivotهای خارج فریم دلیل حذف یا بزرگ‌ترکردن پنجره هستند، نه انتقال به لبه. Residual، prominence و تماسِ خوشه‌بندی‌شده باید ثبت شود.
- **تماس و crossing:** wick نزدیک خط با تلورانس نسبی کالیبره؛ body crossing جهت‌دار، جدا از wick. دو تماس watch؛ در خطوط نهایی سه تماس مستقل بر هر ضلع.
- **تأیید/ابطال:** HIGH / close در جهت pole؛ پیش از شکست CONFIRMED نیست. شکست مخالف، بازگشت نامعتبر یا خروج از محدوده ساختاری نیازمند lifecycle و تعریف Setup است، نه پیش‌فرض قطعیت.
- **خطای رایج:** اشتباه با SYMMETRICAL_TRIANGLE بدون pole؛ همچنین خط تک‌ضلع، دو swing یک خوشه، anchor خارج پنجره و ادعای pole بدون جابه‌جایی کافی.
- **کد و شاهد:** `PENNANT_BULL`؛ در `pattern_law.pair_metrics:317–427` و `classify_pair:481–700` شاخه وجود دارد؛ `render_kit.detect_patterns:582–1225` و/یا `engine_spot.best_pattern:99–129` مصرف‌کننده هستند. نام تابع به‌تنهایی اثبات پذیرش نهایی نیست. `patterns16.detect_flag_pennant:307–445` شاخه render مستقل با polyfit price-space و pole/width دارد؛ بعد از refit، کنترل دوباره موازی‌بودن/همگرایی و body crossing در همان تابع دیده نمی‌شود.
- **آزمون باقیمانده:** مثبت/منفی مستقل، اسپات/پرپ، pivot provenance و close/invalidation؛ آزمون named-geometry با OHLCV کنترل‌شده، zoom و data-window؛ بدون ابداع آستانه جدید.

## BEAR_PENNANT — PARTIAL

- **توپولوژی:** pole نزولی؛ تراکم دو ضلع همگرا.
- **Pivot / ترتیب:** pole DOWN سپس H,L.... نقاط دو ضلع باید مستقل و هر pivot در زمان صحیح تأیید موجود باشد؛ شانه/گردن ساختاری، نه anchor مصنوعی.
- **Anchor و پنجره:** pivotهای همان TF در محدوده مشترک و ثبت timestamp، global index، source و confirmation؛ pivotهای خارج فریم دلیل حذف یا بزرگ‌ترکردن پنجره هستند، نه انتقال به لبه. Residual، prominence و تماسِ خوشه‌بندی‌شده باید ثبت شود.
- **تماس و crossing:** wick نزدیک خط با تلورانس نسبی کالیبره؛ body crossing جهت‌دار، جدا از wick. دو تماس watch؛ در خطوط نهایی سه تماس مستقل بر هر ضلع.
- **تأیید/ابطال:** LOW / close در جهت pole؛ پیش از شکست CONFIRMED نیست. شکست مخالف، بازگشت نامعتبر یا خروج از محدوده ساختاری نیازمند lifecycle و تعریف Setup است، نه پیش‌فرض قطعیت.
- **خطای رایج:** اشتباه با SYMMETRICAL_TRIANGLE بدون pole؛ همچنین خط تک‌ضلع، دو swing یک خوشه، anchor خارج پنجره و ادعای pole بدون جابه‌جایی کافی.
- **کد و شاهد:** `PENNANT_BEAR`؛ در `pattern_law.pair_metrics:317–427` و `classify_pair:481–700` شاخه وجود دارد؛ `render_kit.detect_patterns:582–1225` و/یا `engine_spot.best_pattern:99–129` مصرف‌کننده هستند. نام تابع به‌تنهایی اثبات پذیرش نهایی نیست. `patterns16.detect_flag_pennant:307–445` شاخه render مستقل با polyfit price-space و pole/width دارد؛ بعد از refit، کنترل دوباره موازی‌بودن/همگرایی و body crossing در همان تابع دیده نمی‌شود.
- **آزمون باقیمانده:** مثبت/منفی مستقل، اسپات/پرپ، pivot provenance و close/invalidation؛ آزمون named-geometry با OHLCV کنترل‌شده، zoom و data-window؛ بدون ابداع آستانه جدید.

## HEAD_AND_SHOULDERS — PARTIAL

- **توپولوژی:** گردن از L1,L2؛ دو شانه تقریباً هم‌سطح.
- **Pivot / ترتیب:** H1,L1,H2,L2,H3؛ H2 بالاتر. نقاط دو ضلع باید مستقل و هر pivot در زمان صحیح تأیید موجود باشد؛ شانه/گردن ساختاری، نه anchor مصنوعی.
- **Anchor و پنجره:** pivotهای همان TF در محدوده مشترک و ثبت timestamp، global index، source و confirmation؛ pivotهای خارج فریم دلیل حذف یا بزرگ‌ترکردن پنجره هستند، نه انتقال به لبه. Residual، prominence و تماسِ خوشه‌بندی‌شده باید ثبت شود.
- **تماس و crossing:** wick نزدیک خط با تلورانس نسبی کالیبره؛ body crossing جهت‌دار، جدا از wick. دو تماس watch؛ در خطوط نهایی سه تماس مستقل بر هر ضلع.
- **تأیید/ابطال:** close زیر neckline؛ پیش از شکست CONFIRMED نیست. شکست مخالف، بازگشت نامعتبر یا خروج از محدوده ساختاری نیازمند lifecycle و تعریف Setup است، نه پیش‌فرض قطعیت.
- **خطای رایج:** اشتباه با TRIPLE_TOP؛ همچنین خط تک‌ضلع، دو swing یک خوشه، anchor خارج پنجره و ادعای pole بدون جابه‌جایی کافی.
- **کد و شاهد:** `HEAD_SHOULDERS`؛ در `patterns16.detect_pivot_patterns:473–486` این مسیر عمداً `[]` است و `pattern_law.py:177–182` retired می‌نامد؛ مسیر دیگر `viva_geometry.detect_pivot_patterns:676–795` منطق جداگانه دارد و `engine_spot.best_pattern:112–114` آن را فرامی‌خواند. تولید در پیام نهایی/همه consumerها اثبات نشده.
- **آزمون باقیمانده:** مثبت/منفی مستقل، اسپات/پرپ، pivot provenance و close/invalidation؛ آزمون named-geometry با OHLCV کنترل‌شده، zoom و data-window؛ بدون ابداع آستانه جدید.

## INVERSE_HEAD_AND_SHOULDERS — PARTIAL

- **توپولوژی:** گردن از H1,H2؛ دو شانه تقریباً هم‌سطح.
- **Pivot / ترتیب:** L1,H1,L2,H2,L3؛ L2 پایین‌تر. نقاط دو ضلع باید مستقل و هر pivot در زمان صحیح تأیید موجود باشد؛ شانه/گردن ساختاری، نه anchor مصنوعی.
- **Anchor و پنجره:** pivotهای همان TF در محدوده مشترک و ثبت timestamp، global index، source و confirmation؛ pivotهای خارج فریم دلیل حذف یا بزرگ‌ترکردن پنجره هستند، نه انتقال به لبه. Residual، prominence و تماسِ خوشه‌بندی‌شده باید ثبت شود.
- **تماس و crossing:** wick نزدیک خط با تلورانس نسبی کالیبره؛ body crossing جهت‌دار، جدا از wick. دو تماس watch؛ در خطوط نهایی سه تماس مستقل بر هر ضلع.
- **تأیید/ابطال:** close بالای neckline؛ پیش از شکست CONFIRMED نیست. شکست مخالف، بازگشت نامعتبر یا خروج از محدوده ساختاری نیازمند lifecycle و تعریف Setup است، نه پیش‌فرض قطعیت.
- **خطای رایج:** اشتباه با TRIPLE_BOTTOM؛ همچنین خط تک‌ضلع، دو swing یک خوشه، anchor خارج پنجره و ادعای pole بدون جابه‌جایی کافی.
- **کد و شاهد:** `INV_HEAD_SHOULDERS`؛ در `patterns16.detect_pivot_patterns:473–486` این مسیر عمداً `[]` است و `pattern_law.py:177–182` retired می‌نامد؛ مسیر دیگر `viva_geometry.detect_pivot_patterns:676–795` منطق جداگانه دارد و `engine_spot.best_pattern:112–114` آن را فرامی‌خواند. تولید در پیام نهایی/همه consumerها اثبات نشده.
- **آزمون باقیمانده:** مثبت/منفی مستقل، اسپات/پرپ، pivot provenance و close/invalidation؛ آزمون named-geometry با OHLCV کنترل‌شده، zoom و data-window؛ بدون ابداع آستانه جدید.

## DOUBLE_TOP — PARTIAL

- **توپولوژی:** مقاومت دو high و neckline از low میان آن‌ها.
- **Pivot / ترتیب:** H1,L,H2؛ دو H هم‌ناحیه. نقاط دو ضلع باید مستقل و هر pivot در زمان صحیح تأیید موجود باشد؛ شانه/گردن ساختاری، نه anchor مصنوعی.
- **Anchor و پنجره:** pivotهای همان TF در محدوده مشترک و ثبت timestamp، global index، source و confirmation؛ pivotهای خارج فریم دلیل حذف یا بزرگ‌ترکردن پنجره هستند، نه انتقال به لبه. Residual، prominence و تماسِ خوشه‌بندی‌شده باید ثبت شود.
- **تماس و crossing:** wick نزدیک خط با تلورانس نسبی کالیبره؛ body crossing جهت‌دار، جدا از wick. دو تماس watch؛ در خطوط نهایی سه تماس مستقل بر هر ضلع.
- **تأیید/ابطال:** close زیر low؛ پیش از شکست CONFIRMED نیست. شکست مخالف، بازگشت نامعتبر یا خروج از محدوده ساختاری نیازمند lifecycle و تعریف Setup است، نه پیش‌فرض قطعیت.
- **خطای رایج:** اشتباه با دو high تصادفی یا TRIPLE_TOP؛ همچنین خط تک‌ضلع، دو swing یک خوشه، anchor خارج پنجره و ادعای pole بدون جابه‌جایی کافی.
- **کد و شاهد:** `DOUBLE_TOP`؛ در `patterns16.detect_pivot_patterns:473–486` این مسیر عمداً `[]` است و `pattern_law.py:177–182` retired می‌نامد؛ مسیر دیگر `viva_geometry.detect_pivot_patterns:676–795` منطق جداگانه دارد و `engine_spot.best_pattern:112–114` آن را فرامی‌خواند. تولید در پیام نهایی/همه consumerها اثبات نشده.
- **آزمون باقیمانده:** مثبت/منفی مستقل، اسپات/پرپ، pivot provenance و close/invalidation؛ آزمون named-geometry با OHLCV کنترل‌شده، zoom و data-window؛ بدون ابداع آستانه جدید.

## DOUBLE_BOTTOM — PARTIAL

- **توپولوژی:** حمایت دو low و neckline از high میان آن‌ها.
- **Pivot / ترتیب:** L1,H,L2؛ دو L هم‌ناحیه. نقاط دو ضلع باید مستقل و هر pivot در زمان صحیح تأیید موجود باشد؛ شانه/گردن ساختاری، نه anchor مصنوعی.
- **Anchor و پنجره:** pivotهای همان TF در محدوده مشترک و ثبت timestamp، global index، source و confirmation؛ pivotهای خارج فریم دلیل حذف یا بزرگ‌ترکردن پنجره هستند، نه انتقال به لبه. Residual، prominence و تماسِ خوشه‌بندی‌شده باید ثبت شود.
- **تماس و crossing:** wick نزدیک خط با تلورانس نسبی کالیبره؛ body crossing جهت‌دار، جدا از wick. دو تماس watch؛ در خطوط نهایی سه تماس مستقل بر هر ضلع.
- **تأیید/ابطال:** close بالای high؛ پیش از شکست CONFIRMED نیست. شکست مخالف، بازگشت نامعتبر یا خروج از محدوده ساختاری نیازمند lifecycle و تعریف Setup است، نه پیش‌فرض قطعیت.
- **خطای رایج:** اشتباه با دو low تصادفی یا TRIPLE_BOTTOM؛ همچنین خط تک‌ضلع، دو swing یک خوشه، anchor خارج پنجره و ادعای pole بدون جابه‌جایی کافی.
- **کد و شاهد:** `DOUBLE_BOTTOM`؛ در `patterns16.detect_pivot_patterns:473–486` این مسیر عمداً `[]` است و `pattern_law.py:177–182` retired می‌نامد؛ مسیر دیگر `viva_geometry.detect_pivot_patterns:676–795` منطق جداگانه دارد و `engine_spot.best_pattern:112–114` آن را فرامی‌خواند. تولید در پیام نهایی/همه consumerها اثبات نشده.
- **آزمون باقیمانده:** مثبت/منفی مستقل، اسپات/پرپ، pivot provenance و close/invalidation؛ آزمون named-geometry با OHLCV کنترل‌شده، zoom و data-window؛ بدون ابداع آستانه جدید.

