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
    ("filename", "tf", "independent_single"),
    [
        ("PIPPINUSDT_1d_through_20261127.csv", "1d", False),
        # NES's former fallback has only three contacts; >3 is now mandatory.
        ("NESUSDT_4h_through_20261128.csv", "4h", False),
    ],
)
def test_invalid_named_pair_is_never_relabelled_as_its_selected_upper_rail(
        filename, tf, independent_single):
    frame = _fixture(filename)
    command = spot_adapter.detect_spot_principal(frame, tf)
    if not independent_single:
        assert command is None
        return
    # NES has a separately detected, complete local single line.  It carries no
    # rejected-pair provenance and therefore is not a downgrade of that pair.
    assert command["type"] == "TRENDLINE"
    assert command["trendline_direction"] == "DESCENDING"
    assert command["shape"] == "single"
    assert len(command["lines"]) == 1
    assert command["lines"][0]["side"] == "HIGH"
    assert command["lines"][0]["touch_count"] >= 4
    assert command["spot_pair_reject_reason"] == ""
    assert command["spot_geometry_contract"] == "SINGLE_4_TOUCH_WICK_V2"
    assert command["spot_local_geometry_contract"] == \
        "SPOT_LOCAL_TECHCLASSIC_V1"
    verdict = spot_adapter.validate_spot_public_geometry(command, frame)
    assert verdict.allowed, verdict.reason


def test_bmt_severe_opening_wick_pair_fails_closed_without_body_downgrade():
    frame = _fixture("BMTUSDT_1d_through_20261127.csv")
    assert spot_adapter.detect_spot_principal(frame, "1d") is None


def test_bmt_reject_never_allocates_the_public_renderer(monkeypatch):
    from analysis import spot_pattern_engine as renderer

    frame = _fixture("BMTUSDT_1d_through_20261127.csv")
    assert spot_adapter.detect_spot_principal(frame, "1d") is None
    monkeypatch.setattr(
        renderer.plt, "subplots",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("rejected geometry allocated a figure")))
    candidate = SimpleNamespace(
        symbol="BMTUSDT", trigger_timeframe="1d", status="NEAR_BREAK",
        direction="LONG", signal_id="VIVA-SPOT-BMT-REJECT",
        metadata={"render_patterns": [], "spot_lane": "LIVE"},
    )
    assert renderer.render_cryptocove_spot_chart(
        frame, candidate, confirmed=False) == b""


def test_selection_keeps_each_local_tf_and_drops_retired_macro_rows():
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
    # The 4h and 1d local products remain independent.  Every stale MACRO row
    # is discarded before ranking and therefore cannot consume a render seat.
    assert set(map(id, chosen)) == {id(live_weak), id(live_strong)}
    assert {it["tf"] for it in chosen} == {"4h", "1d"}
    assert all(not it.get("spot_macro") for it in chosen)


def test_macro_discovery_endpoint_is_silent_and_never_calls_detector(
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

    def analyze(_frame, lane, lookback=None):
        seen.append((lane, lookback))
        return {"kind": "pattern", "window": int(lookback)}

    monkeypatch.setattr(engine_spot, "analyze", analyze)

    def command(analysis, _frame):
        window = analysis["window"]
        return {
            "type": "RECTANGLE_BULLISH", "law_slug": "RECTANGLE_BULLISH",
            "shape": "parallel", "spot_analysis_window": window,
            "spot_geometry_quality": float(window),
            "lines": [
                {"side": "HIGH", "touch_indices": [0, 60, 120]},
                {"side": "LOW", "touch_indices": [20, 80]},
            ],
        }

    monkeypatch.setattr(spot_adapter, "analysis_to_render_pattern", command)
    monkeypatch.setattr(spot_adapter, "_spot_command_is_inside",
                        lambda _command, _frame: True)
    monkeypatch.setattr(spot_engine, "spot_pattern_fingerprint",
                        lambda item: f"macro-{item['spot_analysis_window']}")

    result = spot_adapter.detect_spot_macro_patterns(frame, "1d")
    assert seen == []
    assert result == []


def test_retired_macro_key_cannot_open_a_public_journey():
    live = spot_engine.spot_symbol_owner_key("btcusdt", "1d", "LIVE")
    assert live == spot_engine.spot_symbol_owner_key("BTCUSDT", "4h", "LIVE")

    claim = spot_engine.spot_chain_claim_stage(
        "BTCUSDT", "1d", "MACRO", "old-macro", "initial")
    assert claim["acquired"] is False
    assert claim["reason"] == "SPOT_MACRO_RETIRED"


def test_main_owner_registry_keeps_independent_geometry_seats(monkeypatch):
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

    assert main._spot_geometry_owner_commit(
        "BTCUSDT", "4h", "DYNAMIC_DESCENDING", "live-geometry", "LIVE")
    assert main._spot_geometry_owner_allows(
        "BTCUSDT", "4h", "DYNAMIC_DESCENDING", "live-geometry", "LIVE")
    assert main._spot_geometry_owner_allows(
        "BTCUSDT", "1d", "RECTANGLE_BULLISH", "other-local", "LIVE")
    assert main._spot_geometry_owner_commit(
        "BTCUSDT", "1d", "RECTANGLE_BULLISH", "other-local", "LIVE")
    owners = memory["spot_geometry_owner"]
    assert len(owners) == 2
    assert all("|TF|" in key and "|G|" in key for key in owners)


def test_line_watch_registry_ignores_retired_macro_edges(monkeypatch):
    from database import bot_kv

    memory = {}
    monkeypatch.setattr(bot_kv, "get_json",
                        lambda key, default=None: memory.get(key, default))
    monkeypatch.setattr(bot_kv, "set_json",
                        lambda key, value: memory.__setitem__(key, value) or True)

    line_watch.upsert("ETHUSDT", "1d", 100.0, geometry_id="live", spot_lane="LIVE")
    line_watch.upsert("ETHUSDT", "1d", 100.0, geometry_id="macro", spot_lane="MACRO")
    state = memory["line_watch"]
    assert set(state) == {"ETHUSDT|1d|HIGH"}
    assert state["ETHUSDT|1d|HIGH"]["spot_lane"] == "LIVE"


def test_macro_candidate_is_rejected_before_chain_lookup(monkeypatch):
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

    monkeypatch.setattr(
        bot_kv, "get_json",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("retired macro candidate touched chain storage")))
    assert spot_engine.build_spot_candidate(item) is None


def test_exact_100_scan_and_ten_chart_quality_ceiling_remain_hard_laws():
    source = (Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8")
    assert 'env_int("SPOT_SYMBOL_LIMIT", 100, minimum=100, maximum=100)' in source
    assert 1 <= spot_engine.SPOT_NEW_CHART_DAILY_CAP <= 10
