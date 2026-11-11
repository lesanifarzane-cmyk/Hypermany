# برنامه پیش‌عملیاتی بازیابی کنترل‌شده Sandbox

## وضعیت و مرزهای این گزارش

**هیچ Restart، Redeploy، تغییر کد، محیط، منابع، پایگاه داده، Telegram یا Production انجام نشده است.** فعال‌سازی هنوز مجاز نیست. گزارش زیر برنامه پیشنهادی مشروط است، نه ادعای اجرای آن.

آخرین وضعیت‌های ثبت‌شده در بررسی قبلی، نه تأییدشده مجدد در این نوبت:

| محیط | Deployment ID | SHA ثبت‌شده | وضعیت ثبت‌شده و زمان تغییر وضعیت UTC |
|---|---|---|---|
| Production | `06f69f90-207a-4386-8224-27b5b72a67b2` | `6b31e607921a50673d77c3bc3dd6f0d86737a514` | CRASHED، `2026-11-10T16:23:58.601Z` |
| Sandbox | `b31e7821-2077-4f1f-b59e-db84d777f88e` | `c69d6216a8eec66563261e96e99308a7a54285e7` | CRASHED، `2026-11-10T04:12:47.454Z` |

**محدودیت مهم:** در نوبت حاضر اتصال Railway پشتیبانی نشد و credential قبلی در دسترس این نوبت نیست؛ بنابراین وضعیت فعلی، آخرین Deployment، امکان Restart و ادامه دسترسی به لاگ‌های تاریخی مجدداً از Railway تأیید نشده‌اند. پیش از اقدام، دسترسی read-only لازم است. مقادیر و رمزها هرگز در فایل گزارش یا Git ثبت نمی‌شوند.

## شواهد حفظ‌شده و شواهد در معرض انقضا

فایل `crash_archive_20261110.zip` مجموعه کپی‌های گزارش‌های Crash، Support draft، دو Timeline و خلاصه audit لاگ است؛ `SHA256SUMS.txt` در بایگانی صحت کپی‌ها را بررسی می‌کند. دو جدول ۱۱ رخدادی با timestampهای UTC و فاصله‌ها و خلاصه eventهای ساخت و health در گزارش timeline موجودند. خلاصه‌ها بر اساس لاگ‌هایی که قبلاً دریافت شدند تولید شده‌اند: ۱۴۹۷۰ رکورد distinct در Production و ۴۲۷۲۰ در Sandbox. **متن خام و کامل این لاگ‌ها در بایگانی وجود ندارد**؛ فایل audit شامل نمونه‌ها و شمارش است، نه backup کامل stdout/stderr. Runtime eventهای کامل، exit code، signal، termination reason و شناسه تک‌تک executionها نیز در دسترس/آرشیو نبوده‌اند. گزارش‌های موجود بازسازی شواهد خام نیستند.

دریافت مجدد لاگ خام، build/deployment events، مشخصات deployment و metrics وابسته به دسترسی و retention فعلی Railway است و اکنون تأیید نشده است. ممکن است با گذشت زمان یا retention، لاگ، metrics دانه‌ریز، eventها و image منقضی شوند؛ Restart نیز ممکن است لاگ جدید را در همان deployment بیامیزد یا زمینه execution قبلی را دشوارتر تفکیک کند، و Redeploy یک deployment جدید می‌سازد. طبق راهنمای Railway لاگ deployment قبلی بعد از rollback قابل دسترسی است، اما این تضمین نگهداری نامحدود و حفظ همه runtime eventها نیست. در اولین فرصت و پیش از عملیات، با read-only API برای هر دو ID، تاریخچه و لاگ بازه‌های هم‌پوشان با کنترل pagination/سقف، deployment events و metrics در دسترس را مجدداً دریافت، در صورت لزوم از اسرار پاک‌سازی، کمبودها را ثبت و hash کنید. raw logs ممکن است حاوی داده حساس باشند؛ نگهداری امن ضروری است. از Support نیز برای retention و جزئیات host درخواست شود؛ پیش‌نویس موجود ارسال نشده است.

## آیا فعال‌سازی برای تشخیص Crash قبلی ضروری است؟

نه لزوماً. Runtime events، signal، exit code، OOM/cgroup و host logs تاریخی اگر Railway Support هنوز نگه داشته باشد، بدون راه‌اندازی می‌توانند علت قبلی را مشخص کنند. فعال‌سازی فقط شواهد یک **آزمایش جدید** را می‌دهد؛ تکرارنشدن مشکل علت قبلی را رد نمی‌کند و حتی crash مشابه نیز علت مشترک را بدون شواهد تأیید نمی‌کند. مقادیر دقیقه‌ای RAM قبلی جهش کوتاه را رد نمی‌کنند.

