# 🤝 PROJECT_HANDOFF — هندآف کامل پروژه Hypermany

> برای هر مدل/سشن جدید: اول `LAWS_AND_REQUIREMENTS.md` (قوانین مالک) را بخوان، بعد این فایل.
> این سند نقشهٔ پروژه است: چه چیزی کجاست، داده چطور حرکت می‌کند، چطور تست/دیپلوی می‌شود، و چه چیزهایی را نباید دست بزنی.
> آخرین به‌روزرسانی: 2026-12-26.

---

## ۱) پروژه در یک نگاه

Hypermany یک سامانهٔ سیگنال‌دهی تلگرامی است (شروع تاریخی با موتور «VivaMon») که امروز روی **سه خانوادهٔ زنده + یک لاین خاموش** کار می‌کند:

| لاین | موتور | ورودی | خروجی |
|---|---|---|---|
| VSM فیوچرز (اسکورر) | `smart_money/flow_engine.py` | فیوچرز اوربیت + عمق Binance/Bitget | کانال VSM |
| Ignite VSM | `smart_money/volume_ignite.py` (VSM) | حجم تکمیل‌شدهٔ اوربیت | کانال VSM |
| VSMS اسپات | `smart_money/spot_hunter.py` + ignite SPOT | اسپات اوربیت (دفتر خودش) | کانال اسپات |
| Innovation Zone | `smart_money/ourbit_innovation.py` 🔒 فریز | لیستینگ‌های انحصاری اوربیت | کانال Innovation (ULTRA HIGH RISK) |
| Wallet | `smart_money/runtime.py` (غیرفعال) | Hyperliquid | خاموش |

پردازش چارت/پلن (TP/SL/تریل/مدیریت پول) برای VSM و اسپات از موتور البروکس (`smart_money/vsm_albrox.py` + `smart_money/albrox.py`) می‌آید که همان پایپ‌لاین «کیف‌پول-چارت» قدیمی است. خروجی نهایی روی Railway اجرا می‌شود (`web: python combined_service.py`).

## ۲) معماری اجرا (Production)

- **Entrypoint:** `combined_service.py` — یک ترد اسکنر (`main.main()`) + سرور WSGI حداقلی (waitress، فقط `/health` و HTTP). اگر اسکنر بلافاصله و پیاپی بمیرد، پروسس عمداً خارج می‌شود تا کانتینر تمیز ری‌استارت شود (fail-safe، بدون حلقهٔ مرگ).
- **Smart-Money Runtime:** `smart_money/runtime.py` — همهٔ ورکرهای لاین‌های بالا را با `Event.wait(interval)` مدیریت می‌کند؛ خطای یک ورکر ایزوله می‌ماند و بقیه ادامه می‌دهند. وضعیت در `self.status` (کانترها) و KV سوپابیس (`database/bot_kv.py`) نگه‌داری می‌شود.
- **گیت انتشار (Publication Gate):** هر ۱۲۰ ثانیه رجیستری را می‌خواند؛ تا وقتی کانفیگ/دیتا آماده نباشد انتشار متوقف است. `publication_paused` یک kill-switch مستقل است.
- **ارتباط با تلگرام:** `bot/telegram_bot.py` (پابلیشر سیگنال/چارت legacy) + `smart_money/` پابلیشرهای اختصاصی هر لاین + `bot/commands.py` لیسنر بات عمومی (منوها/عضویت/دستورها، لانگ‌پل ۲۵s).

## ۳) نقشهٔ فایل‌ها (کجا چه چیزی زندگی می‌کند)

