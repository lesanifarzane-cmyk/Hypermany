"""Rebuild the supplied PINWALL/PINVAL production examples without DB writes.

The script uses saved production trigger frames where available and public
Ourbit history for missing 2h frames/context.  It deliberately monkeypatches
public-code reservation and bot_kv with process-local stores: it is evidence
replay only and cannot mutate production.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
from pathlib import Path
from typing import Dict, Optional

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = Path("/home/user/Zaramonad1-regression-evidence-20261028")
OURBIT = "https://futures.ourbit.com/api/v1/contract/kline"

# signal timestamp is the opening timestamp of the detector-owned candle.
CASES = {
    "K119619": dict(symbol="ETCUSDT", tf="15m", style="DAYTRADE",
                    ts="2026-10-28 11:30", direction="LONG",
                    trigger="K119619_ETCUSDT_15m.csv"),
    "K130700": dict(symbol="SOLUSDT", tf="30m", style="SWING",
                    ts="2026-10-28 11:00", direction="LONG",
                    trigger="K130700_SOLUSDT_30m.csv"),
    "K232518": dict(symbol="ARBUSDT", tf="2h", style="SWING",
                    ts="2026-10-28 10:00", direction="SHORT"),
    "K240648": dict(symbol="ENAUSDT", tf="2h", style="SWING",
                    ts="2026-10-28 08:00", direction="SHORT",
                    trigger="pin_ENAUSDT_2h_to_20261028_0800.csv"),
    "K648295": dict(symbol="VVVUSDT", tf="30m", style="SWING",
                    ts="2026-10-28 11:30", direction="LONG",
                    trigger="K648295_VVVUSDT_30m.csv"),
    "K719698": dict(symbol="LINKUSDT", tf="4h", style="SWING",
                    ts="2026-10-28 08:00", direction="SHORT",
                    trigger="K719698_LINKUSDT_4h.csv"),
    "K799568": dict(symbol="ENAUSDT", tf="30m", style="SWING",
                    ts="2026-10-28 11:30", direction="SHORT",
                    trigger="K799568_ENAUSDT_30m.csv"),
    "K857666": dict(symbol="ETCUSDT", tf="2h", style="SWING",
                    ts="2026-10-28 10:00", direction="SHORT"),
    "K519497": dict(symbol="ONDOUSDT", tf="2h", style="SWING",
                    ts="2026-10-29 04:00", direction="LONG"),
}


def _venue_symbol(symbol: str) -> str:
    s = str(symbol).upper()
    return s[:-4] + "_USDT" if s.endswith("USDT") else s


def fetch_ourbit(symbol: str, interval: str, start, end) -> pd.DataFrame:
    start_s = int(pd.Timestamp(start, tz="UTC").timestamp()) if not isinstance(start, int) else start
    end_s = int(pd.Timestamp(end, tz="UTC").timestamp()) if not isinstance(end, int) else end
    url = f"{OURBIT}/{_venue_symbol(symbol)}"
    response = requests.get(url, params={"interval": interval, "start": start_s,
                                         "end": end_s}, timeout=30)
    response.raise_for_status()
    body = response.json()
    if not body.get("success"):
        raise RuntimeError(f"Ourbit error for {symbol}/{interval}: {body}")
    raw = body["data"]
    frame = pd.DataFrame({
        "timestamp": pd.to_datetime(raw["time"], unit="s"),
        "open": raw["open"], "high": raw["high"], "low": raw["low"],
        "close": raw["close"], "volume": raw.get("vol", [0] * len(raw["time"])),
    })
    return frame.sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)


def aggregate_2h(frame: pd.DataFrame) -> pd.DataFrame:
    d = frame.copy()
    d["timestamp"] = pd.to_datetime(d["timestamp"])
    d = d.set_index("timestamp").sort_index()
    count = d["close"].resample("2h", origin="epoch", label="left", closed="left").count()
    out = d.resample("2h", origin="epoch", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    )
    out = out[count >= 4].dropna().reset_index()
    return out


def exact_trigger(case: dict, refresh: bool = False) -> pd.DataFrame:
    if case.get("trigger"):
        path = EVIDENCE / case["trigger"]
        d = pd.read_csv(path, parse_dates=["timestamp"])
    else:
        symbol, stamp = case["symbol"], pd.Timestamp(case["ts"])
        path = EVIDENCE / f"pin_{symbol}_2h_to_{stamp:%Y%m%d_%H%M}.csv"
        if refresh or not path.exists():
            # 500 complete 2h bars fit under the venue's 2,000-row response cap.
            base = fetch_ourbit(symbol, "Min30", stamp - pd.Timedelta(days=41, hours=2),
                                stamp + pd.Timedelta(hours=2))
            d = aggregate_2h(base)
            d = d[d["timestamp"] <= stamp].tail(500).reset_index(drop=True)
            path.parent.mkdir(parents=True, exist_ok=True)
            d.to_csv(path, index=False)
        else:
            d = pd.read_csv(path, parse_dates=["timestamp"])
    stamp = pd.Timestamp(case["ts"])
    d = d[pd.to_datetime(d["timestamp"]) <= stamp].reset_index(drop=True)
    if d.empty or pd.Timestamp(d["timestamp"].iloc[-1]) != stamp:
        raise AssertionError(f"exact trigger bar absent: {case['symbol']} {case['tf']} {stamp}")
    return d


def exact_context(case: dict, refresh: bool = False) -> pd.DataFrame:
    stamp = pd.Timestamp(case["ts"])
    if case["style"] == "DAYTRADE":
        tf, interval, span = "4h", "Hour4", pd.Timedelta(days=120)
        # The trigger candle has closed, but the containing 4h candle has not.
        last_open = (stamp + pd.Timedelta(minutes=15)).floor("4h") - pd.Timedelta(hours=4)
    else:
        tf, interval, span = "1d", "Day1", pd.Timedelta(days=650)
        last_open = stamp.normalize() - pd.Timedelta(days=1)
    path = EVIDENCE / f"pin_{case['symbol']}_{tf}_context_to_{last_open:%Y%m%d_%H%M}.csv"
    if refresh or not path.exists():
        d = fetch_ourbit(case["symbol"], interval, last_open - span, last_open)
        d = d[d["timestamp"] <= last_open].tail(600).reset_index(drop=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        d.to_csv(path, index=False)
    else:
        d = pd.read_csv(path, parse_dates=["timestamp"])
    return d


def _production_payloads() -> Dict[str, dict]:
    path = EVIDENCE / "pin_codes_production_records.json"
    raw = json.loads(path.read_text()) if path.exists() else {}
    out: Dict[str, dict] = {}
    for code, records in raw.items():
        payload = None
        # Candidate payload has the immutable initial-alert prices. Prefer it.
        if records.get("candidates"):
            payload = records["candidates"][0].get("payload") or {}
        if payload:
            out[code] = payload
    # Records that had already promoted/purged by evidence collection.
    out.update({
        "K232518": {"signal_id": "viva-pinv-ARBUSDT-2h-2026-10-28 10:00",
                    "symbol": "ARBUSDT", "style": "SWING", "trigger_timeframe": "2h",
                    "direction": "SHORT", "planned_entry": 0.16823, "sl": 0.173697,
                    "tp1": 0.166884, "tp2": 0.161501},
        "K857666": {"signal_id": "viva-pinv-ETCUSDT-2h-2026-10-28 10:00",
                    "symbol": "ETCUSDT", "style": "SWING", "trigger_timeframe": "2h",
                    "direction": "SHORT", "planned_entry": 7.581, "sl": 7.874},
        "K519497": {"signal_id": "viva-pinv-ONDOUSDT-2h-2026-10-29 04:00",
                    "symbol": "ONDOUSDT", "style": "SWING", "trigger_timeframe": "2h",
                    "direction": "LONG", "planned_entry": 0.41, "sl": 0.396675,
                    "tp1": 0.41328, "tp2": 0.4264},
    })
    return out


def _apply_initial_identity(candidate, case: dict, code: str, payload: Optional[dict]):
    p = payload or {}
    candidate.signal_id = str(p.get("signal_id") or
                              f"viva-pinv-{case['symbol']}-{case['tf']}-{case['ts']}")
    candidate.symbol = case["symbol"]
    candidate.style = str(p.get("style") or case["style"])
    candidate.trigger_timeframe = str(p.get("trigger_timeframe") or case["tf"])
    candidate.direction = str(p.get("direction") or case["direction"])
    for attr, key in (("planned_entry", "planned_entry"), ("sl", "sl"),
                      ("tp1", "tp1"), ("tp2", "tp2")):
        value = p.get(key)
        if value not in (None, ""):
            setattr(candidate, attr, float(value))
    candidate.metadata["public_code"] = f"VIVA-PINWALL-{code}"
    candidate.metadata["chart_view_tf"] = case["tf"]
    candidate.metadata["market"] = "FUTURES"
    return candidate


def replay_one(code: str, case: dict, payloads: Dict[str, dict], *,
               refresh: bool = False, render: bool = True) -> dict:
    import analysis.setups_experimental as setups
    import data.fetcher as fetcher
    from config import get_settings
    from data.fetcher import MarketBundle

    trigger = exact_trigger(case, refresh=refresh)
    context = exact_context(case, refresh=refresh)
    ctx_tf = "4h" if case["style"] == "DAYTRADE" else "1d"
    bundle = MarketBundle(case["symbol"], {case["tf"]: trigger, ctx_tf: context}, {})

    import dataclasses
    settings = get_settings()
    replay_settings = dataclasses.replace(settings, full_scan_minutes=10**9)
    old_get_settings = setups.get_settings
    old_code = setups.generate_viva_public_code
    old_fetch = fetcher.get_klines
    setups.get_settings = lambda: replay_settings  # historical detector clock
    setups.generate_viva_public_code = lambda *_a, **_k: f"VIVA-PINWALL-{code}"
    def _local_klines(symbol, tf, limit=500, **_k):
        got = bundle.frames.get(str(tf).lower())
        return got if got is not None else trigger
    fetcher.get_klines = _local_klines
    try:
        candidate = setups.detect_pinbar_zone(bundle, case["style"])
    finally:
        setups.get_settings = old_get_settings
        setups.generate_viva_public_code = old_code
        fetcher.get_klines = old_fetch
    if candidate is None:
        return {"code": code, "symbol": case["symbol"], "tf": case["tf"],
                "status": "NO_CANDIDATE", "last": str(trigger.timestamp.iloc[-1])}
    candidate = _apply_initial_identity(candidate, case, code, payloads.get(code))
    md = candidate.metadata
    zones = copy.deepcopy(md.get("render_zones") or [])
    patterns = copy.deepcopy(md.get("render_patterns") or [])
    result = {
        "code": code, "symbol": case["symbol"], "tf": case["tf"],
        "status": "REPLAYED", "last": str(trigger.timestamp.iloc[-1]),
        "ohlc": [float(trigger.iloc[-1][k]) for k in ("open", "high", "low", "close")],
        "direction": candidate.direction,
        "signal_id": candidate.signal_id,
        "render_contract": md.get("pinval_render_contract"),
        "zone_kind": md.get("pin_zone_kind"),
        "zone_bias": md.get("pin_zone_bias"),
        "authorizing_zone": copy.deepcopy(md.get("pin_authorizing_zone")),
        "render_zones": zones,
        "render_patterns": patterns,
        "pattern_type": md.get("pattern_type"),
    }
    if render:
        # Keep snapshot/cache effects process-local. Never read or write bot_kv.
        import database.bot_kv as kv
        import data.fetcher as _render_fetcher
        from bot.messages_v7 import generate_chart
        store = {}
        old_get, old_set = kv.get_json, kv.set_json
        old_render_fetch = _render_fetcher.get_klines
        kv.get_json = lambda key, default=None: copy.deepcopy(store.get(key, default))
        kv.set_json = lambda key, value: store.__setitem__(key, copy.deepcopy(value))
        # An exact alert-time replay has no 2026-10-29 forming candle appended
        # to its 2026-10-28 tape. Return its own last closed rows to the live
        # probe; _live_candle then honestly decides that nothing newer exists.
        _render_fetcher.get_klines = lambda *_a, **_k: trigger.tail(3).reset_index(drop=True)
        try:
            png = generate_chart(trigger, candidate, confirmed=False)
        finally:
            kv.get_json, kv.set_json = old_get, old_set
            _render_fetcher.get_klines = old_render_fetch
        if png:
            out = EVIDENCE / f"render_pinwall_{case['symbol']}_{case['tf']}_{code}_final.png"
            out.write_bytes(png)
            result["render"] = str(out)
            result["render_bytes"] = len(png)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--codes", nargs="*", default=list(CASES))
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--no-render", action="store_true")
    args = parser.parse_args()
    payloads = _production_payloads()
    results = []
    for code in args.codes:
        if code not in CASES:
            raise SystemExit(f"unknown code: {code}")
        result = replay_one(code, CASES[code], payloads,
                            refresh=args.refresh, render=not args.no_render)
        results.append(result)
        print(json.dumps(result, ensure_ascii=False, default=str))
    out = EVIDENCE / "pin_hotfix_exact_replay_final.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2, default=str))
    print(out)


if __name__ == "__main__":
    main()
