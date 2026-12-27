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

The INDICATORS block (owner 2026-12-27) extends the same zero-cost
static approach to the key US releases (NFP, CPI, PPI, PCE, Michigan
sentiment, JOLTS): official schedules a year ahead + the latest
published reading with a short analysis.  Readings are curated
newest-first; when a newer reading is added after its release, the
previous one automatically falls into the page's Archive section.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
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


# ── Key US economic indicators (owner 2026-12-27) ────────────────────────
# Release schedules are published a year ahead by BLS/BEA/U-M; readings
# below are the latest PUBLISHED prints as of 2026-12-27 (verified
# against bls.gov / bea.gov releases).  Curate newest-first: prepend the
# new reading after each release and the old one moves to Archive.

_FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
_FA_MONTHS = ("ژانویه", "فوریه", "مارس", "آوریل", "مه", "ژوئن", "ژوئیه",
              "اوت", "سپتامبر", "اکتبر", "نوامبر", "دسامبر")


def _fa_num(value: Any) -> str:
    return str(value).translate(_FA_DIGITS)


def _fa_date(iso_day: str) -> str:
    d = date.fromisoformat(iso_day)
    return f"{_fa_num(d.day)} {_FA_MONTHS[d.month - 1]} {_fa_num(d.year)}"


def _us_dst(d: date) -> bool:
    """True when US DST (EDT) is in force on ``d`` (2nd Sun Mar – 1st Sun Nov)."""
    def _nth_sunday(year: int, month: int, n: int) -> date:
        first = date(year, month, 1)
        offset = (6 - first.weekday()) % 7  # days to first Sunday
        return date(year, month, 1 + offset + 7 * (n - 1))

    return _nth_sunday(d.year, 3, 2) <= d < _nth_sunday(d.year, 11, 1)


def _et_release_utc(iso_day: str, et_hhmm: str) -> datetime:
    """ET wall-clock release moment as an aware UTC datetime."""
    d = date.fromisoformat(iso_day)
    hh, mm = (int(x) for x in et_hhmm.split(":"))
    utc_hour = hh + (4 if _us_dst(d) else 5)  # EDT=UTC-4, EST=UTC-5
    return datetime(d.year, d.month, d.day, utc_hour, mm,
                    tzinfo=timezone.utc)


def _tehran_label(utc_dt: datetime) -> str:
    return _fa_num((utc_dt + timedelta(hours=3, minutes=30)).strftime("%H:%M"))


def _reading(period_fa: str, release_iso: str, release_label_fa: str,
             metrics: list[dict[str, str]], analysis_fa: str) -> dict[str, Any]:
    return {
        "period_fa": period_fa,
        "release_iso": release_iso,          # logic only (latest/archive split)
        "release_label_fa": release_label_fa,  # display (honest precision)
        "metrics": metrics,
        "analysis_fa": analysis_fa,
    }