### لاین‌های سیگنال
- `smart_money/flow_engine.py` — اسکورر VSM: امتیازدهی، گیت حجم تکمیل‌شده، احتراق، عمق، کارت VSM (`format_flow_signal_card_fa`)، موتور برخورد TP/SL/تریل/هشدار S9 و خروج‌های سخت‌گیرانه، `build_ignite_flow_signal` و `volume_confirmation_evidence` (قانون دادهٔ واقعی)، `fetch_flow_depth` (عمق معتبر). سقف تحویل: `max_cards_per_hour=5`.
- `smart_money/volume_ignite.py` — موتور Ignition: تیک ۶۰s، قانون حجم تکمیل‌شده (5m ≥3× یا 1m برست ≥1.5×)، ساخت کارت کامل VSM/VSMS، گارد INNOV، `_VolumeWithheld` (وتوی قانون ۱.۳ بدون fallback).
- `smart_money/spot_hunter.py` — هانتر اسپات اوربیت: پول نمادها (همهٔ `pool_*` و `shadow_*` کانتِرها)، گیت حجم تکمیل‌شده، عمق اوربیت‌اول، کارت VSMS، حالت موقعیت (کف/سقف × خالص) و شرط ورود.
- `smart_money/ourbit_innovation.py` — 🔒 **فریز مالک**: مانیتور Innovation Zone و فرمت ULTRA HIGH RISK. دست نزن.
- `smart_money/vsm_albrox.py` / `smart_money/albrox.py` — پلن البروکس (استاپ ساختاری، نردبان TP، رندر چارت) + `plan_mm` (لوریج ۲۰) + تشخیص کندل ریورسال.
- `smart_money/completed_volume.py` — قلب دادهٔ واقعی: حجم تکمیل‌شده و زنجیرهٔ خالص خرید/فروش (اوربیت اسپات دیلز ← Binance/Bitget کندل ← معاملات اجرایی)، خلاصهٔ جریان اجرایی ۱۵m و CVD.
- `smart_money/golden.py` — بج طلایی الگوی ایمپالس.
- `smart_money/sell_warning.py` — هشدار S9 بعد از TP.
- `smart_money/vsm_calibration.py` — آستانه‌های سمت S10 بر اساس اندازهٔ پنجرهٔ اجرایی.
- `smart_money/outcome_log.py` — لاگ نتایج JSONL به‌ازای لاین×جهت + `weekly_summary()` (سقف 8MB و trim به ۴۰۰۰ خط اخیر).
- `smart_money/config.py` — کانفیگ همهٔ لاین‌ها (اینتروال‌ها، آستانه‌ها، پرچم‌های خاموش/روشن). `smart_money/position_money.py` — پول ($1000/$100/60+40) و خطوط بستن.
- `smart_money/zone_module.py` — تشخیص زون‌های عرضه/تقاضا برای کارت و خروج.

### داده و ونیو
- `data/ourbit.py` — کلاینت فیوچرز اوربیت (requests + Retry(3) + rate-lock سراسری ۰.۰۶s). دفتر سفارش ندارد.
- `data/ourbit_spot.py` — اسپات اوربیت (requests session): لیستینگ‌ها، کندل‌ها، معاملات، عمق؛ و گیت‌های خلوص/اعتبار (`is_pure_crypto_spot_asset`, `is_credible_spot_asset`) — **بدون assessment** از 2026-12-26.
- `data/venue_fallback.py` — زنجیرهٔ معتبر جایگزین: Binance (spot vision mirror علیه 451 + فیوچرز) ← Bitget؛ `_hc_get` روی requests-first (2026-12-26)؛ `fallback_depth_book`؛ کش میکرو ۲۰s/۵۱۲ ورودی.
- `database/bot_kv.py` — KV روی سوپابیس با کش write-through (TTL + سقف) و گارد egress. `database/db.py` و `candidate_store` — دیتابیس legacy موتور VivaMon (بات عمومی هنوز از آن آمار می‌خواند).

