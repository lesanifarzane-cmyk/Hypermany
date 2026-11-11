"""ده رندر واقعی با دیتای صرافی اوربیت (Ourbit) — مسیر تولید، بدون کندل ساختگی.

دیتا : https://api.ourbit.com/api/v3/klines  (اسپات، کندل واقعی، limit=1000)
       15m / 30m / 60m / 4h / 8h / 1d بومی هستند؛ 2h از 60m، 12h از 4h و
       3d/1w از 1d با ری‌سمپل سخت OHLCV ساخته می‌شوند (بدون forward-fill).

مسیر : ستاپ  → analysis.engine_perp.analyze → render_kit.enrich_render
                → bot.messages_v7.generate_chart(confirmed=True)
        اسپات → analysis.spot_engine.scan_spot_alerts →
                build_spot_alert_candidate → generate_chart

اجرا: python tools/audit_render_ourbit_10.py
خروجی: renders_ourbit_14aban/*.png + manifest.json
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CACHE = ROOT / "experiments" / "ourbit_tapes"
OUT = ROOT / "renders_ourbit_14aban"
BASE = "https://api.ourbit.com/api/v3/klines"

NATIVE = {"15m": "15m", "30m": "30m", "1h": "60m", "4h": "4h", "8h": "8h",
          "1d": "1d"}
RESAMPLE = {"2h": ("1h", "2h"), "12h": ("4h", "12h"), "3d": ("1d", "3D"),
            "1w": ("1d", "7D")}


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "viva-audit/1.0"})
    with urllib.request.urlopen(req, timeout=40) as resp:
        return resp.read()


def _resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    return (df.set_index("timestamp").resample(rule)
            .agg({"open": "first", "high": "max", "low": "min",
                  "close": "last", "volume": "sum"})
            .dropna().reset_index())


def tape(symbol: str, tf: str, limit: int = 1000) -> pd.DataFrame:
    """واقعی از اوربیت؛ کش روی دیسک تا رندر دوم همان کندل‌ها را ببیند."""
    path = CACHE / f"ourbit_{symbol}_{tf}.csv"
    if path.exists():
        return pd.read_csv(path, parse_dates=["timestamp"])
    native, rule = RESAMPLE.get(tf, (tf, None))
    interval = NATIVE[native]
    rows = json.loads(_get(f"{BASE}?symbol={symbol}&interval={interval}"
                           f"&limit={limit}").decode())
    if not isinstance(rows, list) or not rows:
        raise RuntimeError(f"ourbit empty tape {symbol} {tf}: {rows}")
    df = pd.DataFrame({
        "timestamp": pd.to_datetime([int(r[0]) for r in rows], unit="ms"),
        "open": [float(r[1]) for r in rows], "high": [float(r[2]) for r in rows],
        "low": [float(r[3]) for r in rows], "close": [float(r[4]) for r in rows],
        "volume": [float(r[5]) for r in rows]}).sort_values("timestamp")
    df = df.reset_index(drop=True)
    if rule:
        df = _resample(df, rule).tail(limit).reset_index(drop=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False)
    time.sleep(0.5)
    return df


def _stub_kv() -> None:
    import database.bot_kv as kv
    store: dict = {}
    kv.get_json = lambda k, d=None: store.get(k, d)
    kv.set_json = lambda k, v: store.__setitem__(k, v)


def _candidate(symbol, tf, code, a, df, *, spot=False):
    from analysis.models import SignalCandidate
    last = float(df["close"].iloc[-1])
    side = a.get("side") if not spot else "LONG"
    direction = side or ("SHORT" if a.get("direction") == "DOWN" else "LONG")
    entry = a.get("entry") or a.get("level") or last
    stop = a.get("stop") or entry * (0.985 if direction == "LONG" else 1.015)
    target = a.get("target") or entry * (1.03 if direction == "LONG" else 0.97)
    md = {
        "market": "SPOT" if spot else "FUTURES",
        "engine": a.get("engine") or "SWING",
        "log_scale": True,
        "public_code": f"{symbol}-{tf}-{code}",
        "chart_view_tf": tf,
        "viva_pattern": a.get("slug"),
        "data_venue": "OURBIT",
        "target_ladder": {"targets": [target]},
    }
    return SignalCandidate(
        signal_id=f"ourbit-{symbol}-{tf}-{code}", symbol=symbol,
        style=a.get("style") or "SWING", setup_code=code, setup_name=code,
        strategy_fa=a.get("fa") or code, direction=direction, score=9,
        status="CONFIRMED", entry_zone_bottom=entry * 0.998,
        entry_zone_top=entry * 1.002, planned_entry=entry, sl=stop, tp1=target,
        tp2=target, rr_tp1=1.5, rr_tp2=2.5, bias=direction,
        trigger_timeframe=tf,
        market={"asset_class": "CRYPTO", "venue": "OURBIT"},
        metadata=md)


def render_setup(code: str, symbol: str, tf: str) -> dict:
    from analysis import engine_perp, render_kit
    import bot.messages_v7 as M
    df = tape(symbol, tf).tail(400).reset_index(drop=True)
    a = engine_perp.analyze(df, tf, code)
    if not a:
        return {"kind": code, "symbol": symbol, "tf": tf, "status": "NO_PATTERN"}
    cand = _candidate(symbol, tf, code, a, df)
    try:
        render_kit.enrich_render(cand, df)
    except Exception as exc:
        return {"kind": code, "symbol": symbol, "tf": tf,
                "status": f"ENRICH_FAIL {type(exc).__name__}: {exc}"}
    png = M.generate_chart(df, cand, confirmed=True)
    out = OUT / f"{code}_{symbol}_{tf}.png"
    if png:
        out.write_bytes(png)
    return {"kind": code, "symbol": symbol, "tf": tf,
            "pattern": a.get("slug"), "side": a.get("side"),
            "break": a["breakout"]["status"], "entry": a.get("entry"),
            "stop": a.get("stop"), "target": a.get("target"),
            "close": float(df["close"].iloc[-1]),
            "png": str(out) if png else None, "bytes": len(png or b""),
            "status": "OK" if png else "NO_CHART"}


def render_spot(symbol: str, want_tf: str = "") -> dict:
    from analysis import spot_engine
    import bot.messages_v7 as M
    frames = {}
    for tf in spot_engine.SPOT_TRIGGERS:
        try:
            frames[tf] = tape(symbol, tf).tail(300).reset_index(drop=True)
        except Exception as exc:
            print(f"  tape skip {symbol} {tf}: {exc}")
    items = spot_engine.scan_spot_alerts(symbol, frames)
    if not items:
        return {"kind": "SPOT", "symbol": symbol, "status": "NO_ALERT"}
    if want_tf:
        items = [i for i in items if str(i.get("tf")) == want_tf] or items
    item = items[0]
    cand = spot_engine.build_spot_alert_candidate(item)
    df = frames[str(item.get("tf"))]
    png = M.generate_chart(df, cand, confirmed=True)
    out = OUT / f"SPOT_{symbol}_{item.get('tf')}.png"
    if png:
        out.write_bytes(png)
    return {"kind": "SPOT", "symbol": symbol, "tf": str(item.get("tf")),
            "pattern": item.get("pattern"), "stage": item.get("stage"),
            "side": item.get("side"), "close": item.get("close"),
            "edge": item.get("edge"), "box_target": item.get("box_target"),
            "png": str(out) if png else None, "bytes": len(png or b""),
            "status": "OK" if png else "NO_CHART"}


JOBS = [
    ("setup", "PINVAL", "BTCUSDT", "1h"),
    ("setup", "PINVAL", "ETHUSDT", "4h"),
    ("setup", "TECHCLASSIC", "LINKUSDT", "4h"),
    ("setup", "TECHCLASSIC", "BTCUSDT", "1d"),
    ("setup", "ALBROX", "ADAUSDT", "4h"),
    ("setup", "ALBROX", "XRPUSDT", "1h"),
    ("setup", "TLBREAK", "ETHUSDT", "1h"),
    ("setup", "TLBREAK", "BTCUSDT", "4h"),
    ("spot", "ENAUSDT", "", "4h"),
    ("spot", "XLMUSDT", "", "1w"),
]


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    _stub_kv()
    import matplotlib
    matplotlib.use("Agg")
    manifest = []
    for kind, a, b, c in JOBS:
        try:
            row = (render_setup(a, b, c) if kind == "setup"
                   else render_spot(a, c))
        except Exception as exc:
            row = {"kind": kind, "symbol": a, "tf": c,
                   "status": f"ERROR {type(exc).__name__}: {exc}"}
        manifest.append(row)
        print(json.dumps(row, ensure_ascii=False))
    (OUT / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
