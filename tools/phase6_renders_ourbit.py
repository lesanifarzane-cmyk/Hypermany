"""PHASE 6 — TEN REAL OURBIT RENDERS with a FULL manifest (handoff §9 مرحله ۶).

برای هر نمونه تحویل می‌شود:
  * PNG چارت
  * فایل خام OHLCV (CSV) + SHA-256 آن
  * JSON پیوت/خطوط (pivots / lines / geometry metrics)
  * manifest کامل (JSON) شامل: exchange، endpoint، symbol، market type،
    timeframe، UTC start/end، fetch timestamp، candle count، OHLCV hash،
    code commit SHA، setup، selected pattern slug، pattern instance،
    pivot indices/timestamps/prices، geometry validation metrics،
    alert stage، break state، image filename

پوشش خواسته‌شده:
  PINWALL ×2 · TECHCLASSIC ×2 · ALBROX ×2 (یکی zone lane، یکی pattern lane)
  · TLBREAK ×1 · SPOT ×3 (شامل 1d/3d/1w)

اجرا:  python tools/phase6_renders_ourbit.py
خروجی: renders_phase6_ourbit_2026_11_08/
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CACHE = ROOT / "experiments" / "ourbit_tapes"
OUT = ROOT / "renders_phase6_ourbit_2026_11_08"

# ── TWO Ourbit endpoints, one per market type (mandatory provenance) ───────
# SPOT   → https://api.ourbit.com/api/v3/klines        (api.ourbit.com)
# PERP   → https://futures.ourbit.com/api/v1/contract/kline/{SYMBOL}_USDT
# The setups are FUTURES; the SPOT lane is the spot market. Using one for the
# other would be a silent data-provenance error.
SPOT_BASE = "https://api.ourbit.com/api/v3/klines"
PERP_BASE = "https://futures.ourbit.com/api/v1/contract/kline"
PERP_TICKER = "https://futures.ourbit.com/api/v1/contract/ticker"
SPOT_TICKER = "https://api.ourbit.com/api/v3/ticker"

NATIVE = {"15m": "15m", "30m": "30m", "1h": "60m", "4h": "4h", "8h": "8h",
          "12h": "12h", "1d": "1d"}
RESAMPLE = {"2h": ("1h", "2h"), "12h": ("4h", "12h"), "3d": ("1d", "3D"),
            "1w": ("1d", "7D")}

# ── the 10 samples the handoff asks for ────────────────────────────────────
#   kind, setup_code, symbol, tf, want_lane (ALBROX only)
# SPOT coverage includes 1d · 3d · 1w (the user asked for the long frames to
# be visible in the spot lane, not only the intraday ones).
JOBS = [
    ("setup", "PINVAL",      "BTCUSDT", "1h", ""),
    ("setup", "PINVAL",      "ETHUSDT", "4h", ""),
    ("setup", "TECHCLASSIC", "LINKUSDT", "4h", ""),
    ("setup", "TECHCLASSIC", "BTCUSDT", "1d", ""),
    ("setup", "ALBROX",      "ADAUSDT", "4h", "ZONE"),
    ("setup", "ALBROX",      "XRPUSDT", "1h", "PATTERN"),
    ("setup", "TLBREAK",     "ETHUSDT", "1h", ""),
    ("spot",  "SPOT",        "ETHUSDT", "1d", ""),
    ("spot",  "SPOT",        "WLDUSDT", "3d", ""),
    ("spot",  "SPOT",        "XLMUSDT", "1w", ""),
]


# ═══════════════════════════ data ═══════════════════════════

def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "viva-phase6/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def _resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    return (df.set_index("timestamp").resample(rule)
            .agg({"open": "first", "high": "max", "low": "min",
                  "close": "last", "volume": "sum"})
            .dropna().reset_index())


def tape(symbol: str, tf: str, limit: int = 1000, *, market: str = "PERP") -> pd.DataFrame:
    """واقعی از اوربیت؛ روی دیسک کش می‌شود تا manifest پایدار باشد.

    `market="PERP"` → futures.ourbit.com contract klines (named intervals).
    `market="SPOT"` → api.ourbit.com v3 klines (native + hard resample).
    """
    tag = "perp" if str(market).upper() == "PERP" else "spot"
    path = CACHE / f"ourbit_{tag}_{symbol}_{tf}.csv"
    if path.exists():
        return pd.read_csv(path, parse_dates=["timestamp"])
    if tag == "perp":
        df = _perp_tape(symbol, tf, limit)
    else:
        df = _spot_tape(symbol, tf, limit)
    if df is None or df.empty:
        raise RuntimeError(f"ourbit empty tape {symbol} {tf} ({market})")
    CACHE.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False)
    time.sleep(0.4)
    return df


def _perp_tape(symbol: str, tf: str, limit: int = 1000) -> pd.DataFrame:
    """فیوچرز اوربیت — از همان کلاینت canonical خودِ مخزن (data.ourbit)."""
    from data.ourbit import get_ourbit_klines
    df = get_ourbit_klines(symbol, tf, limit=min(int(limit), 2000),
                           closed_only=True, use_cache=False)
    if df is None or df.empty:
        return pd.DataFrame()
    out = df[["timestamp", "open", "high", "low", "close", "volume"]].copy()
    out["timestamp"] = pd.to_datetime(out["timestamp"], utc=True)
    return out.reset_index(drop=True)


def _spot_tape(symbol: str, tf: str, limit: int = 1000) -> pd.DataFrame:
    native, rule = RESAMPLE.get(tf, (tf, None))
    interval = NATIVE.get(native, native)
    rows = json.loads(_get(f"{SPOT_BASE}?symbol={symbol}&interval={interval}"
                           f"&limit={limit}").decode())
    if not isinstance(rows, list) or not rows:
        raise RuntimeError(f"ourbit spot empty tape {symbol} {tf}: {rows}")
    df = pd.DataFrame({
        "timestamp": pd.to_datetime([int(r[0]) for r in rows], unit="ms", utc=True),
        "open": [float(r[1]) for r in rows], "high": [float(r[2]) for r in rows],
        "low": [float(r[3]) for r in rows], "close": [float(r[4]) for r in rows],
        "volume": [float(r[5]) for r in rows]}).sort_values("timestamp")
    df = df.reset_index(drop=True)
    if rule:
        df = _resample(df, rule).tail(limit).reset_index(drop=True)
    return df


def market_type(symbol: str) -> str:
    """SPOT یا PERPETUAL — از خود صرافی (نه حدس ما)."""
    try:
        from data.ourbit import get_ourbit_tickers
        for r in get_ourbit_tickers(use_cache=False):
            if str(r.get("symbol") or "").upper() == symbol.upper():
                return "PERPETUAL"
    except Exception:
        pass
    return "SPOT"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def commit_sha() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ROOT),
                             capture_output=True, text=True, timeout=30)
        return out.stdout.strip() or "UNKNOWN"
    except Exception:
        return "UNKNOWN"


def branch_name() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"],
                             cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        return out.stdout.strip() or "UNKNOWN"
    except Exception:
        return "UNKNOWN"


# ═══════════════════════════ stubs ═══════════════════════════

def _stub_kv() -> None:
    """KV/DB هیچ‌کدام در این اسکریپت نوشته نمی‌شوند (قانون: DB دست‌نخورده)."""
    import database.bot_kv as kv
    store: dict = {}
    kv.get_json = lambda k, d=None: store.get(k, d)
    kv.set_json = lambda k, v: store.__setitem__(k, v)


# ═══════════════════════════ geometry extraction ═══════════════════════════

def extract_geometry(cand, df: pd.DataFrame) -> dict:
    """پیوت‌ها، خطوط و metrics هندسه از همان چیزی که رندر می‌کشد."""
    out: dict = {"pivots": [], "lines": [], "metrics": {}}
    try:
        md = getattr(cand, "metadata", None) or {}
        rps = [p for p in (md.get("render_patterns") or []) if isinstance(p, dict)]
        frame_ts = list(df["timestamp"].tolist()) if "timestamp" in df.columns else []
        for p in rps:
            for ln in (p.get("lines") or []):
                if not isinstance(ln, dict):
                    continue
                pts = ln.get("points") or []
                anchors = []
                for pt in pts:
                    ts = pt.get("ts") or pt.get("timestamp")
                    price = pt.get("price")
                    idx = None
                    # the engine's own bar index is authoritative when present
                    if pt.get("index") is not None:
                        try:
                            idx = int(pt.get("index"))
                        except Exception:
                            idx = None
                    if idx is None and ts is not None and frame_ts:
                        try:
                            key = pd.Timestamp(str(ts)).tz_localize(None) \
                                if pd.Timestamp(str(ts)).tzinfo else pd.Timestamp(str(ts))
                            for i, t in enumerate(frame_ts):
                                tt = t.tz_localize(None) if getattr(t, "tzinfo", None) else t
                                if abs((tt - key).total_seconds()) < 1:
                                    idx = i
                                    break
                        except Exception:
                            idx = None
                    anchors.append({"timestamp": str(ts) if ts else "",
                                    "price": float(price) if price is not None else None,
                                    "index": idx})
                out["lines"].append({
                    "side": ln.get("side") or "",
                    "log_fit": bool(ln.get("log_fit")),
                    "slope": float(ln.get("slope") or 0.0),
                    "intercept": float(ln.get("intercept") or 0.0),
                    "x0": int(ln.get("x0") or 0),
                    "x1": int(ln.get("x1") or 0),
                    "anchors": anchors,
                })
            for key in ("upper_points", "lower_points", "viva_upper_points",
                        "viva_lower_points"):
                for pt in (p.get(key) or []):
                    if isinstance(pt, dict):
                        out["pivots"].append({"source": key,
                                               "timestamp": str(pt.get("timestamp")
                                                               or pt.get("ts") or ""),
                                               "price": float(pt.get("price") or 0.0)})
        # the setup engines store their pivots on the metadata
        for key in ("viva_upper_points", "viva_lower_points"):
            for pt in (md.get(key) or []):
                if isinstance(pt, dict):
                    out["pivots"].append({"source": key,
                                           "timestamp": str(pt.get("timestamp")
                                                           or pt.get("ts") or ""),
                                           "price": float(pt.get("price") or 0.0)})
        # geometry metrics via the F05 law — measured on the SAME lines the
        # renderer draws (the stored geometry, never a second fit).
        try:
            from analysis import geometry_law as GL
            up = dict(md.get("upper_line_geometry") or {})
            lo = dict(md.get("lower_line_geometry") or {})
            # Fill the edge records from the DRAWN lines when the engine did
            # not store them under those keys (the SPOT lane stores them inside
            # render_patterns). The MAIN edge is the anchor-richest line of
            # that side — the child/thin lines are not the shape's boundary.
            def _best(side: str):
                cands = [l for l in out["lines"]
                         if str(l.get("side") or "").upper() == side]
                if not cands:
                    return None
                return max(cands, key=lambda l: len(l.get("anchors") or []))
            if not up:
                _b = _best("HIGH")
                if _b is not None:
                    up = {"anchors": _b.get("anchors") or [],
                          "slope": _b.get("slope"), "intercept": _b.get("intercept"),
                          "log_fit": bool(_b.get("log_fit")), "x0": _b.get("x0")}
            if not lo:
                _b = _best("LOW")
                if _b is not None:
                    lo = {"anchors": _b.get("anchors") or [],
                          "slope": _b.get("slope"), "intercept": _b.get("intercept"),
                          "log_fit": bool(_b.get("log_fit")), "x0": _b.get("x0")}
            out["upper_line_geometry"] = up
            out["lower_line_geometry"] = lo
            out["metrics"]["upper_touch_count"] = GL.count_touches(
                up.get("touches") or [a.get("index") for a in (up.get("anchors") or [])
                                      if isinstance(a, dict) and a.get("index") is not None])
            out["metrics"]["lower_touch_count"] = GL.count_touches(
                lo.get("touches") or [a.get("index") for a in (lo.get("anchors") or [])
                                      if isinstance(a, dict) and a.get("index") is not None])
            out["metrics"]["two_edge"] = GL.validate_two_edge(up, lo)
            out["metrics"]["fit_residual_atr"] = md.get("fit_residual_atr")
            out["metrics"]["geometry_space"] = md.get("geometry_space") or (
                "LOG" if any(l.get("log_fit") for l in out["lines"]) else "PRICE")
            # trigger-TF integrity: the chart's lines must come from the chart's
            # own TF — never from a higher one.
            out["metrics"]["trigger_tf_integrity"] = GL.trigger_tf_integrity(
                pattern_tf=str(md.get("chart_view_tf") or getattr(cand, "trigger_timeframe", "") or ""),
                trigger_tf=str(getattr(cand, "trigger_timeframe", "") or ""),
                pattern_source_tf=str(md.get("geometry_source_tf") or
                                      md.get("chart_view_tf") or
                                      getattr(cand, "trigger_timeframe", "") or ""))
        except Exception as exc:
            out["metrics"]["error"] = str(exc)[:160]
        out["pattern_instance_id"] = str(md.get("pattern_instance_id") or "")
        out["pattern_lineage_key"] = str(md.get("pattern_lineage_key") or "")
        out["selected_pattern_slug"] = str(md.get("selected_pattern_slug")
                                           or md.get("pattern_type") or "")
        out["law_state"] = str(md.get("law_state") or "")
    except Exception as exc:
        out["error"] = str(exc)[:200]
    return out


# ═══════════════════════════ candidates ═══════════════════════════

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
        signal_id=f"phase6-{symbol}-{tf}-{code}", symbol=symbol,
        style=a.get("style") or "SWING", setup_code=code, setup_name=code,
        strategy_fa=a.get("fa") or code, direction=direction, score=9,
        status="CONFIRMED", entry_zone_bottom=entry * 0.998,
        entry_zone_top=entry * 1.002, planned_entry=entry, sl=stop, tp1=target,
        tp2=target, rr_tp1=1.5, rr_tp2=2.5, bias=direction,
        trigger_timeframe=tf,
        market={"asset_class": "CRYPTO", "venue": "OURBIT"},
        metadata=md)


def render_setup(code: str, symbol: str, tf: str, want_lane: str = "") -> dict:
    from analysis import engine_perp, render_kit
    import bot.messages_v7 as M
    df = tape(symbol, tf, market="PERP").tail(400).reset_index(drop=True)
    a = engine_perp.analyze(df, tf, code)
    if not a:
        return {"kind": "setup", "setup_code": code, "symbol": symbol, "tf": tf,
                "status": "NO_PATTERN",
                "reject_reason": "NO_PATTERN_FOR_THIS_TAPE"}
    cand = _candidate(symbol, tf, code, a, df)
    try:
        render_kit.enrich_render(cand, df)
    except Exception as exc:
        return {"kind": "setup", "setup_code": code, "symbol": symbol, "tf": tf,
                "status": f"ENRICH_FAIL {type(exc).__name__}: {exc}",
                "reject_reason": "ENRICH_FAILED"}
    md = cand.metadata or {}
    lane = str(md.get("albrox_lane") or "")
    if want_lane == "ZONE" and lane and "LANEA" in lane:
        return {"kind": "setup", "setup_code": code, "symbol": symbol, "tf": tf,
                "status": "LANE_MISMATCH", "albrox_lane": lane,
                "reject_reason": "WANTED_ZONE_LANE_GOT_PATTERN_LANE"}
    if want_lane == "PATTERN" and lane and "LANEB" in lane:
        return {"kind": "setup", "setup_code": code, "symbol": symbol, "tf": tf,
                "status": "LANE_MISMATCH", "albrox_lane": lane,
                "reject_reason": "WANTED_PATTERN_LANE_GOT_ZONE_LANE"}
    png = M.generate_chart(df, cand, confirmed=True)
    out = OUT / f"{code}_{symbol}_{tf}.png"
    if png:
        out.write_bytes(png)
    geo = extract_geometry(cand, df)
    return {
        "kind": "setup", "setup_code": code, "symbol": symbol, "tf": tf,
        "pattern": a.get("slug"), "side": a.get("side"),
        "break_state": a["breakout"]["status"], "entry": a.get("entry"),
        "stop": a.get("stop"), "target": a.get("target"),
        "close": float(df["close"].iloc[-1]),
        "albrox_lane": lane or None,
        "albrox_origin": str(md.get("albrox_origin") or "") or None,
        "albrox_trigger": str(md.get("albrox_trigger") or "") or None,
        "png": str(out) if png else None, "bytes": len(png or b""),
        "geometry": geo,
        "status": "OK" if png else "NO_CHART",
    }


def render_spot(symbol: str, want_tf: str = "") -> dict:
    from analysis import spot_engine
    import bot.messages_v7 as M
    frames = {}
    for tf in spot_engine.SPOT_TRIGGERS:
        try:
            frames[tf] = tape(symbol, tf, market="SPOT").tail(300).reset_index(drop=True)
        except Exception:
            pass
    if want_tf and want_tf not in frames:
        frames[want_tf] = tape(symbol, want_tf, market="SPOT").tail(300).reset_index(drop=True)
    items = spot_engine.scan_spot_alerts(symbol, frames)
    if not items:
        return {"kind": "spot", "setup_code": "SPOT", "symbol": symbol,
                "tf": want_tf, "status": "NO_ALERT",
                "reject_reason": "NO_SPOT_ALERT_FOR_THIS_SYMBOL"}
    if want_tf:
        exact = [i for i in items if str(i.get("tf")) == want_tf]
        items = exact or items
    item = items[0]
    cand = spot_engine.build_spot_alert_candidate(item)
    df = frames[str(item.get("tf"))]
    png = M.generate_chart(df, cand, confirmed=True)
    out = OUT / f"SPOT_{symbol}_{item.get('tf')}.png"
    if png:
        out.write_bytes(png)
    geo = extract_geometry(cand, df)
    md = cand.metadata or {}
    return {
        "kind": "spot", "setup_code": "SPOT", "symbol": symbol,
        "tf": str(item.get("tf")),
        "pattern": item.get("pattern"), "alert_stage": item.get("stage"),
        "side": item.get("side"), "close": item.get("close"),
        "edge": item.get("edge"), "box_target": item.get("box_target"),
        "pattern_instance_id": str(md.get("pattern_instance_id") or ""),
        "png": str(out) if png else None, "bytes": len(png or b""),
        "geometry": geo,
        "status": "OK" if png else "NO_CHART",
    }


# ═══════════════════════════ main ═══════════════════════════

def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    _stub_kv()
    import matplotlib
    matplotlib.use("Agg")

    sha = commit_sha()
    branch = branch_name()
    fetched_at = pd.Timestamp.utcnow().isoformat()
    manifest = []

    for kind, code, symbol, tf, want_lane in JOBS:
        print(f"── {code} {symbol} {tf} …", flush=True)
        mkt = "SPOT" if kind == "spot" else "PERP"
        try:
            row = (render_setup(code, symbol, tf, want_lane) if kind == "setup"
                   else render_spot(symbol, tf))
        except Exception as exc:
            row = {"kind": kind, "setup_code": code, "symbol": symbol, "tf": tf,
                   "status": f"ERROR {type(exc).__name__}: {exc}",
                   "reject_reason": "RENDER_EXCEPTION"}
        # OHLCV evidence
        try:
            eff_tf = row.get("tf") or tf
            df = tape(symbol, eff_tf, market=mkt)
            tag = "perp" if mkt == "PERP" else "spot"
            csv_path = CACHE / f"ourbit_{tag}_{symbol}_{eff_tf}.csv"
            row["exchange"] = "Ourbit"
            row["api_endpoint"] = (PERP_BASE if mkt == "PERP" else SPOT_BASE)
            row["market_type"] = market_type(symbol) if mkt == "PERP" else "SPOT"
            row["timeframe"] = eff_tf
            row["candle_count"] = int(len(df))
            row["utc_start"] = str(df["timestamp"].iloc[0]) if len(df) else ""
            row["utc_end"] = str(df["timestamp"].iloc[-1]) if len(df) else ""
            row["fetch_timestamp_utc"] = fetched_at
            row["ohlcv_file"] = str(csv_path.relative_to(ROOT))
            row["ohlcv_sha256"] = sha256_file(csv_path) if csv_path.exists() else ""
        except Exception as exc:
            row["ohlcv_error"] = str(exc)[:160]
        row["code_commit_sha"] = sha
        row["code_branch"] = branch
        # the pivot/line JSON next to the PNG
        try:
            geo = row.get("geometry") or {}
            jpath = OUT / f"{code}_{symbol}_{row.get('tf')}_geometry.json"
            jpath.write_text(json.dumps(geo, ensure_ascii=False, indent=2,
                                        default=str), encoding="utf-8")
            row["geometry_json"] = str(jpath.relative_to(ROOT))
        except Exception as exc:
            row["geometry_json_error"] = str(exc)[:160]
        manifest.append(row)
        print(json.dumps({k: v for k, v in row.items() if k != "geometry"},
                         ensure_ascii=False), flush=True)

    (OUT / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8")
    print(f"\nmanifest → {OUT / 'manifest.json'}")


if __name__ == "__main__":
    main()