### بات و surfaces
- `bot/commands.py` — بات عمومی: منوهای reply/inline، تحلیل فوری، ستاپ‌ها، عضویت (معرفی‌نامه/پرداخت)، ژورنال، بک‌تست ادمین، حسابرسی‌ها، `/laws` و `/perf` جدید، لیسنر لانگ‌پل با بک‌آف.
- `bot/telegram_bot.py` — پابلیشر کپشن/چارت موتور اصلی. `bot/messages_v7.py` — موتور پیام legacy (۱۳.۵k خط؛ فقط purge هشدارها از آن استفاده می‌شود، دستِ بی‌دلیل به آن نزن). `bot/membership.py` — منطق عضویت. `bot/publication_outbox.py` — صف انتشار با retry/backoff.
- `runtime_cost_guard.py` — گارد هزینهٔ ران‌تایم (مالک انحصاری اسکنر؛ مانع اسکجولر دوم؛ نمونه‌گیری نرخ مصرف ۱۵دقیقه‌ای در لاگ/KV/health).

### تست‌ها
- `tests/` — حدود ۲۸۰۰ تست. فایل‌های کلیدی این دور:
  - `test_strict_exit_volume_law_20261226.py` — قوانین 2026-12-26 (سقف ۵، شواهد واقعی، خروج سخت، assessment، وتوی ignite).
  - `test_bot_current_project_20261226.py` — منوها/هندلرهای جدید بات + trim لاگ.
  - `test_position_law_20261225.py` — یک-فعال، خروج زونی، لوریج ۲۰.
  - `test_sell_warning_s9.py` — هشدار S9 + تست‌های قانون خروج جدید.
  - `test_ignite_full_cards_20261225.py` — کارت کامل VSM/VSMS.
  - `test_futures_flow_engine.py`, `test_phase2_spot_hunter.py`, `test_spot_laws_20261225b.py`, `test_candle_exactness_net_20261225.py`, `test_completed_volume_gate.py`, `test_card_data_audit_20261225.py`.
- **۵ شکست شناخته‌شده و قدیمی** (مربوط به restore-bank، مستقل از کار ما؛ دنبالشان نرو مگر مالک بگوید): `test_spot_preparallel_restore_20261206.py` (۲) و `test_spot_restore_allowlist_20261204.py` (۳).

## ۴) فلوی دادهٔ یک سیگنال (مثال VSM)

1. ورکر دوره‌ای (۱۲۰s) tickerهای فیوچرز اوربیت را می‌گیرد → رتبه‌بندی اولیه (stage1) → واکشی کندل 5m بسته + عمق معتبر برای top-K.
2. `score_flow_candidate`: گیت حجم تکمیل‌شدهٔ واقعی (≥1.5×) → متریک‌های اجرایی (split/CVD از اسنپ‌چات تیکر کندل‌های بسته؛ اگر اوربیت اسپل نداشت، supplement از Binance/Bitget) → اسکور و لاین.
3. `_publish`: قانون یک-فعال ← **قانون شواهد واقعی (۱.۳)** ← سقف ساعتی ← پلن البروکس (یا کارت بی‌چارت) ← ارسال + ثبت پوزیشن + outcome OPEN.
4. موتور برخورد هر تیک قیمت زنده را با TP1/TP2/TP3/SL/تریل می‌سنجد؛ هشدار S9؛ خروج سخت‌گیرانه فقط با هر سه پا. بستن ⇒ کارت بستن + outcome CLOSE + آزادشدن نماد برای سیگنال تازه.

اسپات و ignite همین الگو را با منابع خودشان دارند (اسپات: دیلز و دفتر اوربیت؛ ignite: تایمر روی بسته‌شدن کندل).

## ۵) کلیدهای KV مهم

| کلید | محتوا |
|---|---|
| `sm_flow:pos_index` | لیست کدهای پوزیشن‌های VSM/ignite (باز و اخیر) |
| `sm_flow:pos:{CODE}` | استیت پوزیشن: نماد، جهت، ورود، SL/TPها، زون‌ها، `lane` (`scorer`/`ignite_vsm`/`ignite_spot`)، hits، وضعیت |
| `symcard:{BASE}` | اولین کارت نماد (reply-threading) |
| `sm_spot_hunter:state_v1` | کول‌داون‌های اسپات، `last_diag` شامل کانتِرهای رد (`pool_*`/`shadow_*`) |
| `sm_ourbit_innovation:state_v1` | استیت Innovation Zone |
| `data/outcomes.jsonl` (فایلی، نه KV) | لاگ outcome؛ روی فایل‌سیستم سرویس ⇒ با هر دیپلوی ریست |

