"""Macro calendar — FOMC (Federal Reserve) structured data for the VIVA
webapp "اقتصاد کلان" page (owner 2026-12-27).

ZERO ongoing Railway cost by design: the FOMC schedule is published a
year ahead by the Federal Reserve, so the calendar is curated static
data (verified against federalreserve.gov, Dec 2026) served from the
existing dashboard — no external API calls, no polling, no scraping.
After each meeting the ``last_meeting`` block is refreshed with a tiny
PR (8 meetings/year).

Decision announcements: 14:00 US Eastern on the second day of each
rate-setting meeting (press conference 14:30 ET).  Tehran times below
are UTC+3:30 (Iran has no DST): EST meetings → 22:30 Tehran,
EDT meetings → 21:30 Tehran.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

# Rate-setting meetings (decision day, 14:00 ET).  2027-10-26/27 is a
# monetary-policy STRATEGY meeting (no rate decision, no statement);
# there is no December 2027 meeting (final decision Nov 17, 2027).
MEETINGS: tuple[dict[str, Any], ...] = (
    {"decision": "2026-12-09", "label_fa": "۹ دسامبر ۲۰۲۶",
     "tehran": "۲۲:۳۰", "kind": "decision", "sep": True},
    {"decision": "2027-01-27", "label_fa": "۲۷ ژانویه ۲۰۲۷",
     "tehran": "۲۲:۳۰", "kind": "decision", "sep": False},
    {"decision": "2027-03-17", "label_fa": "۱۷ مارس ۲۰۲۷",
     "tehran": "۲۱:۳۰", "kind": "decision", "sep": False},
    {"decision": "2027-04-28", "label_fa": "۲۸ آوریل ۲۰۲۷",
     "tehran": "۲۱:۳۰", "kind": "decision", "sep": False},
    {"decision": "2027-06-09", "label_fa": "۹ ژوئن ۲۰۲۷",
     "tehran": "۲۱:۳۰", "kind": "decision", "sep": False},
    {"decision": "2027-07-28", "label_fa": "۲۸ ژوئیه ۲۰۲۷",
     "tehran": "۲۱:۳۰", "kind": "decision", "sep": False},
    {"decision": "2027-09-15", "label_fa": "۱۵ سپتامبر ۲۰۲۷",
     "tehran": "۲۱:۳۰", "kind": "decision", "sep": False},
    {"decision": "2027-10-27", "label_fa": "۲۷ اکتبر ۲۰۲۷",
     "tehran": "—", "kind": "strategy", "sep": False},
    {"decision": "2027-11-17", "label_fa": "۱۷ نوامبر ۲۰۲۷",
     "tehran": "۲۲:۳۰", "kind": "decision", "sep": False},
)

# Most recent DECIDED meeting (refreshed after each FOMC).
LAST_MEETING: dict[str, Any] = {
    "date_fa": "۸–۹ دسامبر ۲۰۲۶",
    "decision_fa": "افزایش نرخ بهره +۰.۲۵٪ — محدوده‌ی هدف جدید: ۴.۰۰ تا ۴.۲۵٪",
    "range": "4.00–4.25%",
    "vote": "۱۲–۰ (اجماع کامل اعضا)",
    "tone_fa": "انقباضی (Hawkish)",
    "summary_fa": (
        "فدرال رزرو در جلسه‌ی پایانی ۲۰۲۶ نرخ بهره را ۰.۲۵ واحد درصد بالا برد "
        "و محدوده‌ی هدف را به ۴.۰۰–۴.۲۵٪ رساند؛ دومین افزایش در سه جلسه‌ی اخیر "
        "(سپتامبر افزایش، اکتبر توقف، دسامبر افزایش). بیانیه‌ی کمیته کوتاه و صریح "
        "بود: فعالیت اقتصادی با سرعت قوی در حال گسترش است، هزینه‌کرد داخلی "
        "تاب‌آور مانده، بازار کار «رشد اشتغال متناسب با نیروی کار و نرخ بیکاری "
        "تقریباً بدون تغییر» توصیف شد و تورم «همچنان بالا» ارزیابی شد؛ کمیته "
        "متعهد ماند که ثبات قیمت را برگرداند و تورم تا ۲۰۲۹ به هدف ۲٪ نمی‌رسد. "
        "رأی‌گیری کاملاً یکدست (۱۲–۰) بود."
    ),
    "sep_fa": (
        "نمودار نقطه‌ای (Dot Plot) دسامبر سیگنال اصلی بود: میانه‌ی اعضا برای "
        "پایان ۲۰۲۷ نرخ ۴.۶٪ را نشان می‌دهد (در برابر ۴.۱٪ قبلی)؛ ۹ نفر از ۱۸ "
        "عضو دو افزایش دیگر و ۸ نفر سه افزایش دیگر در ۲۰۲۷ را پیش‌بینی کرده‌اند. "
        "رشد ۲۰۲۷ به ۲.۵٪ و رشد بلندمدت به ۲.۲٪ و نرخ خنثی به ۳.۴٪ بازبینی صعودی "
        "شد؛ تورم PCE هسته برای ۲۰۲۷ و ۲۰۲۸ بالاتر از قبل پیش‌بینی شد (۲.۷٪ و ۲.۳٪)."
    ),
    "minutes_fa": (
        "دقایق جلسه‌ی دسامبر در ۳۰ دسامبر ۲۰۲۶ منتشر می‌شود. در دقایق اکتبر، "
        "تقریباً همه‌ی اعضا افزایش‌های بیشتر را «احتمالاً مناسب» دانسته بودند و "
        "تقاضای هوش مصنوعی را ریسک تورمی مهم برشمردند؛ تمرکز اصلی بازار حالا روی "
        "ایستادگی فدرال در برابر فشار بیرونی و استقلال بانک مرکزی است."
    ),
    "minutes_date_fa": "انتشار دقایق: ۳۰ دسامبر ۲۰۲۶",
}

# Short impact read per asset class after the December decision/dots.
ANALYSIS: tuple[dict[str, Any], ...] = (
    {"asset": "بیت‌کوین و کریپتو", "icon": "₿", "stance": "فشار",
     "stance_class": "neg",
     "text_fa": "نرخ بالاتر برای مدت بیشتر + دات‌پلات انقباضی ۲۰۲۷ یعنی نقدینگی "
               "جهانی تنگ‌تر و باد مخالف کوتاه‌مدت برای دارایی‌های ریسکی؛ معمولاً "
               "فشار چند روزه است و بعد جهت بازار را داده‌های تورم و اشتغال تعیین "
               "می‌کنند. شرط چرخش خوش‌بینانه: ضعف رشد یا افت تورم."},
    {"asset": "طلا", "icon": "🥇", "stance": "دوگانه",
     "stance_class": "amb",
     "text_fa": "کوتاه‌مدت: بازده واقعی بالاتر به طلا فشار می‌آورد؛ میان‌مدت: تنش "
               "ژئوپلیتیک و خرید بانک‌های مرکزی از طلا حمایت می‌کند. طلای جهانی در "
               "محیط نرخ بالا معمولاً «خرید در اصلاح» است تا فروش تهاجمی."},
    {"asset": "نفت", "icon": "🛢️", "stance": "حمایت ملایم",
     "stance_class": "pos",
     "text_fa": "رشد قوی آمریکا تقاضای انرژی را بالا نگه می‌دارد (+)، اما دلار "
               "قوی‌تر و سیاست انقباضی سقف قیمت را محدود می‌کند (−). خالص: تا وقتی "
               "رشد آمریکا قوی است، نفت حمایت تقاضا دارد؛ عامل تعیین‌کننده عرضه‌ی "
               "اوپک‌پلاس و ژئوپلیتیک است."},
    {"asset": "اوراق خزانه آمریکا", "icon": "📜", "stance": "فشار",
     "stance_class": "neg",
     "text_fa": "با دات‌های انقباضی‌تر، بازده اوراق ۱۰ساله بالا می‌ماند یا بالا "
               "می‌رود و هزینه‌ی وام مسکن/تأمین مالی دولت سنگین‌تر می‌شود. تا "
               "وقتی تورم بالای ۲٪ است، بازار اوراق «بالاتر-برای-مدت-بیشتر» را "
               "قیمت می‌دهد."},
    {"asset": "سهام آمریکا", "icon": "📈", "stance": "فشار",
     "stance_class": "neg",
     "text_fa": "انتشار دات‌های دسامبر بلافاصله بازده و دلار را بالا و سهام را "
               "پایین برد؛ نرخ بالاتر یعنی ضریب ارزش‌گذاری (P/E) فشرده‌تر، مخصوص "
               "سهام رشد و تکنولوژی. سودآوری قوی شرکت‌ها تنها سپر بازار است."},
)


def _decision_dt_utc(iso_day: str) -> datetime:
    """Decision moment (14:00 ET) as a UTC datetime for the countdown.

    ET offset: EST (UTC-5) outside US DST, EDT (UTC-4) inside.  US DST
    2027 runs Mar 14 – Nov 7 (second Sunday of March to first Sunday of
    November) — approximated by month for clarity; the Tehran clock
    strings in MEETINGS are the displayed authority.
    """
    d = date.fromisoformat(iso_day)
    edt_months = {4, 5, 6, 7, 8, 9, 10}
    is_edt = d.month in edt_months or (d.month == 3 and d.day >= 14)
    hour_utc = 18 if is_edt else 19
    return datetime(d.year, d.month, d.day, hour_utc, 0, tzinfo=timezone.utc)


def macro_payload() -> dict[str, Any]:
    """Static macro payload for /viva/api/macro (no I/O, no cache needed)."""
    today = date.today()
    meetings = []
    nxt = None
    for m in MEETINGS:
        dt = _decision_dt_utc(m["decision"])
        item = {
            "decision": m["decision"],
            "label_fa": m["label_fa"],
            "tehran": m["tehran"],
            "kind": m["kind"],
            "sep": bool(m.get("sep")),
            "decision_iso_utc": dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "is_strategy": m["kind"] == "strategy",
        }
        meetings.append(item)
        if nxt is None and m["kind"] == "decision" and \
                date.fromisoformat(m["decision"]) >= today:
            nxt = item
    return {
        "source": "Federal Reserve (federalreserve.gov) — curated static calendar, zero live fetching",
        "next_meeting": nxt,
        "meetings": meetings,
        "strategy_meeting": next(
            (x for x in meetings if x["is_strategy"]), None),
        "last_meeting": LAST_MEETING,
        "analysis": list(ANALYSIS),
        "note_fa": ("زمان اعلام تصمیم‌ها ساعت ۱۴:۰۰ به وقت شرق آمریکا "
                    "(۲۱:۳۰ یا ۲۲:۳۰ به وقت تهران) و کنفرانس خبری رئیس فدرال "
                    "۳۰ دقیقه بعد است. دقایق هر جلسه سه هفته بعد از تصمیم "
                    "منتشر می‌شود. اکتبر ۲۰۲۷ جلسه‌ی استراتژی است و رأی‌گیری "
                    "نرخ ندارد؛ آخرین تصمیم ۲۰۲۷ در ۱۷ نوامبر است (دسامبر جلسه‌ای نیست)."),
    }
