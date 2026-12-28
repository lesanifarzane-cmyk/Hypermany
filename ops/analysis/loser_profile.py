#!/usr/bin/env python3
"""Loser profiling over the durable outcome log (owner 2026-12-27).

Pairs OPEN->CLOSE rows by public code (FIFO) and breaks the cohort
down by the dimensions that matter for tuning the quality rules:
24h-turnover bucket at entry, direction, close reason, lane,
direction-aligned 15m buy share, and repeat-loser symbols.

Run where the data lives (DB env configured, Railway shell or bot
host)::

    python ops/analysis/loser_profile.py            # DB + JSONL merged
    HYPERMANY_OUTCOME_LOG=path.jsonl python ops/analysis/loser_profile.py

Rows written before the 2026-12-27 instrumentation have no entry
features — they land in the ``no-data`` buckets, which is itself the
coverage figure to watch shrink over time.
"""
from __future__ import annotations

import os
import sys
from collections import Counter, defaultdict
from typing import Any, Mapping

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from smart_money.outcome_log import _row_pnl_usd, load_outcomes  # noqa: E402


def pair_trades(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """FIFO-pair OPEN/CLOSE events by public code."""
    opens: dict[str, list[dict[str, Any]]] = defaultdict(list)
    pairs: list[dict[str, Any]] = []
    for r in sorted(rows, key=lambda x: int(x.get("ts_ms") or 0)):
        code = str(r.get("code") or "")
        if not code:
            continue
        if r.get("event") == "OPEN":
            opens[code].append(r)
        elif r.get("event") == "CLOSE" and opens.get(code):
            pairs.append({"open": opens[code].pop(0), "close": r})
    return pairs


def _extra(row: Mapping[str, Any]) -> dict[str, Any]:
    ex = row.get("extra")
    return dict(ex) if isinstance(ex, Mapping) else {}


def _reason_bucket(reason: str) -> str:
    r = str(reason or "").upper()
    for token in ("TP3", "TP2", "TP1", "SL", "TIME_STOP", "TRAIL",
                  "EMERGENCY", "ZONE", "FLOW"):
        if token in r:
            return token
    return r or "UNKNOWN"


def _vol_bucket(v: float | None) -> str:
    if v is None:
        return "no-data"
    if v < 750_000:
        return "<750K"
    if v < 1_000_000:
        return "750K-1M"
    if v < 3_000_000:
        return "1-3M"
    if v < 7_000_000:
        return "3-7M"
    return ">7M"


def _stop_bucket(frac: float | None) -> str:
    if frac is None:
        return "no-data"
    if frac < 0.02:
        return "<2%"
    if frac < 0.035:
        return "2-3.5%"
    if frac < 0.05:
        return "3.5-5%"
    return ">5%"


def _share_bucket(share: float | None) -> str:
    if share is None:
        return "no-data"
    if share < 0.45:
        return "<45%"
    if share < 0.55:
        return "45-55%"
    if share < 0.65:
        return "55-65%"
    return ">65%"


def _stats(pairs: list[dict[str, Any]]) -> dict[str, float]:
    pnls = [_row_pnl_usd(p["close"], 100.0, 20.0) for p in pairs]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    return {
        "n": float(len(pairs)),
        "winrate": round(100.0 * len(wins) / len(pnls), 1) if pnls else 0.0,
        "net_usd": round(sum(pnls), 2),
        "avg_win": round(sum(wins) / len(wins), 2) if wins else 0.0,
        "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0.0,
    }


def summarize(pairs: list[dict[str, Any]]) -> dict[str, Any]:
    """Pure aggregation (unit-tested); ``main`` only prints it."""
    def _group(keyfn):
        groups: dict[str, list] = defaultdict(list)
        for p in pairs:
            groups[keyfn(p)].append(p)
        return {k: _stats(v) for k, v in sorted(groups.items())}

    def _vol(p):
        return _vol_bucket(_f(_extra(p["open"]), "vol_24h_usd"))

    def _share(p):
        bs = _f(_extra(p["open"]), "buy_share_15m")
        if bs is None:
            return "no-data"
        if str(p["close"].get("direction") or "").upper() == "SHORT":
            bs = 1.0 - bs
        return _share_bucket(bs)

    loser_symbols = Counter(
        str(p["close"].get("symbol") or "?")
        for p in pairs if _row_pnl_usd(p["close"], 100.0, 20.0) <= 0)
    return {
        "overall": _stats(pairs),
        "by_vol24h": _group(_vol),
        "by_direction": _group(
            lambda p: str(p["close"].get("direction") or "?")),
        "by_reason": _group(
            lambda p: _reason_bucket(str(p["close"].get("reason") or ""))),
        "by_lane": _group(lambda p: str(p["close"].get("lane") or "?")),
        "by_buy_share_15m_aligned": _group(_share),
        "by_stop_frac": _group(
            lambda p: _stop_bucket(_f(_extra(p["open"]), "stop_frac"))),
        # Legality evidence (owner 2026-12-28): trend state and
        # last-closed-candle direction recorded at entry (OPEN extra).
        "by_trend_state": _group(
            lambda p: str(_extra(p["open"]).get("trend_state") or "no-data")),
        "by_candle_last_dir": _group(
            lambda p: str(_extra(p["open"]).get("candle_last_dir")
                          or "no-data")),
        "top_loser_symbols": loser_symbols.most_common(10),
    }


def _f(ex: Mapping[str, Any], key: str) -> float | None:
    v = ex.get(key)
    if v is None:
        return None
    try:
        return float(v)
    except Exception:
        return None


def _fmt_group(title: str, group: dict[str, Any]) -> list[str]:
    lines = [f"\n== {title} =="]
    for k, s in group.items():
        lines.append(
            f"  {k:<14} n={int(s['n']):<5} win={s['winrate']}% "
            f"net=${s['net_usd']:+.2f} avgW=${s['avg_win']:+.2f} "
            f"avgL=${s['avg_loss']:+.2f}")
    return lines


def main(argv: list[str] | None = None) -> int:
    rows = load_outcomes()
    pairs = pair_trades(rows)
    rep = summarize(pairs)
    o = rep["overall"]
    print("=== Loser profile (paired OPEN/CLOSE by code) ===")
    print(f"paired trades: {int(o['n'])}  winrate: {o['winrate']}%  "
          f"net: ${o['net_usd']:+.2f}  avgW: ${o['avg_win']:+.2f}  "
          f"avgL: ${o['avg_loss']:+.2f}")
    for line in (
            _fmt_group("by 24h turnover at entry", rep["by_vol24h"])
            + _fmt_group("by direction", rep["by_direction"])
            + _fmt_group("by close reason", rep["by_reason"])
            + _fmt_group("by lane", rep["by_lane"])
            + _fmt_group("by aligned 15m buy share",
                         rep["by_buy_share_15m_aligned"])
            + _fmt_group("by stop distance at entry", rep["by_stop_frac"])
            + _fmt_group("by trend state at entry", rep["by_trend_state"])
            + _fmt_group("by last-candle direction at entry",
                         rep["by_candle_last_dir"])):
        print(line)
    print("\n== top loser symbols ==")
    for sym, n in rep["top_loser_symbols"]:
        print(f"  {sym:<14} losses={n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