## ۶) محیط و اجرا

- پایتون ۳٫۱۲؛ وابستگی‌ها در `requirements.txt` (شامل `requests[socks]` — fetcherها به آن وابسته‌اند).
- تست لوکال:
  ```bash
  python3 -m venv .venv_r && .venv_r/bin/pip install -r requirements.txt
  .venv_r/bin/python -m pytest tests/ -q
  ```
  (`.venv_r` جزو snapshot نیست؛ اگر نبود از نو بساز. هرگز کامیتش نکن.)
- متغیرهای محیطی مهم: توکن/چت‌های تلگرام (`TELEGRAM_TOKEN`, `CHAT_ID*`)، کانفیگ از `smart_money/config.py` با override محیطی، `HYPERMANY_OUTCOME_LOG` برای مسیر لاگ.
- ورودهای Railway فقط به‌صورت GitHub Secrets هستند؛ از سندباکس هیچ دسترسی مستقیمی به Railway نیست (کانکتور/توکن ندارد) — دیپلوی فقط از مسیر Actions روی برنچ `release`.

## ۷) ران‌بوک دیپلوی (قدم‌به‌قدم)

1. روی برنچ فعلی (`arena/8a0420c2-hypermany`) کار کن؛ کامیت با **مسیرهای صریح** (`git add <paths>`) — هرگز `git add -A` (حادثهٔ تاریخی: کامیت بد لوکال ساخته بود).
2. `data/outcomes.jsonl` اگر از تست مانده حذف شود.
3. در `ops/railway/deploy-request.json` ‏`nonce` را +۱ کن و `base_sha` را روی HEAD فعلی `main` بگذار + یادداشت فارسی بنویس.
4. پوش روی همان برنچ؛ PR به `main` (`gh pr create --base main ...`)؛ CI ‏(`unit-tests`) باید سبز شود.
5. `gh pr merge <n> --merge` ← بعد PR جدید `main`→`release`؛ merge ← دیپلوی خودکار (`Railway explicit release deploy`) و تست‌های release اجرا می‌شوند.
6. با `gh run watch` موفقیت را تأیید کن؛ تگ‌های `deploy/production-<release-sha>` و `ci/release-<release-sha>` باید روی همان sha باشند.
7. اگر Actions به‌خاطر billing نایستاد (پیام spending-limit): ریپو باید موقتاً public باشد — **فقط مالک** visibility را عوض می‌کند (agent ‏403). بعد از دیپلوی موفق، مالک دوباره private می‌کند. وضعیت فعلی: (در هر به‌روزرسانی این خط را تازه کن).
8. آخرین nonce دیپلوی‌شده: **۷۰** — تولید فعلی: `release@555cb18b7c7301a48baea65fe2586a76fed6f52c` (دیپلوی موفق، تگ‌های `deploy/production-555cb18…` و `ci/release-555cb18…` تأیید شده). تولید قبلی: `release@3bf91fe…` (nonce ۶۴). ⚠️ گارد دیپلوی: `base_sha` در deploy-request باید دقیقاً برابر SHA قبل از پوش روی release باشد (`github.event.before`) — برای nonce بعدی: `base_sha = 555cb18b7c7301a48baea65fe2586a76fed6f52c`. مانیفست متغیرها ۹۷ کلیدی است (افزوده‌شده توسط مالک: `VIVA_WEB_ENABLED` + `VIVA_WEB_TOKEN`).

## ۸) حسابرسی مصرف Railway (2026-12-26) — نتیجه و نشت‌های اصلاح‌شده

