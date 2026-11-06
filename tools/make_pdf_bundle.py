"""ساخت بستهٔ PDF ممیزی — موتورهای تشخیص و رندر، خط‌به‌خط با شمارهٔ خط.

خروجی:
  pdf/01_detection_engines.pdf   — همهٔ موتورهای تشخیص پترن هر ۴ ستاپ + اسپات
  pdf/02_render_engines.pdf      — همهٔ موتورهای رندر ستاپ‌ها و اسپات
  pdf/03_laws_bundle.pdf         — ۴ فایل قوانین/هندآف/ایرادات به‌صورت کامل

اجرا:  python tools/make_pdf_bundle.py
"""
from __future__ import annotations

import ast
import html
import os
import re
import textwrap
from pathlib import Path

import arabic_reshaper
from bidi.algorithm import get_display
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (BaseDocTemplate, Frame, KeepTogether, PageBreak,
                                PageTemplate, Paragraph, Spacer, Table, TableStyle)

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT.parent / "pdf"
FONT_DIR = ROOT / "assets" / "fonts"

pdfmetrics.registerFont(TTFont("Vazir", str(FONT_DIR / "Vazirmatn-Regular.ttf")))
pdfmetrics.registerFont(TTFont("VazirB", str(FONT_DIR / "Vazirmatn-Bold.ttf")))
pdfmetrics.registerFontFamily("Vazir", normal="Vazir", bold="VazirB")

_FA_RUN = re.compile(r"[\u0600-\u06FF\u200c\u064b-\u0652]{2,}")


def _fa_ratio(line: str) -> float:
    if not line:
        return 0.0
    n = sum(1 for c in line if "\u0600" <= c <= "\u06FF")
    return n / float(len(line))


def mix_rtl(line: str) -> str:
    """Shape Persian runs INSIDE a code line without changing its order.

    A code listing must keep its indentation and token order, so no bidi
    reordering is applied here — only letter joining, which is what makes the
    Persian comments readable instead of a row of empty boxes.
    """
    # A line that is mostly Persian (a docstring/comment sentence) reads
    # correctly only with full bidi; a mixed code line keeps its token order
    # and only gets letter joining.
    if _fa_ratio(line) > 0.45:
        try:
            return get_display(arabic_reshaper.reshape(line))
        except Exception:
            return line

    def _fix(m):
        try:
            return arabic_reshaper.reshape(m.group(0))
        except Exception:
            return m.group(0)
    return _FA_RUN.sub(_fix, line)


def fa(text: str) -> str:
    """Persian → shaped RTL string for reportlab."""
    if not text:
        return ""
    return get_display(arabic_reshaper.reshape(text))


S = getSampleStyleSheet()
ST = {
    "cover": ParagraphStyle("cover", parent=S["Title"], fontName="VazirB",
                            fontSize=26, leading=38, alignment=TA_CENTER),
    "sub": ParagraphStyle("sub", parent=S["Normal"], fontName="Vazir",
                          fontSize=12, leading=20, alignment=TA_CENTER,
                          textColor=colors.HexColor("#444")),
    "h1": ParagraphStyle("h1", parent=S["Heading1"], fontName="VazirB",
                         fontSize=16, leading=26, spaceBefore=6, spaceAfter=8,
                         alignment=TA_RIGHT, textColor=colors.HexColor("#111")),
    "h2": ParagraphStyle("h2", parent=S["Heading2"], fontName="VazirB",
                         fontSize=11.5, leading=19, spaceBefore=8, spaceAfter=4,
                         alignment=TA_RIGHT, textColor=colors.HexColor("#1a3d6d")),
    "body": ParagraphStyle("body", parent=S["Normal"], fontName="Vazir",
                           fontSize=9.6, leading=16, alignment=TA_RIGHT),
    "bodyltr": ParagraphStyle("bodyltr", parent=S["Normal"], fontName="Vazir",
                              fontSize=8.6, leading=13, alignment=TA_LEFT),
    "code": ParagraphStyle("code", parent=S["Normal"], fontName="Courier",
                           fontSize=5.4, leading=6.5, alignment=TA_LEFT,
                           textColor=colors.HexColor("#111")),
    "code_fa": ParagraphStyle("code_fa", parent=S["Normal"], fontName="Vazir",
                              fontSize=6.0, leading=7.0, alignment=TA_LEFT,
                              textColor=colors.HexColor("#111")),
    "mono": ParagraphStyle("mono", parent=S["Normal"], fontName="Courier",
                           fontSize=7.4, leading=10, alignment=TA_LEFT),
    "filehdr": ParagraphStyle("filehdr", parent=S["Normal"], fontName="Courier-Bold",
                              fontSize=9, leading=13, alignment=TA_LEFT,
                              textColor=colors.white),
}


