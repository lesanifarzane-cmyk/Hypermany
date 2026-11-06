"""تقسیم بستهٔ PDF به قسمت‌های ≤۷۰ صفحه‌ای با شماره‌گذاری.

خروجی (پوشهٔ pdf/):
  01_detection_part1of3.pdf … part3of3.pdf   (هر کدام ≤۷۰ صفحه)
  02_render_part1of2.pdf, part2of2.pdf        (≤۷۰ و ≤۷۰)
  03_laws_bundle.pdf                          (بدون تغییر، ۱۰ صفحه)

هر فایل می‌تواند بین دو قسمت شکسته شود؛ شمارهٔ خط اصلی حفظ می‌شود و در سرصفحهٔ
قسمت بعد نوشته می‌شود «ادامه از خط …».

اجرا: python tools/make_pdf_parts.py
"""
from __future__ import annotations

import ast
import hashlib
import html
import re
import textwrap
from pathlib import Path

import arabic_reshaper
from bidi.algorithm import get_display
from pypdf import PdfReader
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (BaseDocTemplate, Frame, PageBreak, PageTemplate,
                                Paragraph, Spacer, Table, TableStyle)

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT.parent / "pdf"
FONTS = ROOT / "assets" / "fonts"
MAX_PAGES = 70

pdfmetrics.registerFont(TTFont("Vazir", str(FONTS / "Vazirmatn-Regular.ttf")))
pdfmetrics.registerFont(TTFont("VazirB", str(FONTS / "Vazirmatn-Bold.ttf")))
pdfmetrics.registerFontFamily("Vazir", normal="Vazir", bold="VazirB")

_FA_RUN = re.compile(r"[\u0600-\u06FF\u200c\u064b-\u0652]{2,}")
S = getSampleStyleSheet()
ST = {
    "cover": ParagraphStyle("cover", parent=S["Title"], fontName="VazirB",
                            fontSize=22, leading=34, alignment=TA_CENTER),
    "sub": ParagraphStyle("sub", parent=S["Normal"], fontName="Vazir",
                          fontSize=11, leading=18, alignment=TA_CENTER,
                          textColor=colors.HexColor("#444")),
    "h1": ParagraphStyle("h1", parent=S["Heading1"], fontName="VazirB",
                         fontSize=15, leading=24, spaceBefore=6, spaceAfter=6,
                         alignment=TA_RIGHT),
    "h2": ParagraphStyle("h2", parent=S["Heading2"], fontName="VazirB",
                         fontSize=11, leading=18, spaceBefore=6, spaceAfter=3,
                         alignment=TA_RIGHT, textColor=colors.HexColor("#1a3d6d")),
    "body": ParagraphStyle("body", parent=S["Normal"], fontName="Vazir",
                           fontSize=9.4, leading=15.5, alignment=TA_RIGHT),
    "code": ParagraphStyle("code", parent=S["Normal"], fontName="Courier",
                           fontSize=5.4, leading=6.5, alignment=TA_LEFT),
    "code_fa": ParagraphStyle("code_fa", parent=S["Normal"], fontName="Vazir",
                              fontSize=6.0, leading=7.0, alignment=TA_LEFT),
    "filehdr": ParagraphStyle("filehdr", parent=S["Normal"],
                              fontName="Courier-Bold", fontSize=8.6, leading=12,
                              alignment=TA_LEFT, textColor=colors.white),
}


def fa(t: str) -> str:
    return get_display(arabic_reshaper.reshape(t or ""))


def _fa_ratio(line: str) -> float:
    if not line:
        return 0.0
    return sum(1 for c in line if "\u0600" <= c <= "\u06FF") / float(len(line))


def mix_rtl(line: str) -> str:
    if _fa_ratio(line) > 0.80:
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


