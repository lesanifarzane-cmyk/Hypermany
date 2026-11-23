"""2026-10-27 TECHCLASSIC native-geometry incident regressions.

The four public codes below are the supplied screenshot/database cases.  These
are deliberately compact, non-secret incident fixtures: only the fields needed
to prove geometry/timeframe/break-direction identity are retained.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from analysis.models import SignalCandidate


_FROZEN_TECHCLASSIC_SHA256 = (
    "294fd1b4fe21e44bdcc5df0543f6dc28f709fdfd5965b6f7154584ae8a608417"
)
_ADA_NATIVE_GOLDEN_SHA256 = (
    "b0c791efaeb11d0b6c85cad4a2aa581503823ad2b44262a5ad24a83e01cc913a"
)


def test_techclassic_source_is_byte_frozen():
    """The audit repair must never change the detector/owner implementation."""
    source = Path(__file__).resolve().parents[1] / "analysis" / "techclassic.py"
    assert hashlib.sha256(source.read_bytes()).hexdigest() == _FROZEN_TECHCLASSIC_SHA256


def _candidate(*, signal_id="TC-OK", direction="LONG", trigger_tf="2h", metadata=None):
    now = datetime(2026, 10, 27, 0, 0, tzinfo=timezone.utc)
    return SignalCandidate(
        signal_id=signal_id, symbol="ADAUSDT", style="SWING",
        setup_code="TECHCLASSIC", setup_name="TECNOCLASIC", strategy_fa="x",
        direction=direction, score=8, status="APPROACHING",
        entry_zone_bottom=0.203, entry_zone_top=0.205, planned_entry=0.204,
        sl=0.195 if direction == "LONG" else 0.214,
        tp1=0.214 if direction == "LONG" else 0.194,
        tp2=0.224 if direction == "LONG" else 0.184,
        rr_tp1=1.2, rr_tp2=2.2, bias="BULLISH", trigger_timeframe=trigger_tf,
        market={"turnover24h": 1e8, "spread_pct": 0.03},
        metadata=dict(metadata or {}), created_at=now.isoformat(),
    )


def _points(prefix="2026-10-20"):
    t0 = pd.Timestamp(prefix)
    return [
        {"timestamp": str(t0), "price": 0.2100},
        {"timestamp": str(t0 + pd.Timedelta(hours=8)), "price": 0.2070},
        {"timestamp": str(t0 + pd.Timedelta(hours=16)), "price": 0.2050},
    ]


def _owned(*, tf="2h", break_direction="UP", pattern="WEDGE_FALLING"):
    return {
        "type": pattern, "tf": tf, "trade_geometry": True,
        "engine_geometry": True, "geometry_owner": "TECHCLASSIC_DETECTOR",
        "break_direction": break_direction, "break_side": "upper",
        "break_state": "BREAK", "pattern_id": "native-pattern-1",
        "lines": [
            {"side": "upper", "points": _points()},
            {"side": "lower", "points": [
                {"timestamp": q["timestamp"], "price": q["price"] - 0.007}
                for q in _points()
            ]},
        ],
    }


def _coherent_metadata():
    return {
        "tc_owned": True,
        "strategy_variant": "VIVA_TLBREAK",
        "geometry_timeframe_contract": "TRIGGER_NATIVE_V1",
        "pattern_origin_tf": "2h",
        "mtf_context_tf": "1d",
        "technoclassic": {"kind": "break", "pattern": "WEDGE_FALLING",
                           "pattern_tf": "2h", "side": "upper"},
        "break_direction": "UP",
        "render_patterns_trade": [_owned()],
        "render_patterns": [_owned()],
        "selected_pattern_pid": "native-pattern-1",
        "technical_confirmation_complete": False,
    }


def _ada_2h_fixture():
    import json
    from pathlib import Path
    path = (Path(__file__).resolve().parents[1] / "ops" / "diag" / "fixtures"
            / "techclassic_ada_t608483_2h_20261027.json")
    payload = json.loads(path.read_text(encoding="utf-8"))
    frame = pd.DataFrame(payload["rows"])
    frame["timestamp"] = pd.to_datetime(frame["timestamp"])
    return frame


def test_exact_ada_native_lifecycle_is_2h_wedge_watch_then_long_break():
    """Real public candles: 20:00 is a LONG wedge watch; 00:00 is its UP break."""
    from analysis.pattern_engine import _native_classic_shape_events
    from analysis.techclassic import techclassic_prebreak

    frame = _ada_2h_fixture()
    watch = frame[frame["timestamp"] <= pd.Timestamp("2026-10-26 20:00:00")].tail(140)
    pre = techclassic_prebreak(watch, "2h", "ADAUSDT",
                               live_price=float(watch["close"].iloc[-1]))
    assert len(pre) == 1
    assert (pre[0]["pattern"], pre[0]["direction"], pre[0]["break_direction"],
            pre[0]["state"]) == ("WEDGE_FALLING", "LONG", "UP", "BREAK_READY")
    # The watch candidate freezes that same object and already satisfies the
    # identity contract; only a future close/TOHOM may change its lifecycle.
    from analysis.prebreak_lane import build_watch_candidate
    from analysis.techclassic import tc_geometry_contract
    pre[0]["symbol"] = "ADAUSDT"
    watch_candidate = build_watch_candidate(pre[0], watch)
    assert tc_geometry_contract(watch_candidate) == (True, "", "")
    assert watch_candidate.metadata["pattern_origin_tf"] == "2h"
    assert watch_candidate.metadata["render_patterns_trade"][0]["pid"] == pre[0]["pattern_id"]
    has_watch, early_events = _native_classic_shape_events(watch.reset_index(drop=True), "2h")
    assert has_watch is True and early_events == []  # no premature trade

    broken = frame[frame["timestamp"] <= pd.Timestamp("2026-10-27 00:00:00")].tail(140)
    has_break, events = _native_classic_shape_events(broken.reset_index(drop=True), "2h")
    assert has_break is True and len(events) == 1
    ev = events[0]
    assert (ev["pattern"], ev["direction"], ev["break_direction"], ev["side"],
            ev["lifecycle"]) == ("WEDGE_FALLING", "LONG", "UP", "upper", "FRESH_BREAK")
    assert ev["bars_since_break"] == 0
    assert ev["owned_pattern"]["pid"] == ev["pattern_id"]


def test_exact_ada_native_geometry_matches_locked_golden_output():
    """Lock the real ADA watch/break geometry, not merely descriptive metadata."""
    from analysis.pattern_engine import _native_classic_shape_events
    from analysis.techclassic import techclassic_prebreak

    frame = _ada_2h_fixture()
    watch = frame[frame["timestamp"] <= pd.Timestamp("2026-10-26 20:00:00")].tail(140)
    pre = techclassic_prebreak(
        watch, "2h", "ADAUSDT", live_price=float(watch["close"].iloc[-1]))[0]
    broken = frame[frame["timestamp"] <= pd.Timestamp("2026-10-27 00:00:00")].tail(140)
    _, events = _native_classic_shape_events(broken.reset_index(drop=True), "2h")
    event = events[0]

    def _point(point):
        return {
            "ts": str(point.get("ts") or point.get("timestamp") or ""),
            "price": round(float(point.get("price") or 0.0), 12),
        }

    def _pattern(owner):
        pattern = owner.get("owned_pattern") or {}
        return {
            "type": str(pattern.get("type") or ""),
            "pid": str(pattern.get("pid") or pattern.get("pattern_id") or ""),
            "lines": [
                {
                    "side": str(line.get("side") or ""),
                    "points": [_point(point) for point in (line.get("points") or [])],
                }
                for line in (pattern.get("lines") or [])
            ],
        }

    golden = {
        "watch": {
            "pattern": pre.get("pattern"), "direction": pre.get("direction"),
            "break_direction": pre.get("break_direction"), "state": pre.get("state"),
            "pattern_id": pre.get("pattern_id"), "owned_pattern": _pattern(pre),
        },
        "break": {
            "pattern": event.get("pattern"), "direction": event.get("direction"),
            "break_direction": event.get("break_direction"), "side": event.get("side"),
            "lifecycle": event.get("lifecycle"),
            "bars_since_break": event.get("bars_since_break"),
            "pattern_id": event.get("pattern_id"), "owned_pattern": _pattern(event),
        },
    }
    blob = json.dumps(
        golden, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    assert hashlib.sha256(blob).hexdigest() == _ADA_NATIVE_GOLDEN_SHA256
    assert all(
        len(line["points"]) >= 2
        for phase in golden.values()
        for line in phase["owned_pattern"]["lines"]
    )


def test_exact_ada_t608483_cross_timeframe_short_is_terminal():
    """T608483 traded a 1D lower break as SHORT while showing a 2H wedge UP."""
    from analysis.techclassic import tc_apply_terminal_geometry_veto

    md = {
        "strategy_variant": "VIVA_TLBREAK", "tc_owned": True,
        "technoclassic": {"kind": "break", "pattern": "TRENDLINE",
                           "pattern_tf": "1d", "side": "lower"},
        "break_direction": "DOWN", "trade_direction": "SHORT",
        "pattern_type": "WEDGE_FALLING",
        "pattern_law_all": [{"type": "WEDGE_FALLING", "tf": "2h",
                             "break_direction": "UP", "break_side": "UPPER"}],
        "last_reject_code": "BREAK_SIDE_MISMATCH",
        "tohom_last_reject": "TOHOM_DIR",
        "technical_confirmation_complete": True,
    }
    c = _candidate(signal_id="viva-ADA-SW-TECHCLAS-10262055-ACBC",
                   direction="SHORT", trigger_tf="2h", metadata=md)
    ok, code, _reason = tc_apply_terminal_geometry_veto(c)
    assert ok is False and code == "TC_GEOMETRY_TF_MISMATCH"
    assert c.status == "INVALIDATED"
    assert c.metadata["geometry_terminal_veto"] is True
    assert c.metadata["technical_confirmation_complete"] is False


def test_exact_shib_t632278_opposite_native_break_is_terminal():
    """T632278 was SHORT although its native symmetric triangle broke UP."""
    from analysis.techclassic import tc_apply_terminal_geometry_veto

    md = _coherent_metadata()
    md.update({"pattern_origin_tf": "1h", "break_direction": "DOWN"})
    md["technoclassic"] = {"kind": "break", "pattern": "TRIANGLE_SYMMETRICAL",
                            "pattern_tf": "1h", "side": "lower"}
    md["render_patterns_trade"] = [
        _owned(tf="1h", break_direction="UP", pattern="TRIANGLE_SYMMETRICAL")]
    c = _candidate(signal_id="viva-SHIB-SW-TECHCLAS-10270038-2B8A",
                   direction="SHORT", trigger_tf="1h", metadata=md)
    ok, code, _reason = tc_apply_terminal_geometry_veto(c)
    assert ok is False and code == "TC_RENDER_BREAK_MISMATCH"
    assert c.status == "INVALIDATED"


@pytest.mark.parametrize(("signal_id", "symbol", "trigger_tf", "native_pattern", "native_state"), [
    ("viva-ASTER-SC-TECHCLAS-10270103-2FF8", "ASTERUSDT", "15m", "WEDGE_RISING", "INSIDE"),
    ("viva-WLFI-SW-TECHCLAS-10270041-CAC0", "WLFIUSDT", "1h", "TRIANGLE", "AT_EDGE"),
])
def test_exact_aster_and_wlfi_without_completed_native_break_cannot_confirm(
        signal_id, symbol, trigger_tf, native_pattern, native_state):
    """INSIDE/AT_EDGE is analysis evidence, never a completed TC breakout."""
    from analysis.techclassic import tc_apply_terminal_geometry_veto

    md = {
        "tc_owned": True, "strategy_variant": "VIVA_TLBREAK",
        "pattern_origin_tf": trigger_tf,
        "technoclassic": {"kind": "break", "pattern": native_pattern,
                           "pattern_tf": trigger_tf},
        "break_direction": None,
        "pattern_law_all": [{"type": native_pattern, "select_state": native_state,
                             "break_direction": None}],
        "technical_confirmation_complete": True,
    }
    c = _candidate(signal_id=signal_id, direction="LONG" if "ASTER" in signal_id else "SHORT",
                   trigger_tf=trigger_tf, metadata=md)
    c.symbol = symbol
    ok, code, _reason = tc_apply_terminal_geometry_veto(c)
    assert ok is False and code == "TC_NATIVE_BREAK_MISSING"
    assert c.status == "INVALIDATED"


def test_one_coherent_native_event_is_accepted():
    from analysis.techclassic import tc_geometry_contract

    c = _candidate(metadata=_coherent_metadata())
    assert tc_geometry_contract(c) == (True, "", "")


def test_tc_refiner_keeps_detector_geometry_and_discards_renderer_substitute(monkeypatch):
    """tc_refine_geometry may validate/label, but cannot refit or replace."""
    from analysis.techclassic import tc_refine_geometry
    import analysis.pattern_law as pattern_law

    # A detector-owned object must not consult the later-tape recertifier at all.
    monkeypatch.setattr(pattern_law, "engine_stamp",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("detector geometry was recertified")))
    md = _coherent_metadata()
    foreign = _owned(tf="2h", break_direction="DOWN", pattern="TRIANGLE_RISING")
    foreign["trade_geometry"] = False
    foreign["geometry_owner"] = "RENDER_CLASSIFIER"
    md["render_patterns"] = [foreign]
    before = repr(md["render_patterns_trade"][0])
    c = _candidate(metadata=md)
    out = tc_refine_geometry(c, bundle=None)
    assert out is c
    assert repr(c.metadata["render_patterns_trade"][0]) == before
    assert c.metadata["render_patterns"][0]["geometry_owner"] == "TECHCLASSIC_DETECTOR"
    assert c.metadata["render_patterns"][0]["break_direction"] == "UP"
    assert c.metadata["render_htf_pattern"] is None
    assert c.metadata["pattern_origin_tf"] == "2h"


def _closed_frame(n=30, freq="30min"):
    t0 = datetime(2026, 10, 27, tzinfo=timezone.utc)
    close = np.linspace(0.204, 0.208, n)
    return pd.DataFrame({
        "timestamp": pd.date_range(t0, periods=n, freq=freq),
        "open": close - 0.0002, "high": close + 0.0005,
        "low": close - 0.0005, "close": close,
        "volume": np.full(n, 1000.0),
    })


def test_quality_and_tohom_paths_cannot_bypass_terminal_identity():
    from analysis.quality_engine import evaluate_confirmation
    from analysis.tohom import evaluate_tohom_confirmation

    bad = _coherent_metadata()
    bad["pattern_origin_tf"] = "1d"
    bad["technoclassic"]["pattern_tf"] = "1d"
    bad["technical_confirmation_complete"] = True
    c = _candidate(direction="LONG", trigger_tf="2h", metadata=bad)
    ok, c, _ = evaluate_confirmation(c, _closed_frame())
    assert ok is False
    assert c.status == "INVALIDATED"
    assert c.metadata["last_reject_code"] == "TC_GEOMETRY_TF_MISMATCH"

    c2 = _candidate(direction="LONG", trigger_tf="2h", metadata=bad.copy())
    ok2, c2, _ = evaluate_tohom_confirmation(c2, _closed_frame(freq="5min"), sub_tf="5m")
    assert ok2 is False
    assert c2.status == "INVALIDATED"
    assert c2.metadata["tohom_last_reject"] == "TC_GEOMETRY_TF_MISMATCH"


def test_detector_analyzes_trigger_native_tape_and_keeps_htf_text_only(monkeypatch):
    """The detector must pass the 15m tape and 15m label to scan/build even
    when the profile's context timeframe is 4h."""
    import analysis.pattern_engine as pe
    import analysis.setups_v7 as sv
    import database.bot_kv as kv

    context = _closed_frame(90, "4h")
    context["close"] = 400.0
    trigger = _closed_frame(100, "15min")
    trigger["close"] = np.linspace(100.0, 101.0, len(trigger))

    class Bundle:
        symbol = "NATIVEUSDT"
        ticker = {"last_price": 101.0, "turnover24h": 1e8, "spread_pct": 0.02}
        def get(self, tf):
            return {"4h": context, "15m": trigger}.get(tf)

    settings = SimpleNamespace(technoclassic_enabled=True,
                               technoclassic_pivot_patterns_enabled=False)
    captured = {}

    def fake_native(pat, tf):
        captured["native_tf"] = tf
        captured["native_close"] = float(pat["close"].iloc[-1])
        captured["same_trigger_tail"] = list(pat["timestamp"]) == list(
            trigger.tail(len(pat))["timestamp"])
        return False, []  # exercise the standalone-edge fallback below

    def fake_scan(pat, trig, tf, live_price=None):
        captured["scan_tf"] = tf
        captured["scan_close"] = float(pat["close"].iloc[-1])
        return [{"state": pe.STATE_BREAK, "structure_score": 9,
                 "direction": "LONG", "side": "upper", "pattern": "WEDGE_FALLING",
                 "pattern_tf": tf, "line_price": 100.5, "distance_atr": 0.1,
                 "upper_points": _points(), "lower_points": _points(),
                 "break_direction": "UP"}]

    def fake_build(bundle, style, ev, pat, trig, structure_tf, trigger_tf, cfg,
                   setup_code="TECHCLASSIC"):
        captured["build_structure_tf"] = structure_tf
        captured["build_trigger_tf"] = trigger_tf
        return SimpleNamespace(metadata={}, signal_id="native-1")

    monkeypatch.setattr(pe, "_s", lambda: settings)
    monkeypatch.setattr(pe, "_fit_cfg", lambda: SimpleNamespace(
        extension_cap_atr_swing=1.5, extension_cap_atr_daytrade=1.5))
    monkeypatch.setattr(sv, "timeframe_profile", lambda style: ("4h", "1h", "15m"))
    monkeypatch.setattr(sv, "_ensure_frames", lambda bundle, required: True)
    monkeypatch.setattr(pe, "_native_classic_shape_events", fake_native)
    monkeypatch.setattr(pe, "scan_edges", fake_scan)
    monkeypatch.setattr(pe, "_brooks_edge_ok", lambda trig, ev: True)
    monkeypatch.setattr(pe, "_mint_guard_key", lambda bundle, ev: "native-test-guard")
    monkeypatch.setattr(pe, "_build_candidate", fake_build)
    monkeypatch.setattr(kv, "get_json", lambda *a, **k: {})
    monkeypatch.setattr(kv, "set_json", lambda *a, **k: None)

    out = pe.detect_technoclassic(Bundle(), "DAYTRADE")
    assert out is not None
    assert captured["native_tf"] == "15m"
    assert captured["scan_tf"] == "15m"
    assert captured["same_trigger_tail"] is True
    assert captured["native_close"] == pytest.approx(101.0)
    assert captured["scan_close"] == pytest.approx(101.0)
    assert captured["build_structure_tf"] == "15m"
    assert captured["build_trigger_tf"] == "15m"
    assert out.metadata["pattern_origin_tf"] == "15m"
    assert out.metadata["mtf_context_tf"] == "4h"
    assert out.metadata["geometry_timeframe_contract"] == "TRIGGER_NATIVE_V1"
    assert out.metadata["render_htf_pattern"] is None