## SHA، انتخاب عملیات و ریسک

SHA هدف Sandbox همان `c69d6216a8eec66563261e96e99308a7a54285e7` است. SHA آخر Production متفاوت است اما Git tree هر دو `5db18607c478b8269560b1934e5829518a92d4bb` است؛ فایل‌های نسخه‌شده یکسان‌اند، نه الزاماً image، محیط، داده و dependency نصب‌شده. هیچ فایلی از working tree محلی که تغییرات پذیرفته‌نشده دارد نباید deploy شود.

- **پیشنهاد مشروط کم‌تغییرتر: Restart deployment موجود Sandbox**؛ Railway طبق مستندات image موجود را بدون rebuild مجدداً اجرا می‌کند. این روش در صورت موجود بودن image و ارائه Restart روی همان deployment، در مقایسه با rebuild، متغیرهای ساخت را کمتر تغییر می‌دهد. برای Crash قبلی درمان محسوب نمی‌شود و می‌تواند دوباره Crash کند. فعلاً در دسترس بودن Restart/image تأیید نشده است.
- **Redeploy همان deployment:** deployment جدید با build مجدد از source قبلی می‌سازد. از نظر تئوری همان SHA ممکن است، اما dependency حل‌شده، base image و تنظیمات مؤثر ممکن است فرق کنند؛ source/SHA و configuration مورد استفاده و retention باید پیش از انتخاب تأیید شوند. مستندات درباره تنظیمات تاریخی و اعمال تغییرات env در redeploy بیان‌های متفاوت دارند؛ تفاوت را بدون مشاهده deployment و تأیید Railway فرض نکنید. این کار جایگزین خودکار Restart نیست و نیازمند مجوز جداگانه است.
- **Deployment جدید از branch یا `railway up`:** ممکن است آخرین branch یا working tree تغییرکرده را deploy کند؛ برای تکرار دقیق این حادثه مناسب نیست. Rollback به deployment دیگر نیز image و متغیرهای آن را بازیابی می‌کند و خارج از این طرح است.

### روش دقیق پیشنهادی، فقط پس از تأیید صریح و گذر از پیش‌شرط‌ها

۱. از Railway dashboard پروژه `1721e1bc-dd41-4058-a1f8-75da9248e174`، محیط با ID `d82aac68-a885-45ac-aa78-63eb7fc7c781` و سرویس با ID `dea345cd-1bc5-47df-861c-a0839f28b701` را باز کنید؛ جدیدترین deployment، SHA، image و عملیات موجود و نبود تغییر staged را فقط‌خواندنی تأیید و ثبت کنید. اگر deployment هدف دیگر latest نیست، image موجود نیست، یا رابط هدف را واضح نشان نمی‌دهد، **متوقف شوید**.
۲. ابتدا تضمین عملیاتی عدم نوشتن DB و عدم ارسال Telegram را احراز کنید. کد scanner شامل مسیرهای persistence و کارهای دوره‌ای است؛ صرف نام Sandbox یا وجود متغیرهای dry-run، اثبات بی‌اثر بودن آن‌ها نیست. مسیرهای اجرا، مقاصد DB و Telegram و حالت مؤثر را بدون افشای secrets بررسی کنید. اگر نمی‌توان با تنظیمات موجود و بدون تغییر متغیر/DB تضمین کرد، راه‌اندازی ممنوع است و برای تصمیم جدید به کاربر برگردید. اجرای scanner حتی بدون تغییر دستی تنظیمات ممکن است side effect، هزینه یا تماس خارجی داشته باشد.
۳. آرشیو خام و برنامه ثبت logs/metrics را آماده و اتصال log stream را برقرار کنید. در ردیف deployment دقیق `b31e7821-2077-4f1f-b59e-db84d777f88e`، در منوی سه‌نقطه یا گزینه inline روی CRASHED، **Restart** را انتخاب و فقط با تأیید مشخص کاربر اجرا کنید. Production اصلاً انتخاب یا عملیات نمی‌شود. از CLI `railway restart --service ...` بدون اطمینان از محیط linked استفاده نشود: CLI جدیدترین deployment سرویس را هدف می‌گیرد و پرچم environment مستقلی در مستندات restart ندارد.
۴. در policy مشاهده‌شده `ON_FAILURE` با max retries ۱۰ ممکن است Railway خودکار چند تلاش انجام دهد؛ این اثر یک Restart را نمی‌توان یک اجرای منفرد تضمین کرد. برای هر تلاش marker زمانی و instance/log tags ثبت شود. healthcheck شروع و status SUCCESS صرفاً سلامت scanner را ثابت نمی‌کند.

