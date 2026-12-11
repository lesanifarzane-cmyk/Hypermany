#!/usr/bin/env python3
"""Render one frozen real tape with the Spot code from an arbitrary Git worktree."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from types import SimpleNamespace

parser = argparse.ArgumentParser()
parser.add_argument("--code-root", required=True, type=Path)
parser.add_argument("--input", required=True, type=Path)
parser.add_argument("--output", required=True, type=Path)
parser.add_argument("--record", required=True, type=Path)
parser.add_argument("--symbol", required=True)
parser.add_argument("--tf", required=True)
parser.add_argument("--lane", choices=("LIVE", "MACRO"), default="LIVE")
parser.add_argument("--stage", default="NEAR_BREAK")
parser.add_argument("--direction", choices=("LONG", "SHORT"), default="LONG")
args = parser.parse_args()

sys.path.insert(0, str(args.code_root.resolve()))

import pandas as pd
from analysis import spot_adapter
from analysis import spot_pattern_engine as renderer


def jsonable(value):
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if hasattr(value, "item"):
        try:
            return value.item()
        except Exception:
            pass
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


frame = pd.read_csv(args.input)
frame["timestamp"] = pd.to_datetime(frame["timestamp"])
if args.lane == "MACRO":
    commands = spot_adapter.detect_spot_macro_patterns(frame, args.tf, exclude=())
    command = commands[0] if commands else None
else:
    command = spot_adapter.detect_spot_principal(frame, args.tf)
if not command:
    raise SystemExit("NO_COMMAND")
metadata = {
    "chart_view_tf": args.tf,
    "exchange": "OURBIT",
    "render_patterns": [command],
    "pattern_type": command.get("type"),
    "spot_alert_stage": args.stage,
    "spot_lane": args.lane,
    "spot_macro": args.lane == "MACRO",
    "public_code": f"HIST-{args.symbol}-{args.tf}-{args.lane}",
    "chart_snapshot_at": str(pd.Timestamp(frame["timestamp"].iloc[-1], tz="UTC")),
}
candidate = SimpleNamespace(
    symbol=args.symbol,
    trigger_timeframe=args.tf,
    status=args.stage,
    direction=args.direction,
    signal_id=metadata["public_code"],
    planned_entry=float(frame["close"].iloc[-1]),
    sl=0.0,
    tp1=0.0,
    tp2=0.0,
    metadata=metadata,
)
minimum = renderer._spot_minimum_visible_bars(args.tf)
context = renderer._spot_context_fraction(args.tf)
start = renderer._spot_render_start(frame, command, minimum_bars=minimum,
                                    context_fraction=context)
png = renderer.render_cryptocove_spot_chart(frame, candidate, confirmed=False)
args.output.parent.mkdir(parents=True, exist_ok=True)
if png:
    args.output.write_bytes(png)
record = {
    "symbol": args.symbol,
    "tf": args.tf,
    "lane": args.lane,
    "stage": args.stage,
    "direction": args.direction,
    "source_rows": len(frame),
    "render_start": int(start),
    "visible_rows": int(len(frame) - start),
    "minimum_visible_bars": int(minimum),
    "context_fraction": float(context),
    "render_bytes": len(png),
    "type": command.get("type"),
    "analysis_window": command.get("spot_analysis_window"),
    "macro_window": command.get("spot_macro_window"),
    "x0": command.get("x0"),
    "x1": command.get("x1"),
    "line_count": len(command.get("lines") or []),
    "lines": [{
        "side": line.get("side"),
        "x0": line.get("x0"),
        "x1": line.get("x1"),
        "touch_indices": line.get("touch_indices"),
        "log_slope": line.get("log_slope"),
        "log_intercept": line.get("log_intercept"),
    } for line in (command.get("lines") or [])],
    "command": jsonable(command),
}
args.record.parent.mkdir(parents=True, exist_ok=True)
args.record.write_text(json.dumps(record, ensure_ascii=False, indent=2))
print(json.dumps({k: record[k] for k in [
    "symbol", "tf", "lane", "type", "analysis_window", "macro_window",
    "source_rows", "render_start", "visible_rows", "x0", "x1",
    "line_count", "render_bytes"]}, indent=2))
