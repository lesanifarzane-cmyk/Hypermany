# گزارش مستقل بررسی Crash — ۱۰ نوامبر ۲۰۲۶

## جمع‌بندی
**علت قطعی Production و Sandbox اثبات نشده است.** بازخوانی read-only در `2026-11-10 21:45 UTC` نشان داد آخرین deployment هر دو هنوز CRASHED و stopped است، diagnosis هر دو null و هر کدام فقط یک instance CRASHED در activeDeployments دارند. پیکربندی read-only هر دو `ON_FAILURE` با حداکثر ۱۰ retry و یک replica است؛ این صرفاً policy است، نه خود علت یا تعداد تأییدشده retryهای پلتفرم.

| مورد | Production | Sandbox |
|---|---|---|
| Deployment | `06f69f90-207a-4386-8224-27b5b72a67b2` | `b31e7821-2077-4f1f-b59e-db84d777f88e` |
| statusUpdatedAt UTC | `2026-11-10T16:23:58.601Z` | `2026-11-10T04:12:47.454Z` |
| پیام آغاز `Viva combined service listening` در بازه deployment | ۱۱ مورد | ۱۱ مورد |
| نخستین پیام آغاز UTC | `2026-11-09T23:20:42.176Z` | `2026-11-09T23:14:57.680Z` |
| آخرین پیام آغاز UTC | `2026-11-10T15:41:12.062Z` | `2026-11-10T04:06:30.002Z` |
| diagnosis | null | null |
| شاهد exit code، signal و termination reason | در API/لاگ بازیابی‌شده وجود نداشت | در API/لاگ بازیابی‌شده وجود نداشت |

## روش و درجه اطمینان

- **اثبات‌شده:** جست‌وجوی لاگ Deployment از شروع تا پس از توقف، با برش یک‌ساعته برای Production و ده‌دقیقه‌ای برای Sandbox، ۱۴۹۸۲ و ۴۲۷۲۰ رکورد بازگرداند؛ هیچ بازه‌ای به سقف ۵۰۰۰ رکورد نرسید. فایل `crash_boot_timeline.json` زمان پیام‌های startup را بدون متن محرمانه ثبت می‌کند. تعداد ۱۱ پیام startup یک نتیجه مستقیم داده است. در کد `combined_service.py:77-92` این پیام در مسیر `main()` و قبل از `serve()` چاپ می‌شود؛ بنابراین شواهد قوی از فراخوانی مکرر startup وجود دارد، هرچند لاگ به تنهایی دلیل هر توقف، شناسه process یا تعداد دقیق restart پلتفرم را اثبات نمی‌کند.
- **اثبات‌شده:** healthcheck اولیه هر دو deployment در ۹ نوامبر تکمیل شده، پس توقف ثبت‌شده ساعت‌ها پس از startup اولیه بوده است. این امر خطای بعدی برنامه/پلتفرم را رد نمی‌کند.
- **اثبات‌شده:** لاگ بازیابی‌شده هیچ تطابقی با پیام‌های صریح supervisor برای `Scanner loop terminated unexpectedly`، `Scanner failed ... times` و `Restarting the scanner thread` نداشت. عدم وجود log اثبات عدم اجرای آنها نیست: ممکن است log از دست رفته، بافرشده یا خارج از مجموعه قابل بازیابی باشد.
- **غیرقابل تعیین:** اینکه `os._exit(1)` در `combined_service.py:64-71` اجرا شده یا پنج خطای سریع رخ داده است؛ خروج Waitress، thread اصلی یا scanner؛ خطای dependency/DB/API/شبکه به عنوان علت کشنده؛ exit code و signal؛ OOM یا محدودیت disk/CPU. Policy restart و رفتار کد به تنهایی این علل را ثابت نمی‌کنند.
- **اثبات‌شده اما بدون رابطه علّی ثابت:** در Production، ۱۳ رخداد `Gemini advisory unavailable ... HTTPError` در لاگ‌ها دیده شد. وجود این هشدارها اثبات نمی‌کند موجب termination شده‌اند. در همان لاگ‌ها شناسه‌هایی با PINWALLQ نیز دیده می‌شود؛ آنها ثابت نمی‌کنند detector کنونی در هر مسیر تولیدکننده همان setup فعال است.
- **فرضیه بررسی‌نشده:** زمان startup دو سرویس در حدود `2026-11-10T02:32:04.720Z` و `02:32:07.149Z` نزدیک است؛ بدون رخداد میزبان، شناسه restart و دلیل termination نمی‌توان آن را نشانه علت مشترک یا اختلال Railway دانست.
- **غیرقابل تعیین:** با متریک نمونه یک‌دقیقه‌ای، حافظه پایین‌تر از حد ۱GB بود اما spike کوتاه قابل رد نیست. نمونه‌برداری ۱ و ۱۵ ثانیه‌ای API رد شد. سابقه کامل resource limits و دلایل cgroup در این مسیر API دیده نشد.

مستندات رسمی [Railway درباره deployment logs و منابع](https://docs.railway.com/deployments/troubleshooting/slow-deployments)، [deployment status](https://docs.railway.com/cli/deployment) و [پشتیبانی](https://docs.railway.com/platform/support) روش‌های مشاهده و ارجاع را توضیح می‌دهند؛ از مشاهده کد و الگوی status، root cause قابل دفاع ساخته نمی‌شود. نیاز دقیق: container/host termination events، exit status، signal، OOM/cgroup، restart و healthcheck timeline برای هر instance و علت هر restart، از طرف Railway یا ابزار رسمی صاحب حساب. پیش‌نویس `RAILWAY_SUPPORT_DRAFT.md` آماده است و ارسال نشده. هیچ عملیاتی در Railway انجام نشد.