## پایش بعد از تأیید و فعال‌سازی

- ساعت UTC قبل و بعد از درخواست؛ deployment/instance و SHA/image digest در صورت نمایش؛ همه status/eventها و شروع/پایان healthcheck را ثبت کنید. در صورت تغییر شناسه، موارد قدیم و جدید را تفکیک کنید.
- برای deployment دقیق، stream بدون `--since`، `--until` و `--lines` با `railway logs <deployment-id> --deployment --json`؛ برای رفع فاصله اتصال و startup، پس از آغاز بازه‌های تاریخی هم‌پوشان با `--since` و `--until` جداگانه fetch و رکوردها با timestamp و metadata به‌صورت محافظه‌کارانه تطبیق شوند. این گزینه‌ها stream را به fetch تبدیل می‌کنند. بازه‌ها باید از قبل از دستور شروع شوند و محدودیت pagination و retention ثبت شود؛ اگر Railway اولین پیام‌ها را ارائه نکند، پوشش کامل را ادعا نکنید. مراقب رمزها و داده حساس در logs باشید.
- چرخه scanner: از لاگ و کد SHA هدف، نشانه‌های واقعی شروع و اتمام همان cycle و شمارش/زمان آن را شناسایی کنید؛ تا دیدن هر دو با هم نظارت ادامه یابد. اگر logging فاقد نشانگر پایان یا scanner پیش از آن از کار بیفتد، نتیجه «چرخه کامل اثبات نشد» است؛ حد پایان مشاهده را با کاربر توافق کنید، بدون تغییر config و بدون تولید ترافیک آزمایشی اضافی.
- CPU و حافظه: با `railway metrics --service <verified-sandbox-service> --environment <verified-sandbox-environment> --cpu --memory --raw --json --since ... --until ...` در بازه‌های زمانی مکرر داده خام به همراه واحد، resolution و limits قابل مشاهده ثبت شود؛ placeholderها باید از شناسه‌های تأییدشده، مطابق قابلیت نسخه CLI، جایگزین شوند. sampling ممکن است spike کوتاه را جا بیندازد. وضعیت process و PID را فقط اگر ابزار read-only مجاز و در دسترس است (مشاهده محدود process، نه خواندن env یا تغییر filesystem) ثبت کنید؛ PID در یک namespace لزوماً ID runtime Railway نیست. نبود PID را صریح بنویسید.
- Exit code / reason: از event/API قابل مشاهده و جزئیات Railway هنگام termination بازیابی و ذخیره شود؛ لاگ برنامه یا exit ۱ احتمالی را جایگزین داده platform نکنید. اگر پلتفرم آن را نمایش نمی‌دهد، همان لحظه همراه با container execution ID، بازه UTC، image digest و metrics از Support بخواهید؛ بدون instrumentation یا دسترسی host نمی‌توان تضمین کرد که exit code و علت به دست می‌آید.
- تشخیص crash مجدد: تغییر status به CRASHED، termination event یا خروج تأییدشده و تکرار startup را جداگانه ثبت کنید؛ افت health یا سکوت لاگ به تنهایی اثبات termination نیست. اگر crash رخ داد، فوراً بدون restart مجدد، جدیدترین logs کامل در بازه هم‌پوشان، eventها، counters، status، metrics و IDs را ذخیره و checksum بگیرید؛ اتلاف/retention را یادداشت و شواهد را با حادثه قبلی کنار هم قرار دهید. برای تحلیل platform به Support ارجاع شود و منتظر دستور بمانید.

## منابع روش

- https://docs.railway.com/guides/roll-back-bad-deploy — تمایز restart، redeploy و rollback؛ قابلیت منوی crashed.
- https://docs.railway.com/cli/restart — Restart آخرین deployment و استفاده مجدد از image.
- https://docs.railway.com/cli/logs — stream و fetch و هدف‌گیری deployment.
- https://docs.railway.com/cli/metrics — metrics و محدودیت پرچم‌ها.
- https://docs.railway.com/platform/support — درخواست شواهد platform.

**توقف:** برای تکمیل بخش read-only دسترسی Railway لازم است؛ برای هرگونه فعال‌سازی پس از تکمیل پیش‌شرط‌ها تأیید صریح و جداگانه کاربر لازم است.
