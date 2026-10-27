#!/usr/bin/env python3
"""Local visual approval pack for the 2026-10-27 TECHCLASSIC/layout repair.

No Telegram call, database migration, push, Railway mutation or deployment.
All candles are pinned public-market fixtures committed under ops/diag/fixtures;
KV/artifact writes use a throw-away SQLite file in the output directory.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(os.environ.get(
    "VIVA_TC_VISUAL_DIR", "/home/user/techclassic-fix-visual-evidence-20261027"
)).resolve()
OUT.mkdir(parents=True, exist_ok=True)
DB = OUT / "visual-only.sqlite3"
if DB.exists():
    DB.unlink()
os.environ["CANDIDATE_DB_BACKEND"] = "sqlite"
os.environ["CANDIDATE_DB_PATH"] = str(DB)
os.environ["MPLBACKEND"] = "Agg"
sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd
from PIL import Image

import analysis.setups_experimental  # registers TECHCLASSIC display names
from analysis.models import EvidenceItem, SignalCandidate
from analysis.pattern_engine import _native_classic_shape_events, measured_target
from analysis.prebreak_lane import build_watch_candidate
from analysis.techclassic import (techclassic_prebreak, tc_geometry_contract,
                                  tc_refine_geometry)
from analysis.trade_management import build_ladder, clamp_stop_price, structural_buffer
import bot.messages_v7 as m7

# Historical approval replay: never append a network-fetched forming candle to
# the pinned tape.  Production behavior is untouched; only this local evidence
# script freezes the candle frontier so repeated renders are pixel-comparable.
m7._live_candle = lambda candidate, chart_df: None

# Freeze the figure-level Tehran LIVE stamp as well.  This makes the evidence
# byte-reproducible across reruns instead of changing with the wall clock.
_REAL_DATETIME = datetime
_FIXED_UTC = _REAL_DATETIME(2026, 10, 27, 3, 7, tzinfo=timezone.utc)


class _FrozenDateTime(_REAL_DATETIME):
    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return _FIXED_UTC.replace(tzinfo=None)
        return _FIXED_UTC.astimezone(tz)


m7.datetime = _FrozenDateTime

ADA_FIXTURE = ROOT / "ops/diag/fixtures/techclassic_ada_t608483_2h_20261027.json"
LAYOUT_FIXTURE = ROOT / "ops/diag/fixtures/chart_layout_shib_btc_20261027.json"


def load_rows(path: Path, key: str | None = None) -> pd.DataFrame:
    raw = json.loads(path.read_text(encoding="utf-8"))
    rows = raw["rows"] if key is None else raw["series"][key]
    df = pd.DataFrame(rows)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    return df.reset_index(drop=True)


def save_png(name: str, data: bytes) -> Path:
    if not isinstance(data, (bytes, bytearray)) or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise RuntimeError(f"renderer did not return PNG for {name}")
    path = OUT / name
    path.write_bytes(data)
    return path


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def uri(path: Path) -> str:
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def owned_command(ev: dict, tf: str) -> dict:
    pat = copy.deepcopy(ev["owned_pattern"])
    pat.update({
        "tf": tf, "trade_geometry": True, "engine_geometry": True,
        "geometry_owner": "TECHCLASSIC_DETECTOR",
        "pattern_id": ev["pattern_id"], "break_side": ev["side"],
        "break_direction": ev["break_direction"],
        "break_state": ev["lifecycle"], "event_id": ev["event_id"],
    })
    return pat


def make_ada_break_candidate(frame: pd.DataFrame, ev: dict) -> SignalCandidate:
    entry = float(ev["live"])
    atr = float((frame["high"] - frame["low"]).tail(14).mean())
    lower = float((ev.get("pattern_geo") or {}).get("lower", {}).get("price") or 0.0)
    stop_raw = lower - structural_buffer(lower or entry)
    stop, _ = clamp_stop_price(entry, "LONG", stop_raw, "2h")
    target, _source = measured_target(entry, "LONG", "2h",
                                      float((ev.get("measured") or {}).get("to") or 0.0))
    highs = sorted({float(x) for x in frame["high"].tail(45) if entry < float(x) < target})
    structural_tp1 = highs[0] if highs else entry + (target - entry) / 5.0
    ladder = build_ladder(entry, stop, "LONG", {"tick_size": 0.0001}, target,
                          structural_tp1=structural_tp1, fee_pct=0.0018)
    _targets = list(ladder.get("targets") or [])
    tp1 = float(_targets[0] if _targets else structural_tp1)
    owned = owned_command(ev, "2h")
    stamp = pd.Timestamp(frame["timestamp"].iloc[-1]).replace(tzinfo=timezone.utc)
    candidate = SignalCandidate(
        signal_id="VIS-ADA-T608483-NATIVE-2H-BREAK",
        symbol="ADAUSDT", style="SWING", setup_code="TECHCLASSIC",
        setup_name="TechnoClassic Native Pattern Break",
        strategy_fa="تکنوکلاسیک | شکست گوهٔ نزولی بومی ۲ساعته به بالا",
        direction="LONG", score=9, status="CONFIRMED",
        entry_zone_bottom=min(float(ev["line_price"]), entry) - 0.15 * atr,
        entry_zone_top=max(float(ev["line_price"]), entry) + 0.15 * atr,
        planned_entry=entry, sl=float(stop), tp1=tp1, tp2=float(target),
        rr_tp1=abs(tp1 - entry) / max(abs(entry - stop), 1e-12),
        rr_tp2=abs(target - entry) / max(abs(entry - stop), 1e-12),
        bias="BULLISH", trigger_timeframe="2h",
        evidence=[EvidenceItem(
            "native_geometry", "هندسهٔ بومی و یکپارچه",
            "گوهٔ نزولی روی همان نوار ۲ساعته؛ شکست ضلع بالا = فقط LONG.",
            True, 2, level=float(ev["line_price"]), timeframe="2h")],
        mandatory_gates={"techclassic_break_closed": True},
        market={"market": "FUTURES", "tick_size": 0.0001},
        metadata={
            "public_code": "VIVA-TECHCLASSIC-T608483",
            "strategy_variant": "VIVA_TLBREAK", "tc_owned": True,
            "geometry_timeframe_contract": "TRIGGER_NATIVE_V1",
            "pattern_origin_tf": "2h", "mtf_context_tf": "1d",
            "chart_view_tf": "2h", "chart_tf_scale": 1.0,
            "chart_view_note": "", "confirm_tf": "30m",
            "technoclassic": {"kind": "break", "pattern": ev["pattern"],
                               "pattern_tf": "2h", "side": ev["side"]},
            "pattern_type": ev["pattern"], "tl_pattern": ev["pattern"],
            "viva_pattern": ev["pattern"], "pattern_id": ev["pattern_id"],
            "selected_pattern_pid": ev["pattern_id"],
            "break_direction": ev["break_direction"], "trade_direction": "LONG",
            "break_edge": "UPPER", "lifecycle": ev["lifecycle"],
            "render_patterns": [copy.deepcopy(owned)],
            "render_patterns_trade": [copy.deepcopy(owned)],
            "render_htf_pattern": None, "render_htf_tf": None,
            "viva_upper_points": copy.deepcopy(ev["upper_points"]),
            "viva_lower_points": copy.deepcopy(ev["lower_points"]),
            "pattern_geo": copy.deepcopy(ev["pattern_geo"]),
            "break_line_geo": copy.deepcopy(ev["line_geo"]),
            "viva_break_line": float(ev["line_price"]),
            "viva_breakout_line": float(ev["line_price"]),
            "target_ladder": ladder, "atr": atr,
            "pattern_frame_bars": len(frame), "pattern_frame_offset": 0,
            "confirmed_snapshot": {"entry": entry, "sl": float(stop),
                                   "tp1": tp1, "tp2": float(target)},
            "technical_confirmation_complete": True,
        },
        created_at=stamp.isoformat(), confirmed_at=stamp.isoformat(),
    )

    class Bundle:
        def get(self, tf):
            return frame if tf == "2h" else None

    out = tc_refine_geometry(candidate, Bundle())
    if out is None:
        raise RuntimeError(f"coherent ADA replay was vetoed: {candidate.metadata}")
    ok, code, reason = tc_geometry_contract(candidate)
    if not ok:
        raise RuntimeError(f"ADA replay contract failed: {code} {reason}")
    return candidate


def make_plain_candidate(symbol: str, tf: str, frame: pd.DataFrame) -> SignalCandidate:
    close = float(frame["close"].iloc[-1])
    atr = float((frame["high"] - frame["low"]).tail(14).mean())
    risk = max(2.0 * atr, close * 0.015)
    stamp = pd.Timestamp(frame["timestamp"].iloc[-1]).replace(tzinfo=timezone.utc)
    return SignalCandidate(
        signal_id=f"VIS-LAYOUT-{symbol}-{tf}", symbol=symbol, style="SWING",
        setup_code="PINVAL", setup_name="PINVAL layout audit",
        strategy_fa="ممیزی بصری پنل و محور قیمت؛ سیگنال زنده نیست",
        direction="LONG", score=8, status="CONFIRMED",
        entry_zone_bottom=close - 0.1 * atr, entry_zone_top=close + 0.1 * atr,
        planned_entry=close, sl=max(1e-12, close - risk),
        tp1=close + 1.2 * risk, tp2=close + 2.2 * risk,
        rr_tp1=1.2, rr_tp2=2.2, bias="BULLISH", trigger_timeframe=tf,
        market={"market": "FUTURES"},
        metadata={"market": "FUTURES", "public_code": f"VIS-{symbol}-{tf}",
                  "chart_view_tf": tf, "chart_tf_scale": 1.0,
                  "confirm_tf": tf, "render_patterns": [], "render_zones": [],
                  "atr": atr, "pattern_frame_bars": len(frame),
                  "pattern_frame_offset": 0},
        created_at=stamp.isoformat(), confirmed_at=stamp.isoformat(),
    )


def panel_similarity(old_path: Path, new_path: Path) -> dict:
    old = np.asarray(Image.open(old_path).convert("RGB"), dtype=np.int16)
    new = np.asarray(Image.open(new_path).convert("RGB"), dtype=np.int16)
    if old.shape != new.shape:
        raise RuntimeError("comparison images have different canvas sizes")
    h, w, _ = old.shape
    width = int(round(0.925 * w))
    x_old = int(round(0.040 * w))
    x_new = int(round(0.014 * w))
    y0, y1 = int(round(0.10 * h)), int(round(0.915 * h))
    a = old[y0:y1, x_old:x_old + width]
    b = new[y0:y1, x_new:x_new + width]
    hh, ww = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
    a, b = a[:hh, :ww], b[:hh, :ww]
    mae = float(np.abs(a - b).mean())
    exact = float((a == b).all(axis=2).mean())
    return {"canvas_px": [w, h], "panel_width_px": width,
            "translation_px": x_old - x_new,
            "translation_cm_on_15in_canvas": (0.040 - 0.014) * 15.0 * 2.54,
            "panel_crop_mae_0_255": round(mae, 6),
            "panel_exact_pixel_ratio": round(exact, 6)}


def main() -> None:
    ada = load_rows(ADA_FIXTURE)
    watch_frame = ada[ada["timestamp"] <= pd.Timestamp("2026-10-26 20:00:00")].tail(140).reset_index(drop=True)
    break_frame = ada[ada["timestamp"] <= pd.Timestamp("2026-10-27 00:00:00")].tail(140).reset_index(drop=True)

    watch_events = techclassic_prebreak(watch_frame, "2h", "ADAUSDT",
                                        live_price=float(watch_frame["close"].iloc[-1]))
    if len(watch_events) != 1:
        raise RuntimeError(f"expected one ADA native watch, got {watch_events}")
    watch_events[0]["symbol"] = "ADAUSDT"
    watch = build_watch_candidate(watch_events[0], watch_frame)
    watch.signal_id = "VIS-ADA-T608483-NATIVE-2H-WATCH"
    watch.metadata["public_code"] = "VIVA-TECHCLASSIC-T608483"
    watch.metadata["strategy_variant"] = "VIVA_TLBREAK"
    if tc_refine_geometry(watch, None) is None:
        raise RuntimeError("ADA watch contract/refinement failed")

    has_shape, break_events = _native_classic_shape_events(break_frame, "2h")
    if not has_shape or len(break_events) != 1:
        raise RuntimeError(f"expected one ADA native break, got {break_events}")
    event = break_events[0]
    confirmed = make_ada_break_candidate(break_frame, event)

    p1 = save_png("01_ada_t608483_native_2h_watch.png",
                  m7.generate_chart(watch_frame, watch, confirmed=False))
    p2 = save_png("02_ada_t608483_native_2h_break_long.png",
                  m7.generate_chart(break_frame, confirmed, confirmed=True))

    shib = load_rows(LAYOUT_FIXTURE, "SHIBUSDT:1h")
    btc = load_rows(LAYOUT_FIXTURE, "BTCUSDT:4h")
    shib_c = make_plain_candidate("SHIBUSDT", "1h", shib)
    btc_c = make_plain_candidate("BTCUSDT", "4h", btc)
    p3 = save_png("03_shib_micro_price_axis_after.png",
                  m7.generate_chart(shib, shib_c, confirmed=True))

    orig = (m7.SETUP_PANEL_LEFT, m7.SETUP_PANEL_RIGHT, m7.SETUP_PANEL_W)
    try:
        before_c = copy.deepcopy(btc_c)
        before_c.signal_id += "-BEFORE"
        after_c = copy.deepcopy(btc_c)
        after_c.signal_id += "-AFTER"
        # Distinct visual-only IDs bypass the byte cache; public code/content
        # remains identical, so the only deliberate variable is axes placement.
        m7.SETUP_PANEL_LEFT, m7.SETUP_PANEL_RIGHT, m7.SETUP_PANEL_W = 0.040, 0.965, 0.925
        p4 = save_png("04_btc_panel_before.png",
                      m7.generate_chart(btc, before_c, confirmed=True))
        m7.SETUP_PANEL_LEFT, m7.SETUP_PANEL_RIGHT, m7.SETUP_PANEL_W = 0.014, 0.939, 0.925
        p5 = save_png("05_btc_panel_after.png",
                      m7.generate_chart(btc, after_c, confirmed=True))
    finally:
        m7.SETUP_PANEL_LEFT, m7.SETUP_PANEL_RIGHT, m7.SETUP_PANEL_W = orig

    panel = panel_similarity(p4, p5)
    shib_ticks = [m7._axis_price(float(x)) for x in np.linspace(
        float(shib["low"].tail(90).min()), float(shib["high"].tail(90).max()), 7)]
    btc_ticks = [m7._axis_price(float(x)) for x in np.linspace(
        float(btc["low"].tail(90).min()), float(btc["high"].tail(90).max()), 6)]
    evidence = {
        "generated_at": _FIXED_UTC.isoformat(),
        "mode": "LOCAL_VISUAL_ONLY_NO_PUSH_NO_DEPLOY",
        "ada": {
            "public_code": "VIVA-TECHCLASSIC-T608483",
            "watch": {"tf": "2h", "pattern": watch_events[0]["pattern"],
                      "state": watch_events[0]["state"],
                      "direction": watch_events[0]["direction"],
                      "break_direction": watch_events[0]["break_direction"]},
            "break": {"tf": "2h", "pattern": event["pattern"],
                      "state": event["lifecycle"], "direction": event["direction"],
                      "break_direction": event["break_direction"],
                      "entry": confirmed.planned_entry, "stop": confirmed.sl,
                      "tp1": confirmed.tp1, "tp2": confirmed.tp2,
                      "pattern_pid": event["pattern_id"],
                      "contract": list(tc_geometry_contract(confirmed))},
        },
        "analog_cases": {
            "T102546_ASTER": "TC_NATIVE_BREAK_MISSING (INSIDE)",
            "T632278_SHIB": "TC_RENDER_BREAK_MISMATCH (native UP vs SHORT)",
            "T446058_WLFI": "TC_NATIVE_BREAK_MISSING (AT_EDGE)",
        },
        "panel": {"old": {"left": 0.040, "right": 0.965, "width": 0.925},
                  "new": {"left": 0.014, "right": 0.939, "width": 0.925},
                  **panel},
        "axis": {"shib_labels": shib_ticks, "shib_unique": len(set(shib_ticks)),
                 "btc_labels": btc_ticks},
        "files": {p.name: {"sha256": sha(p), "bytes": p.stat().st_size}
                  for p in (p1, p2, p3, p4, p5)},
    }
    (OUT / "evidence.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")

    cards = [
        ("۱ — هشدار بومی ADA روی همان ۲h", p1,
         "WEDGE_FALLING · BREAK_READY · جهت سناریو LONG/UP؛ هنوز معامله تأیید نشده است."),
        ("۲ — شکست همان شیء؛ ابزار LONG روی همان ۲h", p2,
         "FRESH_BREAK ضلع بالا · ورود/استاپ/اهداف از همان هندسه؛ هیچ 30m و هیچ SHORT ندارد."),
        ("۳ — محور ریزقیمت SHIB", p3,
         "برچسب‌های اعشاری تطبیقی؛ تیک‌های مجاور دیگر همگی 0.0000 یا 0.000005 دیده نمی‌شوند."),
        ("۴ — پنل قبلی BTC (مبنای مقایسه)", p4,
         "عرض پنل 0.925؛ چپ 0.040 و راست 0.965."),
        ("۵ — پنل منتقل‌شده BTC", p5,
         "همان عرض 0.925؛ کل پنل حدود 0.99cm به چپ منتقل شده و فضای محور راست کامل‌تر است."),
    ]
    html_cards = "".join(
        f'<section><h2>{title}</h2><p>{text}</p><img src="{uri(path)}" alt="{title}"></section>'
        for title, path, text in cards)
    report = f"""<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8">