همهٔ حلقه‌ها `Event.wait`محورند؛ اینتروال‌ها: ignite ‏۶۰s · اسکورر فیوچرز ۱۲۰s · اینوویشن ۱۲۰s · اسپات‌هانت ۹۰۰s · گیت انتشار ۱۲۰s (قبلاً ۵s بود و ~۱.۲MB در هر خواندن می‌سوزاند — اصلاح تاریخی) · aggregate ‏۶۰s · لیسنر بات لانگ‌پل ۲۵s.

نشت‌هایی که پیدا و **اصلاح** شدند:
1. **Fetcherهای urllib در `venue_fallback`** — TLS در ایمیج پروداکشن رد می‌شد و net/depth خالی می‌ماند (هم‌زمان باگ داده بود هم Retry اضافی). ← requests-first.
2. **`_lane_bars` در ignite اسپل تیکر را حذف می‌کرد** — کارت ignite همیشه به supplement شبکه‌ای وابسته بود. ← حفظ `taker_buy_quote`.
3. **رشد نامحدود `outcomes.jsonl`** — ← trim خودکار 8MB/۴۰۰۰ خط.
4. **لیسنر بات روی خطای انتقال با آهنگ ثابت ۳s می‌چرخید** — ← بک‌آف نمایی تا ۶۰s (و `get_updates` روی خطا `None` برمی‌گرداند تا «خالی» با «خطا» قاطی نشود).
5. **توکن‌مپ‌های بات (`_setup_tokens`/`_result_tokens`) بدون سقف رشد می‌کردند** — ← سقف ۵۱۲ چت.

سالم و دست‌نخورده: کش `bot_kv` (write-through + TTL + سقف)، کش venue (۵۱۲/۲۰s)، لاک نرخ سراسری اوربیت (۰.۰۶s) و Retry(3) با backoff، فاصلهٔ ۰.۲s در fetches ignite، سقف `_cap_suppressed_ts` (۵۰۰۰)، حلقهٔ استاتوس ۱s (ناچیز)، وب‌سوکت کیف‌پول (خاموش است و اصلاً استارت نمی‌شود)، fail-safe ری‌استارت `combined_service`.

## ۹) پروتکل سشن (برای مدل بعدی)

1. اول این فایل + `LAWS_AND_REQUIREMENTS.md` را بخوان. بعد `git status` و وضعیت برنچ/PR جاری را با `gh` چک کن (به پیام‌های قدیمی اعتماد نکن).
2. قبل از هر تغییر، قانون مربوطه را در قانون‌نامه پیدا کن؛ اگر کاری خلاف قانون بود، اول از مالک بپرس.
3. تست مرتبط را با همان فایل تست قانون اجرا کن؛ برای تغییر قانون، تست‌های همان فایل را به‌روز کن (نه اینکه قانون را برای تست خم کنی).
4. فقط مسیرهای صریح `git add`؛ قبل از کامیت `git status --short` را چشم بگردان.
5. بعد از هر دیپلوی: nonce و sha تولید را در همین فایل و در قانون‌نامه (بند ۱۰) تازه کن.
6. گزارش به مالک: فارسی، دقیق، با نتیجهٔ تست و وضعیت دیپلوی؛ حدس را از واقعیت جدا کن.

## ۱۰) وضعیت زنده (در هر به‌روزرسانی تازه شود)

