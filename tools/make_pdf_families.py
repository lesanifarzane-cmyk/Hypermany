"""بستهٔ PDF خانواده‌به‌خانوادهٔ موتورها (هر فایل ≤۸۰ صفحه) + JSON کدها.

خروجی در /home/user/pdf/:
    01_CORE_geometry_law.pdf     02_CORE_detector.pdf
    03_PINVAL_engines.pdf        04_TLBREAK_engines.pdf
    05_TECHCLASSIC_engines.pdf   06_ALBROX_engines.pdf
    07_SPOT_engines*.pdf         08_SETUP_chain.pdf
    09_RENDER_kit.pdf            10_MESSAGES_v7_partNoM.pdf
    11_CODE_BUNDLE.json          (همهٔ کدها: path/lines/sha256/content)

اجرا: python tools/make_pdf_families.py
"""
from __future__ import annotations

import hashlib
import html
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pypdf import PdfReader  # noqa: E402
from reportlab.lib.units import mm  # noqa: E402
from reportlab.platypus import Paragraph, Spacer  # noqa: E402

from tools.make_pdf_parts import (ST, Doc, code_lines, fa, file_header,  # noqa: E402
                                  function_index, mix_rtl)

OUT = ROOT.parent / "pdf"
MAX_PAGES = 80