class Doc(BaseDocTemplate):
    def __init__(self, path, title, footer_fa, **kw):
        super().__init__(path, pagesize=A4, leftMargin=11 * mm, rightMargin=11 * mm,
                         topMargin=13 * mm, bottomMargin=12 * mm, title=title,
                         author="Arena audit", **kw)
        self.footer_fa = footer_fa
        frame = Frame(self.leftMargin, self.bottomMargin, self.width, self.height,
                      id="body")
        self.addPageTemplates([PageTemplate(id="p", frames=[frame],
                                            onPage=self._decorate)])

    def _decorate(self, canv, doc):
        canv.saveState()
        canv.setFont("Vazir", 7)
        canv.setFillColor(colors.HexColor("#888"))
        canv.drawRightString(A4[0] - 11 * mm, 7 * mm,
                             fa(f"{self.footer_fa}  ·  صفحهٔ {doc.page}"))
        canv.setStrokeColor(colors.HexColor("#ddd"))
        canv.line(11 * mm, 10 * mm, A4[0] - 11 * mm, 10 * mm)
        canv.restoreState()


def code_lines(lines, start_no):
    flow = []
    for i, raw in enumerate(lines, start=start_no):
        line = raw.rstrip("\n")
        chunks = textwrap.wrap(line, width=155, drop_whitespace=False,
                               replace_whitespace=False) or [""]
        for j, chunk in enumerate(chunks):
            num = f"{i:>5} | " if j == 0 else " " * 8
            has_fa = bool(_FA_RUN.search(chunk))
            body = mix_rtl(chunk) if has_fa else chunk
            flow.append(Paragraph(html.escape(num + body).replace(" ", "&nbsp;"),
                                  ST["code_fa"] if has_fa else ST["code"]))
    return flow


def function_index(src):
    rows = []
    try:
        tree = ast.parse("\n".join(src))
    except Exception:
        return rows
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            doc = (ast.get_docstring(node) or "").strip().split("\n")[0]
            rows.append((getattr(node, "lineno", 0),
                         "class" if isinstance(node, ast.ClassDef) else "def",
                         node.name, doc[:150]))
    rows.sort()
    return rows


def file_header(rel, total, part_label, extra_fa=""):
    txt = html.escape(mix_rtl(f"{rel}   ·   {total} lines" + (f"   ·   {part_label}"
                                                             if part_label else "")))
    flow = [PageBreak(),
            Table([[Paragraph(txt, ST["filehdr"])]], colWidths=[188 * mm],
                  style=TableStyle([("BACKGROUND", (0, 0), (-1, -1),
                                     colors.HexColor("#1f2d3d")),
                                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4)])),
            Spacer(1, 2 * mm)]
    if extra_fa:
        flow.append(Paragraph(fa(extra_fa), ST["body"]))
        flow.append(Spacer(1, 2 * mm))
    return flow


