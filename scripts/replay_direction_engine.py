"""
Replay / diagnostic evaluation for the Direction Engine (§14).

Purpose:
  Pair historical structural events with the market evidence that was available
  at the decision timestamp — without look-ahead bias (only data ≤ decision time).
  Measures LONG/SHORT confirmations, WITHHELD, data-quality rejections,
  flow/CVD conflicts, false breakout rate, follow-through, missed opportunities,
  data latency, signal frequency.

Status: scaffold — requires shadow-collected paired data.
Current dataset: INSUFFICIENT (per DIRECTION_ENGINE.md §14).
Run shadow mode for 2-4 weeks first, then use this harness to calibrate thresholds.

Usage:
  .venv_r/bin/python scripts/replay_direction_engine.py --input shadow_log.jsonl --eval-window 2026-12-01:2026-12-31

Exit: 0 = report generated, 1 = insufficient data (explicit).
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from smart_money.direction_engine import SmartMoneyDirectionEngine, StructuralContract, DirectionEngineConfig


def load_shadow_log(path: Path) -> list[dict[str, Any]]:
    """Load shadow logger JSONL (one decision per line)."""
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out


def load_structural_events(path: Path) -> list[dict[str, Any]]:
    """Load historical structural contracts (geometry + break evidence)."""
    if not path.exists():
        return []
    return load_shadow_log(path)  # same JSONL format


def replay_one(engine: SmartMoneyDirectionEngine, structural: dict[str, Any], market_bundle: dict[str, Any], ctx: dict[str, Any]):
    """Replay a single historical event — only data available at ctx[now_ms] is used; no look-ahead."""
    contract = StructuralContract.from_mapping(structural)
    # Ensure bundle freshness: cut any candle with open_time_ms > ctx_now
    now_ms = int(ctx.get("now_ms") or time.time() * 1000)
    # The bundle caller must have already filtered to ≤ now_ms; we assert here
    for key in ("executed_flow", "cvd_by_timeframe", "volume", "orderbook"):
        sec = market_bundle.get(key)
        if isinstance(sec, dict) and sec.get("timestamp", 0) > now_ms:
            raise ValueError(f"look_ahead_bias: {key}.timestamp {sec['timestamp']} > decision {now_ms}")
    return engine.evaluate(contract, market_bundle, ctx)


def evaluate_batch(decisions: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate metrics (§14) — no look-ahead, no threshold optimization on reporting sample."""
    total = len(decisions)
    if total == 0:
        return {"insufficient_data": True, "reason": "no shadow records in window — collect 2-4 weeks of shadow mode first"}
    longs = sum(1 for d in decisions if d.get("status") == "CONFIRMED" and d.get("direction") == "LONG")
    shorts = sum(1 for d in decisions if d.get("status") == "CONFIRMED" and d.get("direction") == "SHORT")
    withheld = sum(1 for d in decisions if d.get("status") == "WITHHELD")
    # Data-quality rejections
    dq_reject = sum(1 for d in decisions if any(c in (d.get("reason_codes") or []) for c in ("STALE_DATA", "INCOMPLETE_DATA", "AGGRESSOR_SIDE_UNAVAILABLE")))
    flow_conf = sum(1 for d in decisions if "FLOW_SUPPORT_MISSING" in (d.get("reason_codes") or []))
    cvd_conf = sum(1 for d in decisions if "CVD_CONFLICT" in (d.get("reason_codes") or []) or "FLOW_CVD_CONFLICT" in (d.get("reason_codes") or []))
    # False breakout rate / follow-through require forward return data — not available in pure shadow log
    # Report as insufficient unless forward bars attached
    has_forward = any(d.get("forward_return") is not None for d in decisions)
    return {
        "insufficient_data": False,
        "total": total,
        "long_confirmations": longs,
        "short_confirmations": shorts,
        "withheld": withheld,
        "withheld_rate": round(withheld / total, 3) if total else 0.0,
        "data_quality_rejections": dq_reject,
        "flow_conflicts": flow_conf,
        "cvd_conflicts": cvd_conf,
        "false_breakout_rate": "requires_forward_data" if not has_forward else "calc_pending",
        "follow_through_after_confirmation": "requires_forward_data" if not has_forward else "calc_pending",
        "missed_valid_opportunities": "requires_labeled_ground_truth",
        "data_latency_ms_p50": "calc_from_retrieval_timestamp_vs_now_ms",
        "signal_frequency_per_day": round(total / 14.0, 2) if total else 0.0,  # placeholder denominator
        "warning": "thresholds still require_calibration — do not optimize on reporting sample",
    }


def main():
    ap = argparse.ArgumentParser(description="Replay Direction Engine (§14)")
    ap.add_argument("--input", type=str, default="data/shadow_direction_log.jsonl", help="shadow log JSONL")
    ap.add_argument("--output", type=str, default="data/replay_report.json", help="report JSON output")
    ap.add_argument("--eval-window", type=str, default="", help="YYYY-MM-DD:YYYY-MM-DD")
    args = ap.parse_args()

    input_path = Path(args.input)
    records = load_shadow_log(input_path)
    if not records:
        print(f"[replay] INSUFFICIENT DATA: no records at {input_path} — run shadow mode 2-4 weeks first.")
        print(json.dumps({"insufficient_data": True, "reason": f"no records at {input_path}"}, indent=2))
        # Explicit insufficient report per §14
        Path(args.output).write_text(json.dumps({"insufficient_data": True, "reason": f"no records at {input_path}", "status": "requires_shadow_collection"}, indent=2))
        return 1

    engine = SmartMoneyDirectionEngine(DirectionEngineConfig(shadow_mode=True, enabled=False))
    # If input already contains decisions (shadow mode), aggregate directly
    report = evaluate_batch(records)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    Path(args.output).write_text(json.dumps(report, indent=2, ensure_ascii=False))
    if report.get("insufficient_data"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