# ── خانواده‌ها ──────────────────────────────────────────────────────────
FAMILIES: list[dict] = [
    {
        "key": "CORE_geometry_law",
        "title": "هستهٔ مشترک — هندسه، قانون名稱 و واژگان ۱۶ پترن",
        "note": "این هسته، ورودی مشترک هر پنج ستاپ و اسپات است: هر تغییری در این "
                "فایل‌ها روی همهٔ خانواده‌ها اثر می‌گذارد.",
        "files": [
            ("analysis/viva_geometry.py", "هستهٔ هندسه: OHLC روی محور لگاریتمی، ATR، "
             "Line، fit_patterns، detect_pivot_patterns، measured_target، choose_view.",
             "زوم و اضلاع همهٔ ستاپ‌ها و اسپات."),
            ("analysis/pattern_law.py", "قانون مرجع: pair_metrics، classify_pair، "
             "common_window، gate_patterns، near_break، sync_labels.",
             "تنها مرجع نام و اعتبار ۱۶ خانواده."),
            ("analysis/patterns16.py", "واژگان ۱۶ خانواده + classify16 + "
             "detect_flag_pennant.", "نام فارسی/بایاس/سمت ورود."),
            ("analysis/pattern_naming.py", "تبدیل اسلاگ به نام فارسی و برچسب وضعیت.",
             "متن پیام و کپشن."),
        ],
    },
    {
        "key": "CORE_detector",
        "title": "هستهٔ مشترک — آشکارساز ۱۶ پترن و انتخاب‌گر",
        "note": "آشکارساز واقعیِ ستاپ‌ها. شاهدِ «همهٔ ستاپ‌ها شبیه هم شده‌اند»: هر چهار "
                "کد ستاپ همین یک آشکارساز را صدا می‌زنند.",
        "files": [
            ("analysis/pattern_engine.py", "آشکارساز اصلی: fit دوخطی، پرچم/پنانت، "
             "مستطیل، constructed/refined، رویداد BREAK/TOUCH، counter-doctrine.",
             "خروجی به render_kit و به همهٔ ستاپ‌ها."),
            ("analysis/pattern_select.py", "انتخاب‌گر: پیوت همان تایم → جفت‌خط معتبر → "
             "اعتبارسنجی ۱۶ خانواده → حذف هم‌پوشان → رتبه‌بندی نزدیکی به قیمت → "
             "زوم از اسپن پترن → سمت خوشه. (فعلاً evidence-only)",
             "applied_to_geometry=False."),
            ("analysis/candle_counts.py", "جدول تعداد کندل تشخیص/رندر هر تایم.",
             "زوم ثابت — نباید با زوم ستاپ قاطی شود."),
            ("analysis/models.py", "SignalCandidate و EvidenceItem (قرارداد داده).",
             "کل زنجیره."),
        ],
    },
    {
        "key": "PINVAL_engines",
        "title": "خانوادهٔ PINVAL / PINWALLQ — موتور اختصاصی",
        "note": "PINVAL تنها ستاپی است که ناحیهٔ عرضه/تقاضا در تأییدش نقش دارد. "
                "موتور تأیید مشترک (quality_engine) هم در همین فایل آمده چون قرارداد "
                "PINVAL داخل آن اجرا می‌شود.",
        "files": [
            ("analysis/pinval.py", "قانون PINVAL: contract رندر، tohom، تازگی، "
             "entry2 پین‌وال، ناحیهٔ تأییدکننده.", "خانوادهٔ پین‌وال."),
            ("analysis/quality_engine.py", "evaluate_confirmation + گیت‌های کلوز/ناحیه + "
             "fast-lane + pure-break + deep-pullback.", "تأیید همهٔ ستاپ‌ها."),
        ],
    },
    {
        "key": "TLBREAK_engines",
        "title": "خانوادهٔ TLBREAK — موتور اختصاصی",
        "note": "TLBREAK: ناحیه هرگز تأیید را عقب نمی‌اندازد (zones_may_gate=False).",
        "files": [
            ("analysis/tlbreak.py", "قانون و قرارداد TLBREAK: هندسه، خروجی، "
             "zone lane.", "خانوادهٔ تی‌ال‌بریک."),
            ("analysis/viva_tlbreak.py", "هستهٔ TLBREAK: fit_validated_line، "
             "structure_score، detect/trade.", "خط تریگر تی‌ال‌بریک."),
            ("analysis/viva_tlbreak_state.py", "وضعیت چرخهٔ TLBREAK (سینگلتون).",
             "حالت هشدار/تأیید."),
        ],
    },
    {
        "key": "TECHCLASSIC_engines",
        "title": "خانوادهٔ TECHCLASSIC — موتور اختصاصی",
        "note": "TECHCLASSIC: tc_clean، refine هندسه، veto قدیمی، tohom.",
        "files": [
            ("analysis/techclassic.py", "قانون TECHCLASSIC: refine، veto، tohom، "
             "مسیر تأیید خط.", "خانوادهٔ تکنوکلاسیک."),
        ],
    },
    {
        "key": "ALBROX_engines",
        "title": "خانوادهٔ ALBROX — موتور اختصاصی",
        "note": "ALBROX: lane B + own-only zone. از ۱۴ آبان در pure-break هم قرار "
                "می‌گیرد اگر خط روند/پترن داشته باشد.",
        "files": [
            ("analysis/albrox.py", "قانون ALBROX: refine هندسه، lane B، tohom، "
             "zone own-only.", "خانوادهٔ آلبروکس."),
        ],
    },
    {
        "key": "SPOT_engines",
        "title": "خانوادهٔ اسپات — همهٔ موتورهای اسپات",
        "note": "مسیر اسپات کاملاً جدا از چهار ستاپ: scan_spot_alerts → "
                "build_spot_alert_candidate → رندر اسپات. اسپات ناحیه رسم نمی‌کند "
                "و ابزار لانگ/شورت ندارد.",
        "files": [
            ("analysis/spot_engine.py", "انجین اسپات: SPOT_TRIGGERS، stage ladder "
             "(TOUCH/NEAR_BREAK/BREAK)، _structural_high/low، box target، "
             "scan_spot_alerts، build_spot_alert_candidate.", "کل مسیر اسپات."),
            ("analysis/engine_spot.py", "انجین یکپارچهٔ اسپات (analyze) — مسیر "
             "fallback.", "اسپات."),
            ("analysis/spot_pattern_engine.py", "آشکارساز قدیمی اسپات (کد باقی‌مانده "
             "برای سازگاری).", "تاریخی."),
            ("tools/render_spot_cryptocove.py", "رندر اسپات (CryptoCove style): پنجره، "
             "باکس هدف، لیبل درصد، پیل قیمت، جدول ورود/خروج.", "خروجی تصویری اسپات."),
            ("analysis/trigger_patterns.py", "الگوهای تریگر تایم پایین (تأیید).",
             "همهٔ مسیرهای تأیید."),
        ],
    },
    {
        "key": "SETUP_chain",
        "title": "زنجیرهٔ چهار ستاپ — شناسایی، کاندید، تأیید، هشدار زودهنگام",
        "note": "این‌جا همان جایی است که چهار ستاپ به یک خروجی مشترک می‌رسند؛ علت "
                "«شبیه هم شدن ستاپ‌ها» در همین دو فایل اول قابل ردیابی است.",
        "files": [
            ("analysis/setups_v7.py", "لایهٔ شناسایی/غنی‌سازی کاندید و ساخت "
             "SignalCandidate.", "ورودی همهٔ ستاپ‌ها."),
            ("analysis/setups_experimental.py", "پیاده‌سازی چهار ستاپ: candidate، "
             "ورود/استاپ/تارگت، _fit_channel_line.", "چهار ستاپ اصلی."),
            ("analysis/prebreak_lane.py", "خط هشدار پیش از شکست + render_patterns "
             "رویداد.", "هشدار تا تأیید."),
            ("analysis/confirm_r62.py", "قانون تأیید r62، CONFIRM_LADDER، "
             "TOHOM_SUB_OF_CONFIRM.", "مسیر تأیید."),
        ],
    },
    {
        "key": "RENDER_kit",
        "title": "پل تشخیص→رندر (render_kit) + ابزارهای پیش‌نمایش",
        "note": "render_kit تنها نقطه‌ای است که هندسهٔ آشکارساز به دستورهای رسم "
                "تبدیل می‌شود؛ هر ناسازگاری مختصات (دور دوم) ریشه‌اش همین‌جاست.",
        "files": [
            ("analysis/render_kit.py", "enrich_render، detect_patterns، "
             "extend_lines_to_live، line_y، pattern_select evidence.",
             "ورودی رسم همهٔ چارت‌ها."),
            ("tools/render_perp_white.py", "رندر پیش‌نمایش پرپ (ابزار محلی).",
             "ابزار توسعه."),
            ("analysis/fa_text.py", "شکل‌دهی فارسی برای چارت.", "همهٔ رندرها."),
        ],
    },
    {
        "key": "MESSAGES_v7",
        "title": "کارت‌ها و چارت اصلی تلگرام (messages_v7)",
        "note": "بزرگ‌ترین فایل پروژه (۱۱٬۳۰۰+ خط): generate_chart، _spot_alert_view، "
                "_setup_chart_count، _smart_y_window، پیام‌های تأیید و چرخهٔ ارسال. "
                "به دو قسمت ≤۸۰ صفحه شکسته شده است.",
        "files": [
            ("bot/messages_v7.py", "کارت‌ها و چارت اصلی: generate_chart، "
             "_spot_alert_view، _setup_chart_count، _smart_y_window، build_confirmed_message، "
             "_tf_channel_text، ارسال‌ها.", "همهٔ چارت‌ها و پیام‌ها."),
        ],
    },
]