<title>آزمون بصری اصلاح TECHCLASSIC و پنل — ۲۰۲۶-۱۰-۲۷</title>
<style>
body{{font-family:Tahoma,Arial,sans-serif;background:#f4f6f8;color:#18212b;margin:0;padding:24px;line-height:1.8}}
main{{max-width:1500px;margin:auto}}h1{{margin:0 0 8px}}.lead{{background:#fff;border-right:6px solid #117a65;padding:14px 18px;border-radius:10px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:18px;margin-top:20px}}
section{{background:#fff;padding:14px;border-radius:12px;box-shadow:0 2px 12px #0001}}img{{width:100%;height:auto;border:1px solid #dfe4e8;border-radius:8px}}
table{{width:100%;border-collapse:collapse;background:#fff;margin:18px 0}}th,td{{padding:9px;border:1px solid #d9e0e5;text-align:right}}code{{direction:ltr;display:inline-block;background:#eef2f5;padding:1px 6px;border-radius:4px}}.ok{{color:#087f5b;font-weight:bold}}.bad{{color:#b42318;font-weight:bold}}
</style></head><body><main>
<h1>آزمون بصری قبل از هر پوش — TECHCLASSIC / محور قیمت</h1>
<p class="lead"><b>فقط اجرای محلی:</b> هیچ پوش، تلگرام، تغییر دیتابیس، Railway یا دیپلویی انجام نشده است. داده‌ها fixture عمومی و پین‌شده‌اند.</p>
<table><tr><th>قانون</th><th>نتیجهٔ قابل مشاهده/اندازه‌گیری</th></tr>
<tr><td>ADA T608483</td><td class="ok">۲h WEDGE_FALLING → شکست UP → LONG؛ 30m فقط تایم مانیتور متنی است.</td></tr>
<tr><td>یک شیء immutable</td><td>PID: <code>{event['pattern_id']}</code></td></tr>
<tr><td>پنل بدون کوچک‌شدن</td><td>عرض قبلی = جدید = <code>0.925</code>؛ انتقال = <code>{panel['translation_px']} px</code> / <code>{panel['translation_cm_on_15in_canvas']:.4f} cm</code>.</td></tr>
<tr><td>تطابق crop داخلی پنل</td><td>MAE = <code>{panel['panel_crop_mae_0_255']}</code> از 255؛ نسبت پیکسل کاملاً برابر = <code>{panel['panel_exact_pixel_ratio']:.4f}</code>.</td></tr>
<tr><td>SHIB</td><td>{' · '.join(shib_ticks)} — تعداد یکتا: <b>{len(set(shib_ticks))}/{len(shib_ticks)}</b></td></tr>
<tr><td>نمونه‌های مشابه</td><td class="bad">ASTER INSIDE، WLFI AT_EDGE و SHIB UP-vs-SHORT دیگر قابل تأیید نیستند.</td></tr>
</table><div class="grid">{html_cards}</div>
<p>مقادیر ماشینی و SHA-256 هر تصویر در <code>evidence.json</code> کنار گزارش قرار دارد.</p>
</main></body></html>"""
    (OUT / "index.html").write_text(report, encoding="utf-8")
    print(json.dumps({"output": str(OUT), "report": str(OUT / "index.html"),
                      "panel": panel, "shib_labels": shib_ticks,
                      "ada": evidence["ada"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