INDICATORS: tuple[dict[str, Any], ...] = (
    {
        "id": "nfp", "icon": "👷", "name_fa": "اشتغال و بیکاری (NFP)",
        "name_en": "Employment Situation",
        "agency_fa": "اداره آمار کار آمریکا (BLS)", "et_time": "08:30",
        "why_fa": ("مهم‌ترین گزارش بازار کار؛ فدرال برای مسیر نرخ بیش از هر داده‌ای "
                   "به روند اشتغال و بیکاری نگاه می‌کند. اشتغال داغ = ماندن نرخ بالا، "
                   "اشتغال سرد = راه باز برای کاهش نرخ."),
        "schedule": ("2027-01-08", "2027-02-05", "2027-03-05", "2027-04-02",
                     "2027-05-07", "2027-06-04", "2027-07-02", "2027-08-07",
                     "2027-09-03", "2027-10-08", "2027-11-05", "2027-12-03"),
        "readings": (
            _reading(
                "نوامبر ۲۰۲۶", "2026-12-04", "۴ دسامبر ۲۰۲۶",
                [{"label": "تغییر اشتغال غیرکشاورزی", "actual": "−6K",
                  "prev": "+144K (اکتبر، بازبینی‌شده)", "forecast": "+86K"},
                 {"label": "نرخ بیکاری", "actual": "4.0%", "prev": "4.1%",
                  "forecast": "—"},
                 {"label": "رشد دستمزد ساعتی (سالانه)", "actual": "+3.0%",
                  "prev": "—", "forecast": "—"}],
                "اشتغال نوامبر عملاً بدون تغییر ماند (−۶ هزار در برابر انتظار حدود "
                "+۸۶ هزار) و سپتامبر/اکتبر مجموعاً ۷۸ هزار بازبینی نزولی خوردند؛ "
                "میانگین سه‌ماهه حدود +۴۷ هزار است، زیر میانگین دوازده‌ماهه (+۶۷ هزار). "
                "اما نرخ بیکاری به ۴.۰٪ پایین آمد (خروج از نیروی کار) و رشد دستمزد "
                "+۳٪ سالانه کنترل‌شده ماند. ترکیب «سرد اما نه در حال فروپاشی» است: "
                "به‌تنهایی توجیه کاهش نرخ نمی‌دهد و دست فدرال را برای موضع انقباضی "
                "دسامبر باز گذاشت. انتشار بعدی (داده‌ی دسامبر) ۸ ژانویه است."),
            _reading(
                "اکتبر ۲۰۲۶", "2026-11-30", "نوامبر ۲۰۲۶",
                [{"label": "تغییر اشتغال غیرکشاورزی", "actual": "+144K",
                  "prev": "+3K (سپتامبر، بازبینی‌شده)"},
                 {"label": "نرخ بیکاری", "actual": "4.1%", "prev": "—"}],
                "اکتبر با +۱۴۴ هزار (بازبینی‌شده از +۱۶۵ هزار) قوی‌ترین ماه اخیر بود، "
                "اما سپتامبر از +۶۰ هزار به فقط +۳ هزار سقوط کرد؛ موتور اشتغال در حال "
                "خنک‌شدن بود. فدرال در اکتبر توقف کرد و در دسامبر نرخ را بالا برد — "
                "یعنی این خوانش قویِ اکتبر به‌تنهایی چرخش خوش‌بینانه نساخت."),
        ),
    },
    {
        "id": "cpi", "icon": "🛒", "name_fa": "تورم مصرف‌کننده (CPI)",
        "name_en": "Consumer Price Index",
        "agency_fa": "اداره آمار کار آمریکا (BLS)", "et_time": "08:30",
        "why_fa": ("سنجش تورم خرید خانوار؛ بازارها بیش از همه به هسته‌ی ماهانه‌ی CPI "
                   "واکنش نشان می‌دهند چون مسیر نرخ فدرال را جلو-عقب می‌کند."),
        "schedule": ("2027-01-13", "2027-02-11", "2027-03-10", "2027-04-13",
                     "2027-05-12", "2027-06-10", "2027-07-14", "2027-08-12"),
        "readings": (
            _reading(
                "نوامبر ۲۰۲۶", "2026-12-10", "۱۰ دسامبر ۲۰۲۶",
                [{"label": "تورم سالانه (تیتر)", "actual": "3.7%",
                  "prev": "— (اکتبر منتشر نشد)", "forecast": "—"},
                 {"label": "تغییر ماهانه (تیتر)", "actual": "−0.1%",
                  "prev": "+0.4%", "forecast": "−0.1%"},
                 {"label": "تورم هسته (سالانه)", "actual": "2.9%", "prev": "—",
                  "forecast": "—"},
                 {"label": "تغییر ماهانه (هسته)", "actual": "+0.2%",
                  "prev": "+0.3%", "forecast": "—"}],
                "CPI نوامبر ماهانه −۰.۱٪ افت کرد (بنزین −۸.۶٪) اما تورم سالانه روی "
                "۳.۷٪ ثابت ماند و هسته‌ی سالانه ۲.۹٪ است؛ یعنی افت ماهانه بیشتر "
                "انرژی‌محور بود نه فروکش تورم ذاتی. پناهگاه (اجاره) همچنان +۰.۴٪ "
                "ماهانه داغ است. پیام برای فدرال: تورم بالای هدف چسبیده و مسیر "
                "انقباضی ادامه دارد؛ بازار به هسته‌ی ماهانه بیش از تیتر انرژی وزن "
                "می‌دهد."),
            _reading(
                "اکتبر ۲۰۲۶", "2026-11-30", "نوامبر ۲۰۲۶",
                [{"label": "تغییر ماهانه (تیتر)", "actual": "+0.4%",
                  "prev": "+0.6%"},
                 {"label": "تغییر ماهانه (هسته)", "actual": "+0.3%",
                  "prev": "+0.3%"}],
                "اکتبر سومین ماه متوالی با هسته‌ی ≥۰.۳٪ بود؛ داغی پایدار خدمات و "
                "پناهگاه زمینه‌ی افزایش نرخ دسامبر را ساخت. تورم سالانه‌ی اکتبر "
                "به‌علت وقفه‌ی بودجه منتشر نشد و مقایسه‌ی سالانه فقط از نوامبر در "
                "دسترس است."),
        ),
    },
    {
        "id": "ppi", "icon": "🏭", "name_fa": "تورم تولیدکننده (PPI)",
        "name_en": "Producer Price Index",
        "agency_fa": "اداره آمار کار آمریکا (BLS)", "et_time": "08:30",
        "why_fa": ("قیمت‌های دریافتی تولیدکنندگان؛ پیش‌نشانگر فشار هزینه‌ی شرکت‌هاست "
                   "و بخشی از آن مستقیم وارد شاخص PCE (معیار فدرال) می‌شود."),
        "schedule": ("2027-01-14", "2027-02-12", "2027-03-12", "2027-04-14",
                     "2027-05-13", "2027-06-11", "2027-07-15"),
        "readings": (
            _reading(
                "نوامبر ۲۰۲۶", "2026-12-15", "۱۵ دسامبر ۲۰۲۶",
                [{"label": "تورم تولیدکننده (سالانه)", "actual": "5.7%",
                  "prev": "6.3% (اکتبر، بازبینی‌شده)", "forecast": "5.9%"},
                 {"label": "تغییر ماهانه (تیتر)", "actual": "−0.1%",
                  "prev": "+0.1%", "forecast": "—"},
                 {"label": "هسته (سالانه)", "actual": "4.9%", "prev": "—",
                  "forecast": "—"},
                 {"label": "هسته (ماهانه)", "actual": "+0.4%",
                  "prev": "+0.4%", "forecast": "+0.2%"}],
                "تیتر سالانه از ۶.۳٪ به ۵.۷٪ پایین آمد (انرژی −۶.۸٪، بنزین −۱۵.۶٪) "
                "اما هسته‌ی تولیدکننده +۰.۴٪ ماهانه و ۴.۹٪ سالانه داغ ماند و دو "
                "برابر انتظار رشد کرد؛ یعنی فشار هزینه‌ای زیر سطح تیتر پنهان است و "
                "حاشیه‌ی سود عمده‌فروشی بالا رفت. فدرال این را نشانه‌ی تداوم فشار "
                "تورمی می‌خواند، نه فروکش."),
            _reading(
                "اکتبر ۲۰۲۶", "2026-11-30", "نوامبر ۲۰۲۶",
                [{"label": "تورم تولیدکننده (سالانه)", "actual": "6.3%",
                  "prev": "6.3%"},
                 {"label": "تغییر ماهانه (تیتر)", "actual": "+0.1%",
                  "prev": "+1.4%"},
                 {"label": "هسته (ماهانه)", "actual": "+0.4%", "prev": "—"}],
                "اکتبر اوج فشار تولیدکننده زیر شوک انرژی جنگ بود (۶.۳٪ سالانه، "
                "بالاترین از نوامبر ۲۰۲۲). نزول نوامبر عمدتاً انرژی‌محور بود و هسته "
                "فروکش نکرد؛ بازار نباید تیتر پایین‌تر را به‌حساب چرخش انقباضی "
                "بگذارد."),
        ),
    },
    {
        "id": "pce", "icon": "🧾", "name_fa": "شاخص قیمت PCE",
        "name_en": "PCE Price Index",
        "agency_fa": "اداره تحلیل اقتصادی (BEA)", "et_time": "08:30",
        "why_fa": ("معیار تورمی ترجیحی فدرال رزرو؛ تصمیم‌های نرخ عملاً با PCE هسته "
                   "گرفته می‌شوند و دات‌پلات دسامبر بر مبنای همین شاخص چیده شده است."),
        "schedule": ("2027-01-28", "2027-02-25", "2027-03-31", "2027-04-29",
                     "2027-05-27", "2027-06-25", "2027-07-29", "2027-08-25",
                     "2027-09-30", "2027-10-28", "2027-11-24", "2027-12-22"),
        "readings": (
            _reading(
                "نوامبر ۲۰۲۶", "2026-12-23", "۲۳ دسامبر ۲۰۲۶",
                [{"label": "PCE هسته (سالانه)", "actual": "3.4%",
                  "prev": "3.3%", "forecast": "—"},
                 {"label": "PCE هسته (ماهانه)", "actual": "+0.2%",
                  "prev": "—", "forecast": "—"},
                 {"label": "PCE تیتر (سالانه)", "actual": "3.8%",
                  "prev": "3.8%", "forecast": "—"},
                 {"label": "PCE تیتر (ماهانه)", "actual": "+0.1%",
                  "prev": "—", "forecast": "—"}],
                "PCE هسته‌ی نوامبر ۳.۴٪ سالانه شد (از ۳.۳٪ اکتبر بالا رفت) و تیتر "
                "روی ۳.۸٪ ماند؛ هزینه‌کرد واقعی مصرف‌کننده +۰.۳٪ ماهانه رشد کرد. "
                "فدرال طبق دات‌های دسامبر انتظار دارد هسته تا ۲۰۲۹ به هدف ۲٪ نرسد. "
                "این گزارش شرط لازم فدرال برای کاهش نرخ را عقب می‌اندازد؛ کریپتو "
                "معمولاً به هسته‌ی ماهانه واکنش تند نشان می‌دهد: داغ‌تر از انتظار = "
                "دلار و بازده بالا و فشار بر دارایی ریسکی."),
            _reading(
                "اکتبر ۲۰۲۶", "2026-11-30", "نوامبر ۲۰۲۶",
                [{"label": "PCE هسته (سالانه)", "actual": "3.3%", "prev": "—"},
                 {"label": "PCE تیتر (سالانه)", "actual": "3.8%", "prev": "—"}],
                "اکتبر نقطه‌ی شروع صعود هسته بود و نوامبر آن را تأیید کرد؛ مسیر "
                "حذف کاهش نرخ در ۲۰۲۷ با همین دو خوانش تقویت شد."),
        ),
    },
    {
        "id": "sentiment", "icon": "🎯", "name_fa": "احساسات مصرف‌کننده",
        "name_en": "Michigan Consumer Sentiment",
        "agency_fa": "دانشگاه میشیگان (U-M)", "et_time": "10:00",
        "why_fa": ("احساسات خانوار پیش‌نگر هزینه‌کرد است و انتظار تورمی یک‌ساله‌ی آن "
                   "برای فدرال حیاتی است؛ لنگر ماندن انتظارات یعنی ترس از موج دوم تورم."),
        "schedule": ("2027-01-08", "2027-01-22", "2027-02-12"),
        "readings": (
            _reading(
                "دسامبر ۲۰۲۶ (نهایی)", "2026-12-18", "دسامبر ۲۰۲۶",
                [{"label": "شاخص احساسات", "actual": "56.4", "prev": "51.5",
                  "forecast": "—"},
                 {"label": "انتظار تورم یک‌ساله", "actual": "3.5%",
                  "prev": "—", "forecast": "—"}],
                "احساسات از کف نوامبر (۵۱.۵) به ۵۶.۴ برگشت (پیش‌انتشار ۵۵.۷ بود) اما "
                "همچنان در محدوده‌ی رکودی تاریخی است؛ انتظار تورمی یک‌ساله ۳.۵٪ یعنی "
                "خانوارها تورم بالا را ماندگار می‌دانند — دقیقاً همان لنگر انتظاراتی "
                "که فدرال از آن می‌ترسد و انگیزه‌ی موضع انقباضی دسامبر شد."),
            _reading(
                "نوامبر ۲۰۲۶", "2026-11-30", "نوامبر ۲۰۲۶",
                [{"label": "شاخص احساسات", "actual": "51.5", "prev": "—"}],
                "نوامبر کف سال بود؛ بهبود دسامبر بیشتر از کانال امید به ثبات قیمت "
                "انرژی آمد نه رونق واقعی هزینه‌کرد."),
        ),
    },
    {
        "id": "jolts", "icon": "🧲", "name_fa": "فرصت‌های شغلی (JOLTS)",
        "name_en": "Job Openings (JOLTS)",
        "agency_fa": "اداره آمار کار آمریکا (BLS)", "et_time": "10:00",
        "why_fa": ("تعداد موقعیت‌های باز تقاضای نیروی کار را نشان می‌دهد؛ فرصت زیاد "
                   "با استخدام کم یعنی بازار کار منجمد — نه داغ، نه سرد."),
        "schedule": ("2027-01-05", "2027-02-02"),
        "readings": (
            _reading(
                "اکتبر ۲۰۲۶", "2026-12-01", "۱ دسامبر ۲۰۲۶",
                [{"label": "فرصت‌های شغلی", "actual": "7.7M",
                  "prev": "7.5M (سپتامبر، بازبینی‌شده)", "forecast": "7.4M"},
                 {"label": "نرخ فرصت شغلی", "actual": "4.6%", "prev": "4.5%",
                  "forecast": "—"},
                 {"label": "ترک داوطلبانه (Quits)", "actual": "3.3M",
                  "prev": "3.4M", "forecast": "—"}],
                "فرصت‌ها در اکتبر ۷.۷ میلیون شد (بالاتر از انتظار بازار ~۷.۴۳) در "
                "حالی‌که اشتغال نوامبر سرد بود؛ بنگاه‌ها هنوز دنبال نیرو هستند اما "
                "جذب نمی‌کنند و اخراج هم پایین است (بازار کار «منجمد»). ترک داوطلبانه "
                "۳.۳ میلیون ماند یعنی اعتماد کارگر برای جابه‌جایی شغل بالا نیست. "
                "فدرال این را نه به‌حساب داغی دستمزد می‌گذارد نه ضعف تقاضا."),
            _reading(
                "سپتامبر ۲۰۲۶", "2026-11-30", "نوامبر ۲۰۲۶",
                [{"label": "فرصت‌های شغلی", "actual": "7.5M", "prev": "—"},
                 {"label": "نرخ فرصت شغلی", "actual": "4.5%", "prev": "—"}],
                "سپتامبر با ۷.۵ میلیون فرصت کف نسبی سال را ساخت؛ اکتبر آن را بالا "
                "کشید و نشان داد تقاضای اسمی نیروی کار نمرده است."),
        ),
    },
)