class Doc(BaseDocTemplate):
    def __init__(self, path, title, **kw):
        super().__init__(path, pagesize=A4,
                         leftMargin=11 * mm, rightMargin=11 * mm,
                         topMargin=13 * mm, bottomMargin=12 * mm,
                         title=title, author="Arena audit", **kw)
        frame = Frame(self.leftMargin, self.bottomMargin,
                      self.width, self.height, id="body")
        self.addPageTemplates([PageTemplate(id="p", frames=[frame],
                                            onPage=self._decorate)])

    def _decorate(self, canv, doc):
        canv.saveState()
        canv.setFont("Vazir", 7)
        canv.setFillColor(colors.HexColor("#888"))
        canv.drawRightString(A4[0] - 11 * mm, 7 * mm,
                             fa(f"{doc.title}  —  صفحهٔ {doc.page}"))
        canv.setStrokeColor(colors.HexColor("#ddd"))
        canv.line(11 * mm, 10 * mm, A4[0] - 11 * mm, 10 * mm)
        canv.restoreState()


def code_block(lines, start=1):
    """line-numbered source; long lines are hard-wrapped, never cut."""
    flow = []
    for i, raw in enumerate(lines, start=start):
        line = raw.rstrip("\n")
        chunks = textwrap.wrap(line, width=155, drop_whitespace=False,
                               replace_whitespace=False) or [""]
        for j, chunk in enumerate(chunks):
            num = f"{i:>5} | " if j == 0 else " " * 8
            has_fa = bool(_FA_RUN.search(chunk))
            body = mix_rtl(chunk) if has_fa else chunk
            txt = html.escape(num + body).replace(" ", "&nbsp;")
            flow.append(Paragraph(txt, ST["code_fa"] if has_fa else ST["code"]))
    return flow


def function_index(src_lines):
    """(line, kind, name, first docstring line) for every def/class in a file."""
    rows = []
    try:
        tree = ast.parse("\n".join(src_lines))
    except Exception:
        return rows
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            doc = (ast.get_docstring(node) or "").strip().split("\n")[0]
            rows.append((getattr(node, "lineno", 0),
                         "class" if isinstance(node, ast.ClassDef) else "def",
                         node.name, doc[:160]))
    rows.sort()
    return rows


def file_section(path: Path, role_fa: str, wiring_fa: str, errors_fa: str = ""):
    src = path.read_text(encoding="utf-8", errors="replace").splitlines()
    rel = path.relative_to(ROOT)
    flow = [PageBreak(),
            Table([[Paragraph(html.escape(f"{rel}   ·   {len(src)} lines"),
                              ST["filehdr"])]],
                  colWidths=[188 * mm],
                  style=TableStyle([("BACKGROUND", (0, 0), (-1, -1),
                                     colors.HexColor("#1f2d3d")),
                                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4)])),
            Spacer(1, 3 * mm),
            Paragraph(fa("نقش فایل: ") + fa(role_fa), ST["body"]),
            Spacer(1, 1.5 * mm),
            Paragraph(fa("سیم‌کشی: ") + fa(wiring_fa), ST["body"])]
    if errors_fa:
        flow += [Spacer(1, 1.5 * mm),
                 Paragraph(fa("نقاط خطا در این فایل: ") + fa(errors_fa), ST["body"])]
    idx = function_index(src)
    if idx:
        flow += [Spacer(1, 2 * mm),
                 Paragraph(fa("فهرست تابع‌ها/کلاس‌ها با شمارهٔ خط"), ST["h2"])]
        for ln, kind, name, doc in idx:
            txt = html.escape(mix_rtl(f"{ln:>5}  {kind} {name}"))
            if doc:
                txt += "  —  " + html.escape(mix_rtl(doc))
            flow.append(Paragraph(txt, ST["code_fa"]))
        flow += [Spacer(1, 2 * mm)]
    flow += code_block(src)
    return flow


def cover(title_fa, subtitle_fa, bullets_fa):
    flow = [Spacer(1, 45 * mm), Paragraph(fa(title_fa), ST["cover"]),
            Spacer(1, 6 * mm), Paragraph(fa(subtitle_fa), ST["sub"]),
            Spacer(1, 14 * mm)]
    for b in bullets_fa:
        flow.append(Paragraph(fa("• " + b), ST["body"]))
    return flow