def test_detection_boundary_blocks_tf_mismatch_before_first_public_chart():
    from analysis.pattern_engine import _finalize_technoclassic_detection

    md = _coherent_metadata()
    md["technoclassic"] = dict(md["technoclassic"], pattern_tf="1d")
    md.pop("pattern_origin_tf", None)
    md["render_patterns_trade"] = [dict(_owned(), tf="1d")]
    candidate = _candidate(trigger_tf="2h", metadata=md)

    out = _finalize_technoclassic_detection(
        candidate, None, "TECHCLASSIC", "2h", "1d")

    assert out is None
    assert candidate.status == "INVALIDATED"
    assert candidate.metadata["geometry_terminal_veto"] is True
    assert candidate.metadata["geometry_terminal_veto_code"] \
        == "TC_GEOMETRY_TF_MISMATCH"
    # The boundary must retain the detector's real origin, never launder it by
    # overwriting the field with the requested chart timeframe.
    assert candidate.metadata["pattern_origin_tf"] == "1d"


def test_detection_boundary_accepts_one_coherent_owned_native_object():
    from analysis.pattern_engine import _finalize_technoclassic_detection

    candidate = _candidate(trigger_tf="2h", metadata=_coherent_metadata())
    out = _finalize_technoclassic_detection(
        candidate, None, "TECHCLASSIC", "2h", "1d")

    assert out is candidate
    assert candidate.status != "INVALIDATED"
    assert candidate.metadata["pattern_origin_tf"] == "2h"
    assert candidate.metadata["geometry_timeframe_contract"] \
        == "TRIGGER_NATIVE_V1"
    assert candidate.metadata["render_patterns"][0]["geometry_owner"] \
        == "TECHCLASSIC_DETECTOR"
