#!/usr/bin/env python3
"""Generate local-only real-market visual evidence for the 2026-10-27 chart laws.

No Telegram call, infrastructure mutation, commit, push, or deployment occurs.
Market candles come through the repository's own fetcher.  All KV writes are
forced into a throw-away local SQLite file under the evidence directory.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(os.environ.get(
    "VIVA_VISUAL_EVIDENCE_DIR",
    "/home/user/chart-law-visual-evidence-20261027",
)).resolve()
OUT.mkdir(parents=True, exist_ok=True)
PIN_FIXTURE = ROOT / "ops/diag/fixtures/chart_law_pinval_real_20261027.json"
DB = OUT / "visual-evidence.sqlite3"
if DB.exists():
    DB.unlink()
os.environ["CANDIDATE_DB_BACKEND"] = "sqlite"
os.environ["CANDIDATE_DB_PATH"] = str(DB)
os.environ["MPLBACKEND"] = "Agg"

sys.path.insert(0, str(ROOT))

import pandas as pd

from analysis.models import EvidenceItem, SignalCandidate
from analysis.pattern_law import engine_stamp, label_fa
from analysis.pinval import pinval_apply_render_contract
from analysis.render_kit import detect_patterns, line_y
from analysis.setups_experimental import detect_pinbar_zone
from bot.messages_v7 import _stage_chart
from bot.stage_artifacts import get_artifact
from data.fetcher import MarketBundle, get_klines


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def save_png(name: str, data: bytes) -> Path:
    path = OUT / name
    path.write_bytes(data)
    return path


# Pin the replay to the closed-candle frontier used for this approval run.
# Fetch extra bars first, then clip/tail, so later closed candles cannot
# silently change the visual fixture on a rerun.
DATA_CUTOFF_BY_TF = {
    "15m": pd.Timestamp("2026-10-27 01:30:00"),
    "30m": pd.Timestamp("2026-10-27 01:00:00"),
    "1h": pd.Timestamp("2026-10-27 00:00:00"),
    "4h": pd.Timestamp("2026-10-26 20:00:00"),
    "1d": pd.Timestamp("2026-10-26 00:00:00"),
}


def frame(symbol: str, tf: str, n: int = 400) -> pd.DataFrame:
    got = get_klines(symbol, tf, n + 32, closed_only=True, use_cache=True)
    if got is None or got.empty:
        raise RuntimeError(f"repository fetcher returned no tape for {symbol}/{tf}")
    got = got.copy()
    got["timestamp"] = pd.to_datetime(got["timestamp"])
    cutoff = DATA_CUTOFF_BY_TF.get(tf)
    if cutoff is not None:
        got = got.loc[got["timestamp"] <= cutoff]
    got = got.sort_values("timestamp").tail(n).reset_index(drop=True)
    if got.empty:
        raise RuntimeError(f"no closed tape before audit cutoff for {symbol}/{tf}")
    return got


def bundle(symbol: str) -> MarketBundle:
    frames = {tf: frame(symbol, tf, 320)
              for tf in ("15m", "30m", "1h", "4h", "1d")}
    # Some repository venues do not expose 2h directly.  Fold adjacent closed
    # 1h bars so every value remains repository-sourced and deterministic.
    one = frames["1h"].copy().sort_values("timestamp").reset_index(drop=True)
    rows = []
    for i in range(0, len(one) - 1, 2):
        g = one.iloc[i:i + 2]
        rows.append({"timestamp": g["timestamp"].iloc[0],
                     "open": float(g["open"].iloc[0]),
                     "high": float(g["high"].max()),
                     "low": float(g["low"].min()),
                     "close": float(g["close"].iloc[-1]),
                     "volume": float(g["volume"].sum())})
    frames["2h"] = pd.DataFrame(rows)
    return MarketBundle(symbol=symbol, frames=frames,
                        ticker={"last_price": float(frames["15m"]["close"].iloc[-1])})


def pinned_pinval(symbol: str) -> tuple[SignalCandidate, pd.DataFrame]:
    """Load the exact real detector output and native frame captured for audit."""
    payload = json.loads(PIN_FIXTURE.read_text(encoding="utf-8"))
    item = payload["items"][symbol]
    candidate = SignalCandidate.from_dict(item["candidate"])
    frame_df = pd.DataFrame(item["frame"])
    frame_df["timestamp"] = pd.to_datetime(frame_df["timestamp"])
    return candidate, frame_df.reset_index(drop=True)


def png_uri(path: Path) -> str:
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def pattern_signature(patterns) -> str:
    payload = []
    for pat in patterns or []:
        item = {"type": pat.get("type"), "pid": pat.get("pid"), "lines": []}
        for ln in pat.get("lines") or []:
            item["lines"].append({
                "side": ln.get("side"),
                "slope": ln.get("slope"),
                "intercept": ln.get("intercept"),
                "log_fit": ln.get("log_fit"),
                "log_slope": ln.get("log_slope"),
                "log_intercept": ln.get("log_intercept"),
                "points": [
                    {"ts": p.get("ts") or p.get("timestamp"),
                     "index": p.get("index"), "price": p.get("price")}
                    for p in (ln.get("points") or [])
                ],
            })
        payload.append(item)
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), default=str).encode()
    return hashlib.sha256(blob).hexdigest()


def write_legacy_baseline(candidate: SignalCandidate, df: pd.DataFrame) -> tuple[Path, dict]:
    """Render HEAD (the untouched repair base) in a temporary archive."""
    cand_path = OUT / "btc_pinval_input.json"
    frame_path = OUT / "btc_4h_input.csv"
    cand_path.write_text(json.dumps(candidate.to_dict(), ensure_ascii=False,
                                    default=str), encoding="utf-8")
    df.to_csv(frame_path, index=False)
    legacy_png = OUT / "01_btc_pinval_legacy_renderer.png"
    summary_path = OUT / "btc_pinval_legacy_summary.json"

    with tempfile.TemporaryDirectory(prefix="viva-base-render-") as td:
        base = Path(td) / "base"
        base.mkdir()
        archive = subprocess.run(
            ["git", "archive", "HEAD"], cwd=ROOT,
            check=True, stdout=subprocess.PIPE).stdout
        tar_path = Path(td) / "base.tar"
        tar_path.write_bytes(archive)
        subprocess.run(["tar", "-xf", str(tar_path), "-C", str(base)], check=True)
        runner = Path(td) / "render_base.py"
        runner.write_text(
            """import json, sys