# ── content lists ───────────────────────────────────────────────────────
DETECT = [
    ("analysis/viva_geometry.py", "هستهٔ هندسه: log OHLC، ATR، Line، fit_patterns، "
     "detect_pivot_patterns، measured_target، choose_view.", "همهٔ خطوط ستاپ و اسپات."),
    ("analysis/pattern_law.py", "قانون مرجع نام‌گذاری: pair_metrics، classify_pair، "
     "common_window، gate_patterns، sync_labels.", "تنها مرجع نام ۱۶ خانواده."),
    ("analysis/patterns16.py", "واژگان ۱۶ خانواده + classify16 + detect_flag_pennant.",
     "نام فارسی/بایاس/سمت ورود."),
    ("analysis/pattern_engine.py", "آشکارساز اصلی دوخطی/پرچم/مستطیل لاین ستاپ‌ها.",
     "خروجی به render_kit و چارت."),
    ("analysis/pattern_naming.py", "تبدیل اسلاگ به نام فارسی و برچسب وضعیت.", "متن پیام."),
    ("analysis/engine_spot.py", "انجین یکپارچهٔ اسپات (analyze).", "مسیر fallback اسپات."),
    ("analysis/engine_perp.py", "انجین یکپارچهٔ پرپ (analyze + BRANDS).", "سطح‌های لاین پرپ."),
    ("analysis/spot_engine.py", "اسکن هشدار اسپات + pattern_commands + چرخهٔ شکست.",
     "منبع کارت‌های اسپات."),
    ("analysis/spot_pattern_engine.py", "تشخیص قدیمی اسپات (کد باقی‌مانده).", "تاریخی."),
    ("analysis/trigger_patterns.py", "الگوهای تریگر تایم‌فریم پایین.", "قوانین ورود."),
    ("analysis/tlbreak.py", "قانون و قرارداد TLBREAK.", "TLBREAK (دست‌نخورده)."),
    ("analysis/techclassic.py", "قانون TECHCLASSIC: قرارداد هندسه، veto، refine، tohom.",
     "TECHCLASSIC."),
    ("analysis/albrox.py", "قانون ALBROX: refine هندسه، lane B، tohom.", "ALBROX."),
    ("analysis/pinval.py", "قانون PINVAL/PINWALL: contract رندر، tohom، تازگی.",
     "PINVAL/PINWALL."),
    ("analysis/setups_v7.py", "لایهٔ شناسایی/غنی‌سازی کاندید و ساخت SignalCandidate.",
     "موتور شناسایی اولیه."),
    ("analysis/setups_experimental.py", "چهار ستاپ اصلی: candidate، ورود/استاپ/تارگت.",
     "منبع سیگنال چهار ستاپ."),
    ("analysis/prebreak_lane.py", "خط هشدار پیش از شکست + render_patterns رویداد.",
     "هشدار اولیه تا تأیید."),
    ("analysis/confirm_r62.py", "قانون تأیید r62 و شرایط کلوز.", "مسیر تأیید."),
    ("analysis/quality_engine.py", "evaluate_confirmation و کیفیت ساختار.", "دروازهٔ تأیید."),
    ("analysis/snapshot_lock.py", "قفل هندسهٔ هشدار (بدون re-fit).", "قانون اسنپ‌شات."),
    ("analysis/candle_counts.py", "جدول تعداد کندل تشخیص/تصویر.", "زوم ثابت."),
    ("analysis/viva_tlbreak.py", "هستهٔ TLBREAK (fit/detect/trade).", "TLBREAK."),
]

RENDER = [
    ("bot/messages_v7.py", "کارت‌ها و چارت اصلی: generate_chart، _spot_alert_view، "
     "_setup_chart_count، _smart_y_window، ارسال‌ها و چرخهٔ پیام.",
     "همهٔ چارت‌های ستاپ و اسپات."),
    ("analysis/render_kit.py", "enrich_render، detect_patterns، extend_lines_to_live.",
     "پل تشخیص به چارت."),
    ("tools/render_spot_cryptocove.py", "رندر اسپات (CryptoCove style).", "اسپات."),
    ("tools/render_perp_white.py", "رندر پیش‌نمایش پرپ.", "ابزار محلی."),
]


def load(path):
    return path.read_text(encoding="utf-8", errors="replace").splitlines()


def segments(files, lines_per_part):
    """Flatten (file → lines) into parts of roughly lines_per_part lines."""
    parts, cur, used = [], [], 0
    for rel, role, wiring in files:
        src = load(ROOT / rel)
        total = len(src)
        start = 0
        while start < total:
            room = lines_per_part - used
            if room <= 60:
                parts.append(cur)
                cur, used = [], 0
                room = lines_per_part
            end = min(total, start + room)
            cur.append({"rel": rel, "src": src, "start": start, "end": end,
                        "total": total, "role": role, "wiring": wiring,
                        "head": start == 0})
            used += end - start
            start = end
            if used >= lines_per_part:
                parts.append(cur)
                cur, used = [], 0
    if cur:
        parts.append(cur)
    return parts