# ───────────────────────── محتوای تحلیلی (دستی) ──────────────────────────
WIRING = [
    ("۱) مسیر ستاپ‌ها (پرپچوآل)",
     "کشف: scan_setups / setups_experimental → الگوهای خام → pattern_engine.detect_patterns "
     "و viva_geometry.fit_patterns → قانون نام‌گذاری pattern_law (classify_pair) → "
     "نام و اضلاع در candidate.metadata. "
     "رندر: render_kit.enrich_render (زون‌ها + render_patterns + band) → "
     "messages_v7.generate_chart (پنجره، y-window، ابزار لانگ/شورت، جدول و پیام). "
     "تأیید: quality_engine.evaluate_confirmation + قانون‌های ستاپ (tlbreak/techclassic/albrox/pinval) + tohom."),
    ("۲) مسیر اسپات",
     "کشف: spot_engine.scan_spot_alerts → pattern_commands (از render_kit.detect_patterns) → "
     "build_spot_alert_candidate. رندر: generate_chart → _spot_alert_view (هندسهٔ همان هشدار) → "
     "tools.render_spot_cryptocove.render. مسیر دوم و موازی: analysis.engine_spot.analyze "
     "(فقط fallback). این دوگانگی منبع، ریشهٔ اختلاف نام/هندسه در بعضی کارت‌هاست."),
    ("۳) انتخابگر جدید (این دور)",
     "analysis/pattern_select.py: پیوت‌های همان تایم → جفت‌خط معتبر → اعتبارسنجی ۱۶ خانواده با "
     "pattern_law → حذف خطوط هم‌پوشان → رتبه‌بندی بر اساس نزدیکی به قیمت → زوم از اسپن پترن → "
     "سمت خوشه. فعلاً فقط در metadata ثبت می‌شود (applied_to_geometry=False) و هندسهٔ چارت را "
     "به دست نمی‌گیرد، چون در فضای ایندکس پنجرهٔ fit کار می‌کند نه فضای چارت."),
]

ERRORS = [
    ("۱. ترتیب معکوس کشف و زوم",
     "در analysis/candle_counts.py جدول RENDER_COUNTS تعداد کندل تصویر را ثابت می‌کند "
     "(۱۹۵…۳۰۰) و render_kit.enrich_render همان تعداد را دوباره روی tail(_rw64) fit می‌کند. "
     "یعنی اول پنجره، بعد پترن — همان چیزی که گفتید. هیچ ارتباطی بین اسپن پیوت‌های ماژور و "
     "این عدد وجود ندارد."),
    ("۲. دو آشکارساز برای یک ساختار",
     "messages_v7.generate_chart هندسه را از render_patterns (ساختِ pattern_engine) می‌کشد، "
     "ولی موتور معامله (engine_perp / setups_experimental) ورود و استاپ را از fit خودش "
     "(viva_geometry) می‌سازد. شاهد عددی روی دادهٔ واقعی ETHUSDT 4h: خط بالای چارت ≈2450 ولی "
     "ورود کارت = 2288.79 (price_at(ev) در ایندکس شکست) → «قیمت از نقطهٔ ورود گذشته»."),
    ("۳. حذف ساختار توسط گیت‌ها",
     "pattern_law.classify_pair وقتی common_window کوچک باشد یا span<8 باشد NONE می‌دهد و "
     "gate_patterns الگوهای near_break=False را حذف می‌کند. نتیجه: چارتی که «هیچ خطی ندارد» — "
     "نه به این دلیل که شکلی نیست، بلکه چون گیت آن را رد کرده و جایگزینی هم ساخته نشده."),
    ("۴. سیم‌کشی نادرست انتخابگر (رگرسیون دور دوم)",
     "جایگزینی render_patterns با commands انتخابگر: مختصات x در فضای پنجرهٔ fit (reset_index) "
     "بود، در حالی که رندر با ایندکس مطلق و timestamp کار می‌کند. نتیجه: خطوط بیرون قاب → "
     "۵ چارت از ۶ چارت بدون هیچ خط. برگردانده شد؛ حالا فقط evidence است."),
    ("۵. ابزار به کندل لایو لنگر نیست",
     "در اسپات، باکس از n−0.5 شروع می‌شود (اصلاح‌شده)؛ در ستاپ‌ها ابزار لانگ/شورت از "
     "tool_anchor_ts/ایندکس شکست شروع می‌شود، نه از کندل تریگر — همان «ابزار روی محور زمان "
     "کش می‌آید»."),
    ("۶. ارتفاع خوشه و جای باکس",
     "_smart_y_window فقط «بلوک ۴۰ کندل آخر را وسط» می‌چیند؛ سمت شکست نقشی ندارد. بنابراین "
     "جای باکس/ابزار با اندازهٔ مورد نیاز شما (پایین برای لانگ، بالا برای شورت) تضمین نمی‌شود."),
    ("۷. دو منبع نام در اسپات",
     "spot_engine نام را از pattern_info/pattern_law می‌دهد و _spot_alert_view نام را از "
     "render_patterns؛ engine_spot.analyze هم مسیر سوم است. R99q18 این را مهار کرده ولی "
     "یکسان‌سازی واقعی هنوز در سطح منبع انجام نشده."),
    ("۸. وابستگی‌های نسخه‌ای",
     "requirements.txt صریحاً matplotlib<3.11 را قفل کرده (api.get_renderer). با 3.11 تست‌های "
     "محور قیمت می‌افتند و چارت‌ها بی‌کیفیت می‌شوند؛ در سندباکس هم نبودِ mplfinance باعث تولید "
     "چارت بدون کندل می‌شود."),
]