- تولید: `release@555cb18b7c7301a48baea65fe2586a76fed6f52c` (nonce ۷۰) — وضعیت زنده: **داشبورد لایو VIVA روشن است** (`VIVA_WEB_ENABLED=1` + `VIVA_WEB_TOKEN` روی Railway؛ دامنه‌ی اصلی → `/viva` با ورود توکن؛ پروب اثبات دیپلوی `/` را به‌عنوان سطح مجاز مستثنا می‌کند)، لاگ نتایج دائمی در Postgres (`sm_outcome_events`؛ آمار بات بین دیپلوی‌ها کامل می‌ماند)، لیست پوزیشن‌های باز بات فیلترشده با لنگر ۲۶ دسامبر ۰۴:۳۰ تهران، داشبورد لایو VIVA آماده ولی خاموش (`viva_live.py`؛ فعال‌سازی با `VIVA_WEB_ENABLED=1` + `VIVA_WEB_TOKEN`). تولید قبلی nonce ۶۳ (`be21e77…`) — وضعیت زنده: شناسه‌های عمومی یکتای سراسری (سری IGNITE از سکوئنس استور؛ رفع برخورد کدهای Ignite)، آمار بات با جفت‌سازی FIFO و پنجره‌ی ثابت از ۲۶ دسامبر ۲۰۲۶ ساعت ۰۴:۳۰ تهران برای هر دو لاین، لینک دقیق کارت تأیید از روی chat_id/msg_id ذخیره‌شده هنگام ردیابی. تولید قبلی nonce ۶۲ (`1f9bd9b…`) — وضعیت زنده: منوهای بات VSM/VSMS (پوزیشن‌های باز لینک‌دار + آمار لحظه‌ای از ۰۴:۳۰ تهران، فقط هنگام فشردن کلید)، مدت پوزیشن روی همه کارت‌های هیت/نهایی، مانیتور TP/SL اسپات با نتایج فقط در DM بات (هرگز در کانال) + ثبت PnL دقیق در outcome log. تولید قبلی nonce ۶۱ (`ff36008…`) — وضعیت زنده: (۱) فیکس ریاضی لوریج در `position_money` (۲۰۲۶-۱۲-۲۶، ممیزی کارت MOVE): سایز $100 «مارجین» است و سود/ریسک روی ناتشنال $2,000 با اهرم ۲۰× حساب می‌شود (قبلاً اهرم فقط نمایشی بود و همه اعداد $ بیست برابر کوچک بودند)؛ (۲) کارت‌های نتیجه (TP-hit/نهایی+چارت) به کانال وین‌ریت (`CHAT_ID_RESULTS`) با فرمت اصلی البروکس می‌روند و اعداد تیپی روی کارت تأیید کانال اصلی به پیام‌های دقیق نتیجه لینک می‌شوند — بدون کانفیگ، رفتار قدیمی (domino در کانال اصلی) حفظ می‌شود. دیپلوی موفق (run 51879124814)، تگ‌ها تأیید شده. تولید قبلی nonce ۶۰ (`af2f558…`): فیکس کارت‌های فشردهٔ قدیمی اسپات. تولید قبلی nonce ۵۹ (`af8fd0e…`): قوانین سخت‌گیرانهٔ 2026-12-26 + آپدیت بات + فیکس نشت مصرف + همین مستندات.
- ریپو: برای اجرای Actions موقتاً **public** (کلیک مالک در 2026-12-26) — قدم بعدی مالک: بعد از اطمینان از دیپلوی، دوباره **private** کند.
- کامیت به‌روزرسانی وضعیتِ همین بخش فقط روی `main` است و هنوز به `release` پروموت نشده (دیپلوی نمی‌خواهد)؛ نسخهٔ روی release یک کامیت عقب‌تر است.
- بازخورد زندهٔ مالک (2026-12-26، بعد از nonce ۵۸): فقط یک کارت اسپات (PRLUSDT) رسیده بود؛ کارت‌ها net/عمق خالی داشتند ولی منتشر می‌شدند؛ ~۱۵ خروج ریز در <۳۰ دقیقه. هر سه مورد در nonce ۵۹ پوشش داده شده‌اند و نیازمند مشاهدهٔ زنده بعد از دیپلوی‌اند.
- کارهای باز: (الف) مشاهدهٔ زندهٔ فرکانس اسپات و پرشدن net/depth روی کارت‌ها؛ (ب) کالیبراسیون هفتگی از روی outcome log (آستانهٔ سمت S10 و شدت گیت‌ها)؛ (پ) پیشنهادهای نهاییِ بهبود کیفیت سیگنال رتبه‌بندی‌شده — منتظر مشاهدهٔ زنده.