def build_part(path, title, footer, segs, part_no, total_parts, intro=None):
    doc = Doc(str(path), title, footer)
    story = [Spacer(1, 30 * mm),
             Paragraph(fa(title), ST["cover"]), Spacer(1, 4 * mm),
             Paragraph(fa(f"قسمت {part_no} از {total_parts}"), ST["sub"]),
             Spacer(1, 10 * mm),
             Paragraph(fa("محتوای این قسمت:"), ST["h2"])]
    for s in segs:
        rng = f"{s['start']+1}-{s['end']}" if not s["head"] else "full"
        story.append(Paragraph(html.escape(f"{s['rel']}   [{rng}]"), ST["code_fa"]))
    if part_no == 1 and intro:
        story += [PageBreak()] + intro
    for s in segs:
        lbl = "" if s["head"] else f"ادامه از خط {s['start']+1}"
        extra = ""
        if s["head"]:
            extra = f"نقش: {s['role']} — سیم‌کشی: {s['wiring']}"
        story += file_header(s["rel"], s["total"], lbl, extra)
        if s["head"]:
            idx = function_index(s["src"])
            if idx:
                story.append(Paragraph(fa("فهرست تابع‌ها/کلاس‌ها (بر اساس خط فایل)"),
                                       ST["h2"]))
                for ln, kind, name, doc_ in idx:
                    txt = html.escape(mix_rtl(f"{ln:>5}  {kind} {name}"))
                    if doc_:
                        txt += "  —  " + html.escape(mix_rtl(doc_))
                    story.append(Paragraph(txt, ST["code_fa"]))
                story.append(Spacer(1, 2 * mm))
        story += code_lines(s["src"][s["start"]:s["end"]], s["start"] + 1)
    doc.build(story)
    return len(PdfReader(str(path)).pages)


WIRING = [
    ("۱) مسیر ستاپ‌ها", "کشف: setups_experimental → pattern_engine.detect_patterns و "
     "viva_geometry.fit_patterns → pattern_law (نام و اضلاع) → metadata. "
     "رندر: render_kit.enrich_render → messages_v7.generate_chart. "
     "تأیید: quality_engine.evaluate_confirmation + قوانین ستاپ + tohom."),
    ("۲) مسیر اسپات", "spot_engine.scan_spot_alerts → pattern_commands → "
     "build_spot_alert_candidate → generate_chart._spot_alert_view → "
     "tools.render_spot_cryptocove.render. مسیر موازی fallback: engine_spot.analyze."),
    ("۳) انتخابگر جدید", "analysis/pattern_select.py — پیوت همان تایم → جفت‌خط معتبر → "
     "اعتبارسنجی ۱۶ خانواده → حذف خطوط هم‌پوشان → رتبه‌بندی نزدیکی به قیمت → زوم از "
     "اسپن پترن → سمت خوشه. فعلاً فقط evidence در metadata (applied_to_geometry=False)."),
]
ERRORS = [
    ("۱. ترتیب معکوس کشف و زوم", "candle_counts.RENDER_COUNTS تعداد کندل تصویر را ثابت "
     "می‌کند (۱۹۵…۳۰۰) و render_kit روی همان پنجره fit می‌کند → «اول پنجره، بعد پترن»."),
    ("۲. دو آشکارساز برای یک ساختار", "چارت از render_patterns و موتور معامله از fit "
     "خودش؛ شاهد ETH 4h: خط بالای چارت ≈۲۴۵۰ و ورود کارت ۲۲۸۸٫۷۹."),
    ("۳. حذف ساختار توسط گیت‌ها", "pattern_law: common_window کوچک یا span<8 یا "
     "near_break=False → NONE → چارت بی‌خط."),
    ("۴. رگرسیون دور دوم", "مختصات انتخابگر در فضای پنجرهٔ fit بود نه چارت → ۵ چارت از ۶ "
     "بدون خط. برگردانده شد."),
    ("۵. ابزار بدون لنگر لایو", "اسپات اصلاح شد (n−0.5)؛ ستاپ‌ها از ایندکس شکست شروع می‌شوند."),
    ("۶. ارتفاع خوشه", "_smart_y_window همیشه بلوک ۴۰ کندل آخر را وسط می‌چیند؛ سمت شکست "
     "نقشی ندارد."),
    ("۷. سه منبع نام در اسپات", "spot_engine / _spot_alert_view / engine_spot.analyze."),
    ("۸. وابستگی‌ها", "قفل matplotlib<3.11 و نیاز به mplfinance؛ نبودشان چارت بدون کندل."),
]


