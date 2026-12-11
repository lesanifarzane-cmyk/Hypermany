#!/usr/bin/env python3
"""Render reproducible Spot proof from real Ourbit OHLC and project engines.

This script is intentionally read-only with respect to production services. It
loads frozen CSV inputs, asks the project's Spot detector for geometry, and
passes that exact immutable command to the production Spot renderer.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pandas as pd

from analysis import spot_adapter
from analysis.spot_pattern_engine import render_cryptocove_spot_chart


def _jsonable(value):
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if hasattr(value, "item"):
        try:
            return value.item()
        except Exception:
            pass
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def load_frame(path: Path) -> pd.DataFrame:
    frame = pd.read_csv(path)
    frame["timestamp"] = pd.to_datetime(frame["timestamp"])
    return frame


def detect(frame: pd.DataFrame, tf: str, lane: str) -> dict:
    if lane.upper() == "MACRO":
        rows = spot_adapter.detect_spot_macro_patterns(frame, tf, exclude=())
        if not rows:
            raise RuntimeError(f"no macro geometry on {tf}")
        return rows[0]
    command = spot_adapter.detect_spot_principal(frame, tf)
    if not command:
        raise RuntimeError(f"no principal geometry on {tf}")
    return command


def render_case(*, input_csv: Path, output_png: Path, symbol: str, tf: str,
                lane: str, stage: str, direction: str, confirmed: bool = False,
                command_json: Path | None = None) -> dict:
    frame = load_frame(input_csv)
    command = detect(frame, tf, lane)
    metadata = {
        "chart_view_tf": tf,
        "exchange": "OURBIT",
        "render_patterns": [command],
        "pattern_type": command.get("type"),
        "spot_alert_stage": stage,
        "spot_lane": lane.upper(),
        "spot_macro": lane.upper() == "MACRO",
        "public_code": f"VIVA-SPOT-PROOF-{symbol}-{tf.upper()}-{lane.upper()}",
        "chart_snapshot_at": str(pd.Timestamp(frame["timestamp"].iloc[-1], tz="UTC")),
    }
    candidate = SimpleNamespace(
        symbol=symbol,
        trigger_timeframe=tf,
        status=stage,
        direction=direction,
        signal_id=metadata["public_code"],
        planned_entry=float(frame["close"].iloc[-1]),
        sl=0.0,
        tp1=0.0,
        tp2=0.0,
        metadata=metadata,
    )
    png = render_cryptocove_spot_chart(frame, candidate, confirmed=confirmed)
    if len(png) < 1000:
        raise RuntimeError("renderer returned an empty/rejected chart")
    output_png.parent.mkdir(parents=True, exist_ok=True)
    output_png.write_bytes(png)
    record = {
        "symbol": symbol,
        "tf": tf,
        "lane": lane.upper(),
        "stage": stage,
        "direction": direction,
        "rows": len(frame),
        "input": str(input_csv),
        "output": str(output_png),
        "command": _jsonable(command),
    }
    if command_json:
        command_json.parent.mkdir(parents=True, exist_ok=True)
        command_json.write_text(json.dumps(record, indent=2, ensure_ascii=False))
    return record


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--tf", required=True)
    parser.add_argument("--lane", choices=("LIVE", "MACRO"), default="LIVE")
    parser.add_argument("--stage", default="NEAR_BREAK")
    parser.add_argument("--direction", choices=("LONG", "SHORT"), default="LONG")
    parser.add_argument("--confirmed", action="store_true")
    parser.add_argument("--command-json", type=Path)
    args = parser.parse_args()
    result = render_case(
        input_csv=args.input,
        output_png=args.output,
        symbol=args.symbol.upper(),
        tf=args.tf.lower(),
        lane=args.lane,
        stage=args.stage.upper(),
        direction=args.direction.upper(),
        confirmed=args.confirmed,
        command_json=args.command_json,
    )
    print(json.dumps({k: result[k] for k in (
        "symbol", "tf", "lane", "stage", "direction", "rows", "output")},
        indent=2))


if __name__ == "__main__":
    main()