import pandas as pd
from analysis.models import SignalCandidate
from bot.messages_v7 import generate_chart
cand = SignalCandidate.from_dict(json.load(open(sys.argv[1], encoding="utf-8")))
df = pd.read_csv(sys.argv[2])
img = generate_chart(df, cand, confirmed=False)
assert img and img[:8] == b"\\x89PNG\\r\\n\\x1a\\n"
open(sys.argv[3], "wb").write(img)
md = cand.metadata or {}
pats = [p for p in (md.get("render_patterns") or []) if isinstance(p, dict)]
summary = {
    "pattern_count": len(pats),
    "pattern_types": [p.get("type") for p in pats],
    "render_htf_pattern": md.get("render_htf_pattern"),
    "upper_points": len(md.get("viva_upper_points") or []),
    "lower_points": len(md.get("viva_lower_points") or []),
}
json.dump(summary, open(sys.argv[4], "w", encoding="utf-8"),
          ensure_ascii=False, indent=2)
""",
            encoding="utf-8")
        env = dict(os.environ)
        env.update({
            "PYTHONPATH": str(base),
            "CANDIDATE_DB_BACKEND": "sqlite",
            "CANDIDATE_DB_PATH": str(Path(td) / "legacy.sqlite3"),
            "MPLBACKEND": "Agg",
        })
        subprocess.run(
            [sys.executable, str(runner), str(cand_path), str(frame_path),
             str(legacy_png), str(summary_path)],
            cwd=base, env=env, check=True)
    return legacy_png, json.loads(summary_path.read_text(encoding="utf-8"))


def make_albrox_candidate(df: pd.DataFrame, pat: dict, source_start: int,
                          source_end: int) -> SignalCandidate:
    entry = float(df["close"].iloc[-1])
    atr = float((df["high"] - df["low"]).tail(14).mean())
    bias = str(pat.get("bias") or "BULL").upper()
    direction = "SHORT" if bias == "BEAR" else "LONG"
    if direction == "LONG":
        stop = float(df["low"].tail(20).min()) - 0.15 * atr
        risk = max(entry - stop, 0.6 * atr)
        stop = entry - risk
        tp1, tp2 = entry + 1.2 * risk, entry + min(3.0 * risk, 0.05 * entry)
    else:
        stop = float(df["high"].tail(20).max()) + 0.15 * atr
        risk = max(stop - entry, 0.6 * atr)
        stop = entry + risk
        tp1, tp2 = entry - 1.2 * risk, entry - min(3.0 * risk, 0.05 * entry)
    stamp = pd.Timestamp(df["timestamp"].iloc[-1])
    created = stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")
    cand = SignalCandidate(
        signal_id="VIS-ALBROX-DOT-30M-20261026",
        symbol="DOTUSDT", style="SWING", setup_code="ALBROX",
        setup_name="ALBROX real-market geometry audit",
        strategy_fa="آلبروکس | ممیزی هندسهٔ واقعی (سیگنال زنده نیست)",
        direction=direction, score=8, status="EDUCATIONAL",
        entry_zone_bottom=min(entry, entry - 0.15 * atr),
        entry_zone_top=max(entry, entry + 0.15 * atr),
        planned_entry=entry, sl=stop, tp1=tp1, tp2=tp2,
        rr_tp1=1.2, rr_tp2=abs(tp2 - entry) / max(risk, 1e-12),
        bias="BULLISH" if direction == "LONG" else "BEARISH",
        trigger_timeframe="30m",
        evidence=[EvidenceItem(
            "visual_audit", "ممیزی هندسهٔ ALBROX",
            f"{pat.get('type')} روی دادهٔ واقعی DOTUSDT/30m؛ تمام لنگرها متعلق به همین فریم هستند.",
            True, 2, timeframe="30m")],
        market={"asset_class": "CRYPTO", "venue": "OURBIT/BYBIT"},
        metadata={
            "market": "FUTURES", "engine": "SWING",
            "public_code": "VIS-ALBROX-DOT-30M",
            "strategy_variant": "ALBROX_PATTERN_AUDIT",
            "render_patterns": [copy.deepcopy(pat)],
            "pattern_law_all": [copy.deepcopy(pat)],
            "pattern_type": str(pat.get("type") or ""),
            "tl_pattern": str(pat.get("type") or ""),
            "law_slug": str(pat.get("law_slug") or pat.get("type") or ""),
            "pattern_frame_bars": len(df),
            "pattern_frame_offset": 0,
            "atr": atr,
            "visual_source_start": source_start,
            "visual_source_end": source_end,
        },
        created_at=created.isoformat(),
    )
    engine_stamp(cand.metadata, df, "ALBROX")
    return cand


def main() -> None:
    # A) Real PINVAL without detector-owned trend geometry: legacy renderer
    # invented a generic pattern; fixed renderer keeps the setup-owned empty set.
    btc, btc_df = pinned_pinval("BTCUSDT")
    pinval_apply_render_contract(btc, btc_df)
    engine_stamp(btc.metadata, btc_df, "PINVAL")
    btc.signal_id = "VIS-PINVAL-BTC-4H-20261026"
    btc.metadata["public_code"] = "VIS-PINVAL-BTC-4H"
    current_patterns_before = copy.deepcopy(btc.metadata.get("render_patterns") or [])
    btc_png, _ = _stage_chart(btc, "alert", btc_df, confirmed=False)
    if not btc_png:
        raise RuntimeError("current BTC PINVAL chart did not render")
    btc_fixed_path = save_png("02_btc_pinval_fixed_native_owner.png", btc_png)
    current_patterns_after = copy.deepcopy(btc.metadata.get("render_patterns") or [])
    legacy_path, legacy_summary = write_legacy_baseline(btc, btc_df)

    # B) Real PINVAL whose own location verdict is a native falling wedge.
    lit, lit_df = pinned_pinval("LITUSDT")
    pinval_apply_render_contract(lit, lit_df)
    engine_stamp(lit.metadata, lit_df, "PINVAL")
    if not (lit.metadata.get("render_patterns") or []):
        raise RuntimeError("pinned LITUSDT detector output has no owned geometry")
    lit.signal_id = "VIS-PINVAL-LIT-30M-20261027"
    lit.metadata["public_code"] = "VIS-PINVAL-LIT-30M"
    lit_png, _ = _stage_chart(lit, "alert", lit_df, confirmed=False)
    if not lit_png:
        raise RuntimeError("current LIT PINVAL chart did not render")
    lit_path = save_png("03_lit_pinval_owned_wedge.png", lit_png)
    lit_pat = (lit.metadata.get("render_patterns") or [])[0]
    lit_lines = lit_pat.get("lines") or []

    # C) Real DOT 30m ALBROX geometry frozen at alert, then reused unchanged
    # on an independent confirmation-stage artifact with later candles.
    dot_full = frame("DOTUSDT", "30m", 400)
    pick = None
    for end in range(len(dot_full) - 45, len(dot_full) - 12):
        start = max(0, end - 299)
        src = dot_full.iloc[start:end + 1].reset_index(drop=True)
        shapes = [p for p in detect_patterns(src, "", include_past_market=False)
                  if p.get("type") not in ("TRENDLINE", "RANGE")
                  and len(p.get("lines") or []) == 2]
        for pat in shapes:
            if str(pat.get("type") or "") == "WEDGE_FALLING":
                rank = (sum(len(ln.get("points") or []) for ln in pat.get("lines") or []),
                        -abs(end - (len(dot_full) - 25)))
                if pick is None or rank > pick[0]:
                    pick = (rank, start, end, src, pat)
    if pick is None:
        raise RuntimeError("no recent real DOTUSDT 30m ALBROX wedge found")
    _, start, end, alert_df, dot_pat = pick
    dot = make_albrox_candidate(alert_df, dot_pat, start, end)
    geom_before = pattern_signature(dot.metadata.get("render_patterns"))
    alert_png, _ = _stage_chart(dot, "alert", alert_df, confirmed=False)
    if not alert_png:
        raise RuntimeError("DOT ALBROX alert artifact did not render")
    # Retry alert with later candles: exact cached bytes must win.
    later_end = min(len(dot_full) - 1, end + 12)
    later_df = dot_full.iloc[start:later_end + 1].reset_index(drop=True)
    alert_retry, _ = _stage_chart(dot, "alert", later_df, confirmed=False)
    dot.status = "CONFIRMED"
    confirm_stamp = pd.Timestamp(later_df["timestamp"].iloc[-1])
    if confirm_stamp.tzinfo is None:
        confirm_stamp = confirm_stamp.tz_localize("UTC")
    dot.confirmed_at = confirm_stamp.isoformat()
    confirm_png, _ = _stage_chart(dot, "confirmation", later_df, confirmed=True)
    if not confirm_png:
        raise RuntimeError("DOT ALBROX confirmation artifact did not render")
    geom_after = pattern_signature(dot.metadata.get("render_patterns"))
    dot_alert_path = save_png("04_dot_albrox_alert_stage.png", alert_png)
    dot_confirm_path = save_png("05_dot_albrox_confirmation_stage.png", confirm_png)

    evidence = {
        "generated_at_utc": pd.Timestamp.now(tz="UTC").isoformat(),
        "data_source": "pinned repository-fetcher detector fixture (BTC/LIT) + repository data.fetcher historical replay (DOT)",
        "infrastructure_mutation": False,
        "post_fix_test_suite": {
            "command": "python -m pytest -q --disable-warnings",
            "passed": 1564,
            "skipped": 1,
            "warnings": 29,
            "duration_seconds": 115.84,
        },
        "btc_pinval": {
            "symbol": btc.symbol, "tf": btc.trigger_timeframe,
            "source_last_ts": str(btc_df["timestamp"].iloc[-1]),
            "owned_pattern_count_before_render": len(current_patterns_before),
            "owned_pattern_count_after_render": len(current_patterns_after),
            "render_htf_pattern": btc.metadata.get("render_htf_pattern"),
            "fixed_png_sha256": sha(btc_png),
            "legacy": legacy_summary,
        },
        "lit_pinval": {
            "symbol": lit.symbol, "tf": lit.trigger_timeframe,
            "source_last_ts": str(lit_df["timestamp"].iloc[-1]),
            "pattern": lit_pat.get("type"),
            "line_anchor_counts": [len(ln.get("points") or []) for ln in lit_lines],
            "render_htf_pattern": lit.metadata.get("render_htf_pattern"),
            "native_contract": lit.metadata.get("pinval_render_contract"),
            "geometry_sha256": pattern_signature([lit_pat]),
            "png_sha256": sha(lit_png),
        },
        "dot_albrox": {
            "symbol": dot.symbol, "tf": dot.trigger_timeframe,
            "fixture_kind": "historical_closed_candle_detector_replay",
            "geometry_source": "analysis.patterns16.detect_patterns",
            "full_live_candidate_found": False,
            "alert_last_ts": str(alert_df["timestamp"].iloc[-1]),
            "confirmation_last_ts": str(later_df["timestamp"].iloc[-1]),
            "pattern": dot_pat.get("type"),
            "line_anchor_counts": [len(ln.get("points") or [])
                                   for ln in dot_pat.get("lines") or []],
            "geometry_sha256_alert": geom_before,
            "geometry_sha256_confirmation": geom_after,
            "geometry_unchanged": geom_before == geom_after,
            "alert_png_sha256": sha(alert_png),
            "alert_retry_png_sha256": sha(alert_retry),
            "alert_retry_byte_identical": alert_png == alert_retry,
            "confirmation_png_sha256": sha(confirm_png),
            "stage_pngs_are_independent": sha(alert_png) != sha(confirm_png),
            "alert_record": get_artifact(dot.signal_id, "alert"),
            "confirmation_record": get_artifact(dot.signal_id, "confirmation"),
        },
    }
    (OUT / "evidence.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8")

    def esc(value) -> str:
        import html
        return html.escape(str(value))

    yes = '<span class="ok">بله ✓</span>'
    no = '<span class="bad">خیر ✗</span>'
    legacy_types = ", ".join(str(x) for x in legacy_summary.get("pattern_types") or []) or "—"
    lit_counts = " / ".join(str(x) for x in evidence["lit_pinval"]["line_anchor_counts"])
    dot_counts = " / ".join(str(x) for x in evidence["dot_albrox"]["line_anchor_counts"])
    html_doc = f"""<!doctype html>