def intro_flow():
    flow = [Paragraph(fa("نقشهٔ سیم‌کشی"), ST["h1"])]
    for h, b in WIRING:
        flow += [Paragraph(fa(h), ST["h2"]), Paragraph(fa(b), ST["body"]),
                 Spacer(1, 2 * mm)]
    flow += [Paragraph(fa("دلایل خطاها"), ST["h1"])]
    for h, b in ERRORS:
        flow += [Paragraph(fa(h), ST["h2"]), Paragraph(fa(b), ST["body"]),
                 Spacer(1, 2 * mm)]
    return flow


def fit_parts(files, n_parts, title, prefix, footer_prefix, intro=None):
    """Find a lines-per-part that keeps EVERY part ≤ MAX_PAGES."""
    total_lines = sum(len(load(ROOT / f[0])) for f in files)
    guess = int(total_lines / n_parts)
    outs, pages = [], []
    for attempt in range(8):
        segs_all = segments(files, guess)
        if len(segs_all) > n_parts:          # too many parts → fewer, longer
            guess = int(guess * (len(segs_all) / float(n_parts)) * 1.25) + 5
            continue
        if len(segs_all) < n_parts:          # too few parts → shorter
            guess = int(guess * (len(segs_all) / float(n_parts)) * 0.95) - 5
            continue
        pages = []
        outs = []
        for i, segs in enumerate(segs_all, start=1):
            p = OUT / f"{prefix}_part{i}of{n_parts}.pdf"
            n = build_part(p, title, f"{footer_prefix} · قسمت {i} از {n_parts}",
                           segs, i, n_parts, intro if i == 1 else None)
            pages.append(n)
            outs.append(p)
        print(f"  attempt {attempt}: lines/part={guess} pages={pages}")
        if max(pages) <= MAX_PAGES:
            return outs, pages
        # shrink proportionally to the worst offender
        guess = int(guess * (MAX_PAGES / max(pages)) * 0.96)
    return outs, pages


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for stale in OUT.glob("0?_*part*.pdf"):
        stale.unlink()
    print("detection:")
    d, dp = fit_parts(DETECT, 3, "موتورهای تشخیص پترن — ممیزی خط‌به‌خط",
                      "01_detection", "تشخیص پترن", intro_flow())
    print("render:")
    r, rp = fit_parts(RENDER, 2, "موتورهای رندر — ممیزی خط‌به‌خط",
                      "02_render", "رندر ستاپ/اسپات")
    old1, old2 = OUT / "01_detection_engines.pdf", OUT / "02_render_engines.pdf"
    for old in (old1, old2):
        if old.exists():
            old.unlink()
    print("\nنتیجه:")
    for p, n in zip(d, dp):
        print(f"  {p.name}  {n} صفحه  {p.stat().st_size/1024/1024:.2f} MB")
    for p, n in zip(r, rp):
        print(f"  {p.name}  {n} صفحه  {p.stat().st_size/1024/1024:.2f} MB")
    laws = OUT / "03_laws_bundle.pdf"
    if laws.exists():
        print(f"  {laws.name}  {len(PdfReader(str(laws)).pages)} صفحه  "
              f"{laws.stat().st_size/1024/1024:.2f} MB")