def indicators_payload(today: date | None = None) -> list[dict[str, Any]]:
    """Next release + latest reading + archive per indicator (static)."""
    today = today or date.today()
    out: list[dict[str, Any]] = []
    for ind in INDICATORS:
        nxt = None
        for iso in ind["schedule"]:
            d = date.fromisoformat(iso)
            if d >= today:
                utc_dt = _et_release_utc(iso, ind["et_time"])
                nxt = {
                    "date_iso": iso,
                    "label_fa": _fa_date(iso),
                    "tehran": _tehran_label(utc_dt),
                    "et_time": _fa_num(ind["et_time"]),
                    "iso_utc": utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "in_days": (d - today).days,
                }
                break
        released = [
            {"period_fa": r["period_fa"],
             "release_label_fa": r["release_label_fa"],
             "metrics": [{"label": m["label"], "actual": m["actual"],
                          "prev": m.get("prev", "—"),
                          "forecast": m.get("forecast", "—")}
                         for m in r["metrics"]],
             "analysis_fa": r["analysis_fa"]}
            for r in ind["readings"]
            if date.fromisoformat(r["release_iso"]) <= today
        ]
        out.append({
            "id": ind["id"], "icon": ind["icon"], "name_fa": ind["name_fa"],
            "name_en": ind["name_en"], "agency_fa": ind["agency_fa"],
            "why_fa": ind["why_fa"],
            "next": nxt,
            "latest": released[0] if released else None,
            "archive": released[1:],
        })
    return out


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
        "indicators": indicators_payload(today),
        "indicators_note_fa": ("شاخص‌های کلیدی آمریکا: زمان‌بندی انتشارها رسمی و یک "
                               "سال جلوتر اعلام می‌شود؛ شمارش معکوس تا انتشار بعدی "
                               "در صفحه‌ی هر شاخص زنده است و در لحظه‌ی انتشار، صفحه "
                               "خودکار وضعیت «منتشر شد» را نشان می‌دهد. عدد واقعی "
                               "بلافاصله پس از انتشار رسمی با یک به‌روزرسانی کوچک "
                               "اضافه می‌شود؛ خوانش قبلی با تحلیلش در آرشیو همان شاخص "
                               "می‌ماند. ساعت‌ها به وقت تهران‌اند (در تابستان آمریکا "
                               "یک ساعت زودتر). هیچ داده‌ای از بیرون به‌صورت زنده "
                               "واکشی نمی‌شود (طراحی صفر-مصرف)."),
        "note_fa": ("زمان اعلام تصمیم‌ها ساعت ۱۴:۰۰ به وقت شرق آمریکا "
                    "(۲۱:۳۰ یا ۲۲:۳۰ به وقت تهران) و کنفرانس خبری رئیس فدرال "
                    "۳۰ دقیقه بعد است. دقایق هر جلسه سه هفته بعد از تصمیم "
                    "منتشر می‌شود. اکتبر ۲۰۲۷ جلسه‌ی استراتژی است و رأی‌گیری "
                    "نرخ ندارد؛ آخرین تصمیم ۲۰۲۷ در ۱۷ نوامبر است (دسامبر جلسه‌ای نیست)."),
    }