DETECTION_FILES = [
    ("analysis/viva_geometry.py", "هستهٔ هندسه: log OHLC، ATR، Line، fit_patterns (دوخطی)، "
     "detect_pivot_patterns، measured_target، choose_view، log_ticks.",
     "همهٔ لاین‌های ستاپ و اسپات از این هسته خط می‌گیرند.",
     "fit_patterns روی پنجرهٔ lookback جدا از فریم چارت اجرا می‌شود → اختلاف ایندکس."),
    ("analysis/pattern_law.py", "قانون مرجع نام‌گذاری: pair_metrics، classify_pair، "
     "common_window، gate_patterns، sync_labels، engine_stamp.",
     "تنها مرجع نام ۱۶ خانواده در هر سه لاین.",
     "گیت common/span که ساختار را NONE می‌کند و چارت را بی‌خط می‌گذارد."),
    ("analysis/patterns16.py", "واژگان ۱۶ خانواده + classify16 (واسط pattern_law) + "
     "detect_pivot_patterns و detect_flag_pennant.", "نام فارسی/بایاس/سمت ورود هر خانواده.",
     "طبقه‌بندی مبتنی بر شیب tail؛ روی ساختارهای هم‌مرز ناپایدار است."),
    ("analysis/pattern_engine.py", "آشکارساز اصلی دوخطی/پرچم/مستطیل برای لاین ستاپ‌ها؛ "
     "تشکیل pattern_commands و band.", "خروجی آن به render_kit و سپس چارت می‌رود.",
     "پنجرهٔ fit ثابت (_FIT_WINDOW) و کشف بدون رتبه‌بندی نزدیکی به قیمت."),
    ("analysis/pattern_naming.py", "تبدیل اسلاگ به نام فارسی و برچسب وضعیت.",
     "متن پیام و عنوان چارت.", "هم‌نام‌نبودن با قانون مرجع در برخی اسلاگ‌های قدیمی."),
    ("analysis/engine_spot.py", "انجین یکپارچهٔ اسپات: analyze (fit + breakout + target + view).",
     "مسیر fallback رندر اسپات و stage2.", "مسیر موازی با spot_engine → دو منبع هندسه."),
    ("analysis/engine_perp.py", "انجین یکپارچهٔ پرپ: analyze(df, tf, brand) با BRANDS و "
     "دروازهٔ ماهیت r54.", "ورودی ابزار و سطح‌های لاین پرپ.",
     "entry = price_at(event_index) → ورود عقب‌تر از بازار."),
    ("analysis/spot_engine.py", "اسکن هشدارهای اسپات، ساخت pattern_commands، چرخهٔ شکست و "
     "ساخت candidate.", "منبع اصلی کارت‌های اسپات.", "نام/هندسه از آشکارساز عمومی، نه از قانون انتخاب."),
    ("analysis/spot_pattern_engine.py", "تشخیص قدیمی‌تر اسپات (از مسیر رندر حذف شده).",
     "مرجع تاریخی.", "باقی‌ماندهٔ کد مرده."),
    ("analysis/trigger_patterns.py", "الگوهای تریگر تایم‌فریم پایین برای ورود.",
     "ورودی قوانین ورود.", "استفادهٔ ناهمگون در ستاپ‌ها."),
    ("analysis/tlbreak.py", "قانون و قرارداد TLBREAK (health check، calibrate render geometry، tohom).",
     "TLBREAK — موتور دست‌نخورده طبق دستور شما.", "zones_may_gate=False (درست)."),
    ("analysis/techclassic.py", "قانون TECHCLASSIC: قرارداد هندسه، veto پایانی، refine، tohom.",
     "TECHCLASSIC.", "zones_may_gate=False؛ چارت بعضاً بدون خط به‌دلیل گیت."),
    ("analysis/albrox.py", "قانون ALBROX: refine هندسه، lane B (zone) و tohom.",
     "ALBROX.", "zones_may_gate=own-only → می‌تواند منتظر ناحیه بماند."),
    ("analysis/pinval.py", "قانون PINVAL/PINWALL: contract رندر، tohom، بازهٔ تازگی.",
     "PINVAL/PINWALL.", "ناحیه در تأیید نقش دارد (طبق قانون خودتان، درست است)."),
    ("analysis/setups_v7.py", "لایهٔ شناسایی/غنی‌سازی کاندید (setups قدیمی) و ساخت SignalCandidate.",
     "موتور شناسایی اولیه.", "بخشی از مسیر با setups_experimental موازی است."),
    ("analysis/setups_experimental.py", "چهار ستاپ اصلی: ساخت candidate، ورود/استاپ/تارگت، "
     "ردیف‌های ریسک.", "منبع اصلی سیگنال‌های چهار ستاپ.",
     "سطح‌های ورود مبتنی بر خط/ناحیه؛ لنگر لایو ندارد."),
    ("analysis/prebreak_lane.py", "خط هشدار پیش از شکست و ساخت render_patterns همان رویداد.",
     "هشدار اولیه تا تأیید.", "هندسهٔ هشدار در طول چرخه قفل می‌شود (snapshot)."),
    ("analysis/confirm_r62.py", "قانون تأیید r62 و شرایط کلوز.",
     "مسیر تأیید.", "شرط کلوز در تریگر تایم؛ منبع تأخیر."),
    ("analysis/quality_engine.py", "evaluate_confirmation و کیفیت ساختار.",
     "دروازهٔ تأیید.", "چند شرط پشت‌سرهم بدون لاگ دلیل."),
    ("analysis/snapshot_lock.py", "قفل هندسهٔ هشدار (بدون re-fit بعد از انتشار).",
     "قانون اسنپ‌شات.", "در صورت نبود کلید، re-fit رخ می‌دهد."),
    ("analysis/candle_counts.py", "جدول تعداد کندل تشخیص/تصویر و TF_SECONDS.",
     "زوم ثابت.", "منشأ «اول پنجره بعد پترن»."),
    ("analysis/viva_tlbreak.py", "هستهٔ TLBREAK (fit/detect/trade) — دست‌نخورده.",
     "TLBREAK.", "طبق دستور شما تغییر نکرده است."),
]

