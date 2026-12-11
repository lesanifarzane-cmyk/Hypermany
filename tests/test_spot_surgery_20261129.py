"""Locked acceptance contract for the 2026-11-29 Spot geometry/macro surgery."""
from __future__ import annotations

import hashlib
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
from PIL import Image
import pytest

from analysis import engine_spot, line_watch, spot_adapter, spot_engine


FIXTURES = Path(__file__).parent / "fixtures" / "spot_surgery_20261129"


def _fixture(name: str) -> pd.DataFrame:
    return pd.read_csv(FIXTURES / name)


def test_supplied_visual_and_ohlcv_acceptance_fixtures_are_immutable():
    manifest = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["contract"] == "SPOT_SURGERY_20261129_V1"
    assert manifest["acceptance"]["box_width_candles"] == 16
    assert len(manifest["files"]) == 7
    for item in manifest["files"]:
        path = FIXTURES / item["file"]
        assert path.is_file()
        assert path.stat().st_size == item["bytes"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == item["sha256"]


@pytest.mark.parametrize(
    ("filename", "tf", "reason"),
    [
        ("PIPPINUSDT_1d_through_20261127.csv", "1d",
         "PATTERN_EDGES_TEMPORALLY_DISJOINT"),
        ("NESUSDT_4h_through_20261128.csv", "4h",
         "PATTERN_EDGES_TEMPORALLY_DISJOINT"),
    ],
)
def test_invalid_lower_edge_is_downgraded_to_the_selected_upper_rail(
        filename, tf, reason):
    frame = _fixture(filename)
    command = spot_adapter.detect_spot_principal(frame, tf)
    assert command is not None
    assert command["type"] == "DYNAMIC_DESCENDING"
    assert command["shape"] == "single"
    assert len(command["lines"]) == 1
    assert command["lines"][0]["side"] == "HIGH"
    assert command["lines"][0]["touch_count"] >= 3
    assert command["spot_pair_reject_reason"] == reason
    assert command["spot_geometry_contract"] == "SINGLE_3_TOUCH_WICK_V1"
    verdict = spot_adapter.validate_spot_public_geometry(command, frame)
    assert verdict.allowed, verdict.reason


def test_bmt_severe_opening_wick_uses_detector_owned_body_anchor_only():
    frame = _fixture("BMTUSDT_1d_through_20261127.csv")
    command = spot_adapter.detect_spot_principal(frame, "1d")
    assert command is not None
    assert command["type"] == "DYNAMIC_DESCENDING"
    assert command["shape"] == "single"
    assert command["spot_pair_reject_reason"] == \
        "UPPER_SPIKE_REQUIRES_BODY_SINGLE_RAIL"
    assert command["spot_geometry_contract"] == "SINGLE_3_TOUCH_BODY_V1"
    assert command["spot_body_adjusted_upper"] is True
    assert len(command["lines"]) == 1
    line = command["lines"][0]
    assert line["body_anchor_indices"] == [115]
    body_point = next(point for point in line["points"] if point["index"] == 115)
    body_top = max(float(frame["open"].iloc[115]), float(frame["close"].iloc[115]))
    assert body_point["anchor_basis"] == "SEVERE_SPIKE_BODY_TOP"
    assert body_point["price"] == pytest.approx(body_top)
    assert body_point["price"] < float(frame["high"].iloc[115])
    verdict = spot_adapter.validate_spot_public_geometry(command, frame)
    assert verdict.allowed, verdict.reason


def test_bmt_body_rail_survives_the_real_public_renderer(monkeypatch):
    from analysis.spot_pattern_engine import render_cryptocove_spot_chart

    monkeypatch.delenv("SPOT_CHART_DPI", raising=False)
    frame = _fixture("BMTUSDT_1d_through_20261127.csv")
    command = spot_adapter.detect_spot_principal(frame, "1d")
    assert command["spot_geometry_contract"] == "SINGLE_3_TOUCH_BODY_V1"
    candidate = SimpleNamespace(
        symbol="BMTUSDT", trigger_timeframe="1d", status="NEAR_BREAK",
        direction="LONG", signal_id="VIVA-SPOT-BMT-BODY-RAIL",
        metadata={
            "chart_view_tf": "1d", "exchange": "OURBIT",
            "render_patterns": [command], "pattern_type": command["type"],
            "spot_alert_stage": "NEAR_BREAK",
            "public_code": "VIVA-SPOT-BMT-BODY-RAIL",
        },
    )
    png = render_cryptocove_spot_chart(frame, candidate, confirmed=False)
    assert len(png) > 1_000
    with Image.open(BytesIO(png)) as image:
        assert image.size == (2304, 1296)


def test_live_selection_and_macro_selection_have_independent_owners():
    live_weak = {"symbol": "BTCUSDT", "tf": "4h", "stage": "TOUCH",
                 "pattern_commands": [{"spot_geometry_quality": 10.0}]}
    live_strong = {"symbol": "BTCUSDT", "tf": "1d", "stage": "TOUCH",
                   "pattern_commands": [{"spot_geometry_quality": 20.0}]}
    macro_1d_weak = {
        "symbol": "BTCUSDT", "tf": "1d", "stage": "MACRO_INSIDE",
        "spot_macro": True,
        "pattern_commands": [{"spot_macro": True, "spot_geometry_quality": 30.0}],
    }
    macro_1d_strong = {
        "symbol": "BTCUSDT", "tf": "1d", "stage": "MACRO_INSIDE",
        "spot_macro": True,
        "pattern_commands": [{"spot_macro": True, "spot_geometry_quality": 40.0}],
    }
    macro_3d = {
        "symbol": "BTCUSDT", "tf": "3d", "stage": "MACRO_INSIDE",
        "spot_macro": True,
        "pattern_commands": [{"spot_macro": True, "spot_geometry_quality": 35.0}],
    }
    chosen = spot_engine.select_best_spot_timeframe([
        live_weak, live_strong, macro_1d_weak, macro_1d_strong, macro_3d])
    # 2026-12-03 owner order («چارت‌های کوتاه مدت کجا رفتند؟»): the short 4h lane
    # is its own product, so a symbol may publish one geometry per TIMEFRAME on
    # the live lane instead of one geometry for the whole lane. The two 1d
    # geometries (live and macro) still compete and the stronger macro wins, and
    # the 4h live geometry is no longer silently replaced by the 1d one.
    # live 4h survives, the daily live seat goes to the stronger daily geometry
    # (live_strong and macro_1d_strong share only their tf, not their lane, so
    # both daily rows are present) and the 3d macro keeps its own seat
    assert set(map(id, chosen)) == {
        id(live_weak), id(live_strong), id(macro_1d_strong), id(macro_3d)}
    # one seat per (symbol, lane, timeframe): the daily live and daily macro
    # geometries stay independent, and no lane can win twice on one timeframe
    assert len({(it["tf"], bool(it.get("spot_macro"))) for it in chosen}) == 4


def test_macro_discovery_uses_long_windows_and_returns_one_distinct_inside_shape(
        monkeypatch):
    frame = pd.DataFrame({
        "timestamp": pd.date_range("2025-01-01", periods=400, freq="1D"),
        "open": [100.0] * 400, "high": [110.0] * 400,
        "low": [90.0] * 400, "close": [100.0] * 400,
        "volume": [1000.0] * 400,
    })
    seen = []

    monkeypatch.setattr(engine_spot, "spot_analysis_windows",
                        lambda length, tf: (350, 400))

    def analyze(_frame, lane, lookback=None, *, selection_lane="LIVE"):
        seen.append((lane, lookback, selection_lane))
        return {"kind": "pattern", "window": int(lookback)}

    monkeypatch.setattr(engine_spot, "analyze", analyze)

    def command(analysis, _frame):
        window = analysis["window"]
        if window == 350:
            high_touches, low_touches, weak_age = [200, 300, 390], [220, 360], 39
        else:
            high_touches, low_touches, weak_age = [100, 280, 390], [120, 350], 49
        return {
            "type": "RECTANGLE_BULLISH", "law_slug": "RECTANGLE_BULLISH",
            "shape": "parallel", "spot_analysis_window": window,
            "spot_geometry_quality": float(window),
            "spot_pair_overlap_ratio": 1.0,
            "spot_weak_edge_age_bars": weak_age,
            "lines": [
                {"side": "HIGH", "touch_indices": high_touches},
                {"side": "LOW", "touch_indices": low_touches},
            ],
        }

    monkeypatch.setattr(spot_adapter, "analysis_to_render_pattern", command)
    monkeypatch.setattr(spot_adapter, "_spot_command_is_inside",
                        lambda _command, _frame: True)
    monkeypatch.setattr(spot_engine, "spot_pattern_fingerprint",
                        lambda item: f"macro-{item['spot_analysis_window']}")

    result = spot_adapter.detect_spot_macro_patterns(frame, "1d")
    assert seen == [("1d", 350, "MACRO"), ("1d", 400, "MACRO")]
    assert len(result) == 1
    assert result[0]["spot_macro"] is True
    assert result[0]["spot_lane"] == "MACRO"
    assert result[0]["spot_macro_window"] == 400


def test_live_and_macro_keys_never_share_position_or_public_journey():
    live = spot_engine.spot_symbol_owner_key("btcusdt", "1d", "LIVE")
    macro_1d = spot_engine.spot_symbol_owner_key("BTCUSDT", "1d", "MACRO")
    macro_3d = spot_engine.spot_symbol_owner_key("BTCUSDT", "3d", "MACRO")
    assert live == spot_engine.spot_symbol_owner_key("BTCUSDT", "4h", "LIVE")
    assert len({live, macro_1d, macro_3d}) == 3

    from bot.messages_v7 import _spot_ladder_chain_key
    assert _spot_ladder_chain_key("BTCUSDT", "1d", "RECTANGLE") == \
        "spot_chain|BTCUSDT|1D"
    assert _spot_ladder_chain_key("BTCUSDT", "1d", "RECTANGLE", "MACRO") == \
        "spot_chain|BTCUSDT|1D|MACRO"


def test_main_owner_registry_isolates_live_and_each_macro_tf(monkeypatch):
    import main
    from database import bot_kv

    memory = {}
    monkeypatch.setattr(bot_kv, "get_json",
                        lambda key, default=None: memory.get(key, default))

    def set_json(key, value):
        memory[key] = value
        return True

    monkeypatch.setattr(bot_kv, "set_json", set_json)
    monkeypatch.setattr(spot_engine, "spot_positions_open", lambda: {})

    main._spot_symbol_position_commit("BTCUSDT", "4h", "LIVE")
    assert main._spot_symbol_position_open("BTCUSDT", "1d", "LIVE")
    assert not main._spot_symbol_position_open("BTCUSDT", "1d", "MACRO")

    main._spot_symbol_position_commit("BTCUSDT", "1d", "MACRO")
    assert main._spot_symbol_position_open("BTCUSDT", "1d", "MACRO")
    assert not main._spot_symbol_position_open("BTCUSDT", "3d", "MACRO")

    assert main._spot_geometry_owner_commit(
        "BTCUSDT", "4h", "DYNAMIC_DESCENDING", "live-geometry", "LIVE")
    assert main._spot_geometry_owner_commit(
        "BTCUSDT", "1d", "RECTANGLE_BULLISH", "macro-geometry", "MACRO")
    assert main._spot_geometry_owner_allows(
        "BTCUSDT", "4h", "DYNAMIC_DESCENDING", "live-geometry", "LIVE")
    assert main._spot_geometry_owner_allows(
        "BTCUSDT", "1d", "RECTANGLE_BULLISH", "macro-geometry", "MACRO")


def test_line_watch_registry_keeps_live_and_macro_edges_separate(monkeypatch):
    from database import bot_kv

    memory = {}
    monkeypatch.setattr(bot_kv, "get_json",
                        lambda key, default=None: memory.get(key, default))
    monkeypatch.setattr(bot_kv, "set_json",
                        lambda key, value: memory.__setitem__(key, value) or True)

    line_watch.upsert("ETHUSDT", "1d", 100.0, geometry_id="live", spot_lane="LIVE")
    line_watch.upsert("ETHUSDT", "1d", 100.0, geometry_id="macro", spot_lane="MACRO")
    state = memory["line_watch"]
    assert set(state) == {"ETHUSDT|1d|HIGH", "ETHUSDT|1d|HIGH|MACRO"}
    assert state["ETHUSDT|1d|HIGH"]["spot_lane"] == "LIVE"
    assert state["ETHUSDT|1d|HIGH|MACRO"]["spot_lane"] == "MACRO"


def test_macro_candidate_inherits_lane_and_reuses_only_macro_chain(monkeypatch):
    from database import bot_kv

    pattern = {
        "type": "RECTANGLE_BULLISH", "spot_macro": True,
        "spot_macro_window": 400, "lines": [],
    }
    item = {
        "symbol": "BTCUSDT", "tf": "1d", "pattern": "RECTANGLE_BULLISH",
        "pattern_fa": "مستطیل صعودی", "rule_fa": "قاعده",
        "entry": 100.0, "sl": 90.0, "targets": [110.0, 120.0, 130.0],
        "weights": [60.0, 20.0, 20.0], "pattern_commands": [pattern],
        "spot_pattern_id": "macro-id", "detected_at": "2026-11-29T00:00:00+00:00",
    }

    def get_json(key, default=None):
        if key == "spot_chain|BTCUSDT|1D|MACRO":
            return {"geometry_id": "macro-id", "code": "VIVA-SPOT-Y654321"}
        if key == "spot_chain|BTCUSDT|1D":
            return {"geometry_id": "live-id", "code": "VIVA-SPOT-Y111111"}
        return default

    monkeypatch.setattr(bot_kv, "get_json", get_json)
    candidate = spot_engine.build_spot_candidate(item)
    assert candidate.metadata["spot_macro"] is True
    assert candidate.metadata["spot_lane"] == "MACRO"
    assert candidate.metadata["spot_macro_window"] == 400
    assert candidate.metadata["public_code"] == "VIVA-SPOT-Y654321"


def test_top_200_scan_and_ten_chart_quality_ceiling_remain_hard_laws():
    source = (Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8")
    assert 'env_int("SPOT_SYMBOL_LIMIT", 200' in source
    assert 1 <= spot_engine.SPOT_NEW_CHART_DAILY_CAP <= 10