WIRING_NOTE = {
    "PINVAL_engines": "قرارداد: zones_may_gate=True (ناحیه در تأیید نقش دارد).",
    "TLBREAK_engines": "قرارداد: zones_may_gate=False.",
    "TECHCLASSIC_engines": "قرارداد: zones_may_gate=False + tc_clean.",
    "ALBROX_engines": "قرارداد: zones own-only + pure-break از ۱۴ آبان.",
    "SPOT_engines": "قرارداد: هیچ ناحیه‌ای رسم نمی‌شود؛ باکس فقط در بریک.",
}


def _load(rel: str) -> list[str]:
    return (ROOT / rel).read_text(encoding="utf-8", errors="replace").splitlines()


def _segments(files, lines_per_part):
    parts, cur, used = [], [], 0
    for rel, role, wiring in files:
        src = _load(rel)
        total, start = len(src), 0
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


def _build(path, title, footer, segs, part_no, total_parts, fam):
    doc = Doc(str(path), title, footer)
    story = [Spacer(1, 26 * mm), Paragraph(fa(title), ST["cover"])]
    if total_parts > 1:
        story += [Spacer(1, 3 * mm),
                  Paragraph(fa(f"قسمت {part_no} از {total_parts}"), ST["sub"])]
    story += [Spacer(1, 8 * mm)]
    if fam.get("note"):
        story += [Paragraph(fa(fam["note"]), ST["body"]), Spacer(1, 3 * mm)]
    if WIRING_NOTE.get(fam["key"]):
        story += [Paragraph(fa(WIRING_NOTE[fam["key"]]), ST["body"]),
                  Spacer(1, 3 * mm)]
    story += [Paragraph(fa("محتوای این قسمت:"), ST["h2"])]
    for s in segs:
        rng = f"{s['start'] + 1}-{s['end']}" if not s["head"] else "full"
        story.append(Paragraph(html.escape(f"{s['rel']}   [{rng}]"), ST["code_fa"]))
    for s in segs:
        lbl = "" if s["head"] else f"ادامه از خط {s['start'] + 1}"
        extra = f"نقش: {s['role']} — سیم‌کشی: {s['wiring']}" if s["head"] else ""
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