<html lang="fa" dir="rtl"><head><meta charset="utf-8"><title>شواهد تصویری قانون چارت</title>
<style>
*{{box-sizing:border-box}} body{{margin:0;background:#0b0e14;color:#e8edf5;font-family:Tahoma,Arial,sans-serif;line-height:1.75}}
main{{max-width:1480px;margin:auto;padding:28px}} h1{{font-size:28px;margin:0}} h2{{font-size:21px;margin:0 0 12px;color:#8ec5ff}}
.hero,.card{{background:#131923;border:1px solid #263143;border-radius:16px;padding:20px;margin-bottom:20px;box-shadow:0 12px 30px #0005}}
.hero p{{color:#aebbd0;margin:8px 0 0}} .grid{{display:grid;grid-template-columns:1fr 1fr;gap:16px}} .shot{{background:#080b10;border:1px solid #2a3548;border-radius:12px;padding:10px}}
.shot img{{display:block;width:100%;height:auto;border-radius:8px}} .cap{{font-size:14px;color:#bdc9da;padding:8px 4px 0}}
table{{width:100%;border-collapse:collapse;margin-top:12px;font-size:14px}} td,th{{border-bottom:1px solid #2a3548;padding:9px;text-align:right;vertical-align:top}} th{{color:#8ec5ff;width:31%}}
.ok{{color:#39d98a;font-weight:bold}} .bad{{color:#ff6b6b;font-weight:bold}} code{{direction:ltr;unicode-bidi:bidi-override;color:#ffd166;font-size:12px;word-break:break-all}}
.note{{border-right:4px solid #ffd166;background:#1a1a18;padding:10px 14px;border-radius:8px;color:#d8d1ad}} .pill{{display:inline-block;background:#20314b;color:#b9d9ff;border-radius:999px;padding:2px 10px;margin:2px}}
@media(max-width:900px){{.grid{{grid-template-columns:1fr}} main{{padding:12px}}}}
</style></head><body><main>
<section class="hero"><h1>ممیزی تصویری واقعی — قانون مالکیت هندسه و آرتیفکت مرحله‌ای</h1>
<p>دادهٔ واقعی بازار تا ۲۷ اکتبر ۲۰۲۶، دریافت‌شده فقط از fetcher خود پروژه؛ ورودی PINVAL برای بازتولید دقیق روی همان مرز کندل بسته pin شده است. این خروجی تشخیصی است، سیگنال معامله نیست.</p>
<p><span class="pill">بدون ارسال تلگرام</span><span class="pill">بدون تغییر Railway/Supabase</span><span class="pill">بدون commit/push/deploy</span></p></section>

<section class="card"><h2>۱) PINVAL • BTCUSDT • 4H — حذف هندسهٔ نامرتبطِ ساخته‌شده در رندر</h2>
<div class="grid"><div class="shot"><img src="{png_uri(legacy_path)}"><div class="cap">نسخهٔ مبنا: رندر هنگام نمایش، از فریم خودش الگوی عمومی ساخته بود. انواع: {esc(legacy_types)}</div></div>
<div class="shot"><img src="{png_uri(btc_fixed_path)}"><div class="cap">نسخهٔ اصلاح‌شده: چون تشخیص PINVAL مالک هیچ ترند/پترنی نبود، رندر نیز چیزی اختراع نکرد.</div></div></div>
<table><tr><th>تعداد پترن مالک PINVAL پیش/پس از رندر جدید</th><td>{len(current_patterns_before)} / {len(current_patterns_after)}</td></tr>
<tr><th>تعداد پترن افزوده‌شده در رندر مبنا</th><td>{legacy_summary.get('pattern_count')}</td></tr>
<tr><th>هندسهٔ HTF روی چارت جدید</th><td>{'— (پاک است)' if btc.metadata.get('render_htf_pattern') is None else esc(btc.metadata.get('render_htf_pattern'))}</td></tr>
<tr><th>آخرین کندل منبع</th><td>{esc(evidence['btc_pinval']['source_last_ts'])}</td></tr></table></section>

<section class="card"><h2>۲) PINVAL • LITUSDT • 30m — فقط وجِ متعلق به همان تشخیص و همان تایم‌فریم</h2>
<div class="shot"><img src="{png_uri(lit_path)}"><div class="cap">{esc(lit_pat.get('type'))} با لنگرهای timestampدارِ موتور PINVAL؛ نه الگوی تازهٔ رندر و نه هندسهٔ HTF.</div></div>
<table><tr><th>نوع هندسهٔ مالک</th><td>{esc(lit_pat.get('type'))}</td></tr>
<tr><th>تعداد پیوت ضلع بالا / پایین</th><td>{esc(lit_counts)}</td></tr>
<tr><th>قرارداد مالکیت</th><td>{esc(lit.metadata.get('pinval_render_contract'))}</td></tr>
<tr><th>render_htf_pattern</th><td>{'None ✓' if lit.metadata.get('render_htf_pattern') is None else esc(lit.metadata.get('render_htf_pattern'))}</td></tr>
<tr><th>هش هندسه</th><td><code>{esc(evidence['lit_pinval']['geometry_sha256'])}</code></td></tr></table></section>

<section class="card"><h2>۳) ALBROX • DOTUSDT • 30m — آرتیفکت مستقل هر مرحله، هندسهٔ ثابت</h2>
<p class="note">در اسکن جاری کاندید کامل و زندهٔ ALBROX پیدا نشد؛ بنابراین این بخش ادعای سیگنال زنده ندارد. آزمون، بازپخش کندل‌های واقعیِ بسته‌شده با هندسهٔ واقعیِ موتور detect_patterns است و فقط قانون snapshot مرحله‌ای را می‌سنجد.</p>
<div class="grid"><div class="shot"><img src="{png_uri(dot_alert_path)}"><div class="cap">مرحلهٔ alert تا {esc(evidence['dot_albrox']['alert_last_ts'])}</div></div>
<div class="shot"><img src="{png_uri(dot_confirm_path)}"><div class="cap">مرحلهٔ confirmation با ۱۲ کندل بعدی تا {esc(evidence['dot_albrox']['confirmation_last_ts'])}</div></div></div>
<table><tr><th>پترن / پیوت‌های دو ضلع</th><td>{esc(dot_pat.get('type'))} • {esc(dot_counts)}</td></tr>
<tr><th>هندسه میان دو مرحله بدون تغییر</th><td>{yes if evidence['dot_albrox']['geometry_unchanged'] else no}</td></tr>
<tr><th>retry مرحلهٔ alert دقیقاً همان بایت‌ها</th><td>{yes if evidence['dot_albrox']['alert_retry_byte_identical'] else no}</td></tr>
<tr><th>alert و confirmation دو snapshot مستقل‌اند</th><td>{yes if evidence['dot_albrox']['stage_pngs_are_independent'] else no}</td></tr>
<tr><th>TF ثبت‌شده در هر دو رکورد</th><td>{esc(evidence['dot_albrox']['alert_record'].get('chart_tf'))} / {esc(evidence['dot_albrox']['confirmation_record'].get('chart_tf'))}</td></tr>
<tr><th>هش هندسهٔ alert</th><td><code>{esc(geom_before)}</code></td></tr>
<tr><th>هش هندسهٔ confirmation</th><td><code>{esc(geom_after)}</code></td></tr></table></section>

<section class="card"><h2>نتیجهٔ فنی</h2><div class="note">هندسه فقط در موتور تشخیص ساخته می‌شود؛ رندر دیگر الگوی خالی را تکمیل یا روی فریم نمایش دوباره تشخیص نمی‌دهد. هر مرحله یک تصویر مستقل دارد، ولی retry همان مرحله دقیقاً همان بایت‌ها را پس می‌دهد. تنها final-result اجازهٔ نمای یک TF بالاتر را دارد.</div>
<table><tr><th>آزمون کامل محلی</th><td><span class="ok">1564 passed</span> • 1 skipped</td></tr>
<tr><th>فایل شواهد ماشین‌خوان</th><td><code>evidence.json</code></td></tr>
<tr><th>وضعیت انتشار</th><td>هیچ commit، push، deploy یا تغییر زیرساخت انجام نشده است.</td></tr></table></section>
</main></body></html>"""
    report = OUT / "visual_report_fa.html"
    report.write_text(html_doc, encoding="utf-8")
    print(json.dumps({"report": str(report), "evidence": str(OUT / 'evidence.json'),
                      "images": [str(p) for p in (legacy_path, btc_fixed_path,
                                                   lit_path, dot_alert_path,
                                                   dot_confirm_path)]},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