RENDER_FILES = [
    ("bot/messages_v7.py", "کارت‌ها و چارت اصلی: generate_chart (۳۶۰۰ خط)، _spot_alert_view، "
     "_setup_chart_count، _smart_y_window، _render_corner_notes، _add_branding، ارسال‌ها و "
     "چرخهٔ پیام.", "همهٔ چارت‌های ستاپ و اسپات از این فایل بیرون می‌آیند.",
     "پنجرهٔ ثابت، ابزار بدون لنگر لایو، جدول پایین-راست، لوگو."),
    ("analysis/render_kit.py", "enrich_render (زون‌ها + render_patterns + band + قانون نزدیک‌شکست)، "
     "detect_patterns، extend_lines_to_live، line_y/line_tangent.",
     "پل بین موتور تشخیص و چارت.", "fit روی tail(_rw64) → فضای ایندکس متفاوت با چارت."),
    ("tools/render_spot_cryptocove.py", "رندر اسپات (CryptoCove style): قاب، گرادیان، کندل، "
     "دو ضلع، باکس هدف، هیستوگرام، نردبان قیمت، جدول معامله، شناسه.",
     "اسپات — تنها مسیر رندر.", "قبلاً ضلع‌ها مشکی بودند؛ اکنون قرمز/سبز."),
    ("tools/render_perp_white.py", "رندر پیش‌نمایش پرپ (کرِم/جوهری) برای بررسی محلی.",
     "ابزار، نه production.", "باگ امضای _ts_axis (اصلاح‌شده)."),
]