def build_family(idx: int, fam: dict) -> list[tuple[Path, int]]:
    total_lines = sum(len(_load(f[0])) for f in fam["files"])
    guess = max(1200, int(total_lines / max(1, math.ceil(total_lines / 6200))))
    done: list[tuple[Path, int]] = []
    for _attempt in range(8):
        segs_all = _segments(fam["files"], guess)
        pages, outs = [], []
        for i, segs in enumerate(segs_all, start=1):
            name = (f"{idx:02d}_{fam['key']}.pdf" if len(segs_all) == 1
                    else f"{idx:02d}_{fam['key']}_part{i}of{len(segs_all)}.pdf")
            p = OUT / name
            n = _build(p, fam["title"], f"{fam['title'][:38]}", segs, i,
                       len(segs_all), fam)
            pages.append(n)
            outs.append(p)
        if max(pages) <= MAX_PAGES:
            return list(zip(outs, pages))
        guess = int(guess * (MAX_PAGES / max(pages)) * 0.94)
        done = list(zip(outs, pages))
    return done


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for stale in OUT.glob("*.pdf"):
        stale.unlink()
    rows = []
    for i, fam in enumerate(FAMILIES, start=1):
        got = build_family(i, fam)
        for p, n in got:
            rows.append((p.name, n, p.stat().st_size / 1024 / 1024))
            print(f"  {p.name:<42} {n:>3} pages  {rows[-1][2]:.2f} MB")

    # ── JSON: همهٔ کدها ────────────────────────────────────────────────
    bundle = {"generated": "2026-11-06", "branch": "audit-release",
              "note_fa": "کد کامل موتورهای تشخیص/تأیید/رندر، خانواده‌به‌خانواده.",
              "files": []}
    seen = set()
    for fam in FAMILIES:
        for rel, role, wiring in fam["files"]:
            if rel in seen:
                continue
            seen.add(rel)
            txt = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
            bundle["files"].append({
                "family": fam["key"], "path": rel, "role_fa": role,
                "wiring_fa": wiring, "lines": len(txt.splitlines()),
                "chars": len(txt),
                "sha256": hashlib.sha256(txt.encode("utf-8")).hexdigest(),
                "content": txt})
    jp = OUT / "11_CODE_BUNDLE.json"
    jp.write_text(json.dumps(bundle, ensure_ascii=False, indent=1),
                  encoding="utf-8")
    print(f"  {jp.name:<42} {len(bundle['files']):>3} files  "
          f"{jp.stat().st_size / 1024 / 1024:.2f} MB")
    (OUT / "INDEX.json").write_text(json.dumps(
        {"pdfs": [{"file": n, "pages": p, "mb": round(m, 2)} for n, p, m in rows],
         "json": jp.name, "files_in_bundle": len(bundle["files"])},
        ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
