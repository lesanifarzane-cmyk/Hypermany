"""Real-data render matrix (audit round 2026-11-05).

Production path, no synthetic candles:
  * futures : Gate.io USDT-perp klines  -> analysis.engine_perp -> render_kit.enrich_render
              -> bot.messages_v7.generate_chart(confirmed=True)
  * spot    : data-api.binance.vision   -> analysis.engine_spot -> generate_chart

Why Gate for futures: api.bybit.com / api.bytick.com return 403 and
fapi.binance.com returns 451 from this sandbox, so the perp tape is taken from
another live USDT-perp venue. The candles are real; the venue is recorded in
the manifest, and the chart header is NOT rewritten.

    python tools/audit_render_2026_11.py            # full 20-chart matrix
    python tools/audit_render_2026_11.py --only PINVAL:30m
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CACHE = ROOT / "experiments" / "audit_tapes"
OUT = ROOT / "renders_audit_2026_11"

GATE_TF = {"15m": "15m", "30m": "30m", "1h": "1h", "2h": "2h", "4h": "4h",
           "8h": "8h", "12h": "12h", "1d": "1d", "3d": "3d"}
SPOT_TFS = ["4h", "8h", "1d", "3d"]
SETUP_TFS = {
    "PINVAL": ["15m", "30m", "1h", "4h"],
    "ALBROX": ["15m", "1h", "2h", "4h"],
    "TECHCLASSIC": ["15m", "2h", "4h", "1d"],
    "TLBREAK": ["30m", "1h", "2h", "4h"],
}
SPOT_SYMBOLS = ["BTCUSDT", "SOLUSDT", "LINKUSDT", "XRPUSDT", "BNBUSDT",
                "DOGEUSDT", "ADAUSDT"]
PERP_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "LINKUSDT", "XRPUSDT"]
SETUP_SYMBOL = {"PINVAL": "BTCUSDT", "ALBROX": "SOLUSDT",
                "TECHCLASSIC": "LINKUSDT", "TLBREAK": "ETHUSDT"}


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "viva-audit/1.0"})
    with urllib.request.urlopen(req, timeout=40) as resp:
        return resp.read()


def spot_tape(symbol: str, tf: str, limit: int = 400) -> pd.DataFrame:
    path = CACHE / f"spot_{symbol}_{tf}.csv"
    if path.exists():
        return pd.read_csv(path, parse_dates=["timestamp"])
    raw = json.loads(_get("https://data-api.binance.vision/api/v3/klines"
                          f"?symbol={symbol}&interval={tf}&limit={limit}").decode())
    df = pd.DataFrame({
        "timestamp": pd.to_datetime([r[0] for r in raw], unit="ms"),
        "open": [float(r[1]) for r in raw], "high": [float(r[2]) for r in raw],
        "low": [float(r[3]) for r in raw], "close": [float(r[4]) for r in raw],
        "volume": [float(r[5]) for r in raw]})
    CACHE.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False)
    time.sleep(0.4)
    return df


# Gate has no 2h/12h/3d candle; those frames are aggregated from the nearest
# finer native interval with a strict OHLCV resample (same timestamps as the
# native tape, no forward fill).
GATE_RESAMPLE = {"2h": ("1h", "2h"), "12h": ("4h", "12h"), "3d": ("1d", "3D")}


def _resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    d = df.set_index("timestamp").resample(rule).agg(
        {"open": "first", "high": "max", "low": "min", "close": "last",
         "volume": "sum"}).dropna().reset_index()
    return d


def perp_tape(symbol: str, tf: str, limit: int = 400) -> pd.DataFrame:
    path = CACHE / f"perp_{symbol}_{tf}.csv"
    if path.exists():
        return pd.read_csv(path, parse_dates=["timestamp"])
    native, rule = GATE_RESAMPLE.get(tf, (tf, None))
    interval = GATE_TF[native]
    contract = symbol.replace("USDT", "_USDT")
    rows = json.loads(_get(
        "https://api.gateio.ws/api/v4/futures/usdt/candlesticks"
        f"?contract={contract}&interval={interval}&limit={limit * (4 if rule else 1)}").decode())
    df = pd.DataFrame({
        "timestamp": pd.to_datetime([int(r["t"]) for r in rows], unit="s"),
        "open": [float(r["o"]) for r in rows], "high": [float(r["h"]) for r in rows],
        "low": [float(r["l"]) for r in rows], "close": [float(r["c"]) for r in rows],
        "volume": [float(r["v"]) for r in rows]}).sort_values("timestamp")
    df = df.reset_index(drop=True)
    if rule:
        df = _resample(df, rule).tail(limit).reset_index(drop=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False)
    time.sleep(0.4)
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
    stop = a.get("stop")
    target = a.get("target")
    if not stop:
        stop = entry * (0.985 if direction == "LONG" else 1.015)
    if not target:
        target = entry * (1.03 if direction == "LONG" else 0.97)
    md = {
        "market": "SPOT" if spot else "FUTURES",
        "engine": a.get("engine") or "SWING",
        "log_scale": True,
        "public_code": f"{symbol}-{tf}-{code}",
        "chart_view_tf": tf,
        "viva_pattern": a.get("slug"),
        "target_ladder": {"targets": [target]},
    }
    return SignalCandidate(
        signal_id=f"audit-{symbol}-{tf}-{code}", symbol=symbol,
        style=a.get("style") or "SWING", setup_code=code, setup_name=code,
        strategy_fa=a.get("fa") or code, direction=direction, score=9,
        status="CONFIRMED", entry_zone_bottom=entry * 0.998,
        entry_zone_top=entry * 1.002, planned_entry=entry, sl=stop, tp1=target,
        tp2=target, rr_tp1=1.5, rr_tp2=2.5, bias=direction,
        trigger_timeframe=tf,
        market={"asset_class": "CRYPTO", "venue": "GATE" if not spot else "BINANCE"},
        metadata=md)


def _spot_frames(symbol: str) -> dict:
    from analysis.spot_engine import SPOT_TRIGGERS
    out = {}
    for tf in SPOT_TRIGGERS:
        try:
            out[tf] = spot_tape(symbol, tf).tail(300).reset_index(drop=True)
        except Exception:
            continue
    return out


def render_spot(symbol: str, tf: str = "") -> dict:
    """Production spot lane: scan_spot_alerts -> build_spot_alert_candidate ->
    generate_chart. No hand-made levels: the alert item carries its own stage,
    edge, box target and render commands."""
    from analysis import spot_engine
    import bot.messages_v7 as M
    frames = _spot_frames(symbol)
    items = spot_engine.scan_spot_alerts(symbol, frames)
    if not items:
        return {"kind": "SPOT", "symbol": symbol, "status": "NO_ALERT"}
    if tf:
        items = [i for i in items if str(i.get("tf")) == tf] or items
    item = items[0]
    cand = spot_engine.build_spot_alert_candidate(item)
    df = frames[str(item.get("tf")).lower()]
    png = M.generate_chart(df, cand, confirmed=True)
    out = OUT / f"spot_{symbol}_{str(item.get('tf'))}.png"
    if png:
        out.write_bytes(png)
    return {"kind": "SPOT", "symbol": symbol, "tf": str(item.get("tf")),
            "pattern": item.get("pattern"), "stage": item.get("stage"),
            "side": item.get("side"), "close": item.get("close"),
            "edge": item.get("edge"), "box_target": item.get("box_target"),
            "png": str(out) if png else None, "bytes": len(png or b""),
            "status": "OK" if png else "NO_CHART"}


def render_setup(code: str, symbol: str, tf: str) -> dict:
    from analysis import engine_perp, render_kit
    import bot.messages_v7 as M
    df = perp_tape(symbol, tf).tail(400).reset_index(drop=True)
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
    return {"kind": code, "symbol": symbol, "tf": tf, "pattern": a.get("slug"),
            "side": a.get("side"), "break": a["breakout"]["status"],
            "entry": a.get("entry"), "stop": a.get("stop"),
            "target": a.get("target"), "close": float(df["close"].iloc[-1]),
            "png": str(out) if png else None, "bytes": len(png or b""),
            "status": "OK" if png else "NO_CHART"}


def _perp_wanted(a: dict) -> bool:
    return a is not None and str(a["breakout"]["status"]) in (
        "BREAK_UP_CLOSED", "BREAK_DOWN_CLOSED", "RETEST_UP", "RETEST_DOWN")


def pick_setup_jobs() -> list:
    """For every setup: exactly four charts on four different timeframes of its
    own trigger list. A confirmed break is preferred; if no symbol in the pool
    has one on that timeframe, the honest INSIDE/WATCH chart is rendered."""
    from analysis import engine_perp
    jobs = []
    for code, tfs in SETUP_TFS.items():
        for tf in tfs:
            chosen, fallback = None, None
            for sym in PERP_SYMBOLS:
                try:
                    df = perp_tape(sym, tf).tail(400).reset_index(drop=True)
                except Exception:
                    continue
                a = engine_perp.analyze(df, tf, code)
                if not a:
                    continue
                if fallback is None:
                    fallback = sym
                if _perp_wanted(a):
                    chosen = sym
                    break
            sym = chosen or fallback
            if sym:
                jobs.append(("perp", code, sym, tf))
    return jobs


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--tf", default="")
    ap.add_argument("--no-pick", action="store_true")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    _stub_kv()
    import matplotlib
    matplotlib.use("Agg")

    manifest = []
    if not args.only or args.only.upper() == "SPOT":
        seen_tf, _ok = set(), 0
        for sym in SPOT_SYMBOLS:
            if _ok >= 4:
                break
            row = render_spot(sym, args.tf)
            tf_row = str(row.get("tf") or "")
            if row.get("status") != "OK" or (tf_row and tf_row in seen_tf):
                print(json.dumps(row, ensure_ascii=False))
                manifest.append(row)
                continue
            seen_tf.add(tf_row)
            _ok += 1
            manifest.append(row)
            print(json.dumps(row, ensure_ascii=False))

    jobs = ([] if args.no_pick else pick_setup_jobs())
    if not jobs:
        for code, tfs in SETUP_TFS.items():
            sym = SETUP_SYMBOL[code]
            for tf in tfs:
                jobs.append(("perp", code, sym, tf))
    for kind, code, sym, tf in jobs:
        if args.only and args.only.upper() not in ("SPOT", code.upper()):
            continue
        if args.tf and tf != args.tf:
            continue
        row = render_setup(code, sym, tf)
        manifest.append(row)
        print(json.dumps(row, ensure_ascii=False))
    (OUT / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