def build_detection():
    path = OUT / "01_detection_engines.pdf"
    doc = Doc(str(path), "موتورهای تشخیص پترن")
    story = cover("موتورهای تشخیص پترن — ممیزی خط‌به‌خط",
                  "هر ۴ ستاپ پرپچوآل + اسپات  ·  مبنا: release @ aad306c  ·  ۱۴۰۵/۰۸/۱۵",
                  ["۲۲ فایل، خط‌به‌خط با شمارهٔ خط",
                   "نقش و سیم‌کشی هر فایل + نقاط خطا",
                   "بدون تغییر در کد پروژه — فقط مستندسازی"])
    story += [PageBreak(), Paragraph(fa("نقشهٔ سیم‌کشی"), ST["h1"])]
    for h, body in WIRING:
        story += [Paragraph(fa(h), ST["h2"]), Paragraph(fa(body), ST["body"]),
                  Spacer(1, 2 * mm)]
    story += [PageBreak(), Paragraph(fa("دلایل خطاها — جمع‌بندی فنی"), ST["h1"])]
    for h, body in ERRORS:
        story += [Paragraph(fa(h), ST["h2"]), Paragraph(fa(body), ST["body"]),
                  Spacer(1, 2 * mm)]
    for rel, role, wiring, err in DETECTION_FILES:
        p = ROOT / rel
        if p.exists():
            story += file_section(p, role, wiring, err)
    doc.build(story)
    return path


def build_render():
    path = OUT / "02_render_engines.pdf"
    doc = Doc(str(path), "موتورهای رندر ستاپ‌ها و اسپات")
    story = cover("موتورهای رندر — ممیزی خط‌به‌خط",
                  "چارت ستاپ‌ها (generate_chart) + چارت اسپات  ·  مبنا: release @ aad306c",
                  ["۴ فایل کلیدی، خط‌به‌خط",
                   "مسیر داده تا پیکسل + نقاط خطا",
                   "بدون تغییر در کد پروژه"])
    story += [PageBreak(), Paragraph(fa("نقشهٔ رندر"), ST["h1"])]
    for h, body in WIRING:
        story += [Paragraph(fa(h), ST["h2"]), Paragraph(fa(body), ST["body"]),
                  Spacer(1, 2 * mm)]
    for rel, role, wiring, err in RENDER_FILES:
        p = ROOT / rel
        if p.exists():
            story += file_section(p, role, wiring, err)
    doc.build(story)
    return path


LAW_FILES = [
    ("خواسته های جدید پترن ها و قوانین ۱۴ آبان.txt", "قوانین ۱۴ آبان ۱۴۰۵ — آخرین دور"),
    ("دستورات جدید ایجنت ۱۱ آبان .txt", "دستورات ۱۱ آبان ۱۴۰۵"),
    ("قوانین خیلی مهم هندسه و زوم و پترن و ورود و ....txt", "قوانین هندسه/زوم/پترن/ورود"),
    ("قوانین خیلی مهم .txt", "قوانین مهم (نسخهٔ کوتاه‌تر)"),
]


def build_laws():
    path = OUT / "03_laws_bundle.pdf"
    doc = Doc(str(path), "بستهٔ قوانین و ایرادات")
    story = cover("بستهٔ قوانین، هندآف و ایرادات",
                  "۴ فایل کامل  ·  متن اصلی، بدون ویرایش",
                  ["متن فارسی به‌صورت کامل و راست‌به‌چپ",
                   "هر فایل از صفحهٔ نو",
                   "مرجع تطبیق با کد در دو PDF دیگر"])
    up = ROOT.parent / "uploads"
    for name, desc in LAW_FILES:
        p = up / name
        if not p.exists():
            continue
        story += [PageBreak(),
                  Paragraph(fa(desc), ST["h1"]),
                  Paragraph(html.escape(name), ST["bodyltr"]),
                  Spacer(1, 3 * mm)]
        for para in p.read_text(encoding="utf-8", errors="replace").split("\n"):
            if para.strip():
                story.append(Paragraph(fa(para), ST["body"]))
            else:
                story.append(Spacer(1, 2.5 * mm))
    doc.build(story)
    return path


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for fn in (build_detection, build_render, build_laws):
        p = fn()
        print(f"{p}  {p.stat().st_size/1024/1024:.1f} MB")
