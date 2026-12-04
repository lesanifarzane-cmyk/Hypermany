"""Exact production regressions reported on 2026-10-29."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest


_FIXTURES = Path(__file__).parent / "fixtures" / "regression_20261029"


def _load(name: str) -> pd.DataFrame:
    frame = pd.read_csv(_FIXTURES / name, parse_dates=["timestamp"])
    for col in ("open", "high", "low", "close", "volume"):
        frame[col] = pd.to_numeric(frame[col])
    return frame


def test_hbar_k264182_crossing_wedge_is_rejected_not_relabelled_fresh():
    """Exact replay: the visible wedge cut standard pivots on both sides."""
    from analysis.pattern_engine import (_native_classic_shape_events,
                                         initial_break_is_timely, scan_edges)
    from analysis.render_kit import (detect_patterns, line_y,
                                     strict_standard_pivot_envelope_ok)

    frame = _load("hbar_K264182_4h_ourbit_to_20261029T0000.csv")
    frame.attrs["tf"] = "4h"
    patterns = detect_patterns(frame, "SHORT", log_axis=True)
    assert not any(p.get("type") == "WEDGE_FALLING" for p in patterns)
    # Any surviving validated edge has only its defining pair on the chart and
    # passes the strict standard-pivot envelope.
    for pattern in patterns:
        for line in pattern.get("lines") or []:
            assert line["exact_anchor_pair"] is True
            assert len(line["points"]) == 2
            for point in line["points"]:
                assert abs(float(point["price"]) - float(line_y(line, point["index"]))) \
                    <= max(1e-12, abs(float(point["price"])) * 1e-8)
            assert strict_standard_pivot_envelope_ok(line, frame) is True

    has_shape, events = _native_classic_shape_events(frame, "4h")
    assert has_shape is False and events == []
    # Once the invalid wedge is gone, the only fallback break is archival
    # (27 bars old), so it may not mint a new TECHCLASSIC/ALBROX alert.
    fallback = scan_edges(frame, frame, "4h")
    assert fallback and fallback[0]["bars_since_break"] == 27
    assert initial_break_is_timely(fallback[0]) is False


def test_initial_break_window_blocks_second_and_later_post_break_bars():
    from analysis.pattern_engine import (STATE_BREAK, STATE_NEAR,
                                         initial_break_is_timely)

    assert initial_break_is_timely({"state": STATE_BREAK, "bars_since_break": 0})
    assert initial_break_is_timely({"state": STATE_BREAK, "bars_since_break": 1})
    assert not initial_break_is_timely({"state": STATE_BREAK, "bars_since_break": 2})
    assert initial_break_is_timely({"state": STATE_NEAR, "bars_since_break": 20})


def test_publication_revalidates_immutable_frame_and_never_moves_its_clock():
    from types import SimpleNamespace
    from analysis.publication_freshness import initial_publication_freshness

    close = pd.Timestamp("2026-10-29 08:00:00", tz="UTC")
    candidate = SimpleNamespace(
        trigger_timeframe="15m", created_at=close.isoformat(),
        metadata={"initial_freshness_tf": "15m",
                  "source_candle_close_utc": close.isoformat(),
                  "initial_break_age_bars": 0,
                  "initial_timing_state": "BREAK_CLOSED"})
    ok0, ev0 = initial_publication_freshness(
        candidate, now=close + pd.Timedelta(minutes=14, seconds=59))
    ok1, ev1 = initial_publication_freshness(
        candidate, now=close + pd.Timedelta(minutes=15))
    old, ev2 = initial_publication_freshness(
        candidate, now=close + pd.Timedelta(minutes=30))
    assert ok0 and ev0["total_break_age_bars"] == 0
    assert ok1 and ev1["total_break_age_bars"] == 1
    assert not old and ev2["reason"] == "IMMUTABLE_FRAME_TOO_OLD"
    assert candidate.metadata["source_candle_close_utc"] == close.isoformat()


def test_age_one_break_expires_as_soon_as_one_more_bar_closes():
    from types import SimpleNamespace
    from analysis.publication_freshness import initial_publication_freshness

    close = pd.Timestamp("2026-10-29 08:00:00", tz="UTC")
    candidate = SimpleNamespace(
        trigger_timeframe="15m", created_at=close.isoformat(),
        metadata={"initial_freshness_tf": "15m",
                  "source_candle_close_utc": close.isoformat(),
                  "initial_break_age_bars": 1,
                  "initial_timing_state": "BREAK_CLOSED"})
    assert initial_publication_freshness(candidate, now=close)[0] is True
    allowed, evidence = initial_publication_freshness(
        candidate, now=close + pd.Timedelta(minutes=15))
    assert allowed is False
    assert evidence["reason"] == "BREAK_WINDOW_EXPIRED"


def test_sui_k131379_locked_albrox_flag_is_not_suppressed_as_generic_mini():
    from analysis.patterns16 import detect_flag_pennant
    from bot.messages_v7 import _suppress_mini_pattern_rails

    frame = _load("sui_K131379_15m_ourbit_to_20261029T0730.csv")
    atr = float((frame["high"] - frame["low"]).tail(14).mean())
    native = detect_flag_pennant(frame, atr)
    assert len(native) == 1 and native[0]["type"] == "FLAG_BEAR"
    assert all(len(line.get("points") or []) == 2
               for line in native[0]["lines"])

    locked = {**native[0], "principal_geometry": True,
              "geometry_owner": "ALBROX_DETECTOR"}
    child = {"type": "FLAG_BEAR", "child": True}
    assert _suppress_mini_pattern_rails(locked, principal_only=True) is False
    assert _suppress_mini_pattern_rails(child, principal_only=False) is True


def test_legacy_spot_production_frames_obey_four_tf_and_fail_closed(monkeypatch):
    from analysis import spot_adapter
    from analysis.engine_spot import analyze as analyze_spot
    from analysis.render_kit import line_y

    # The historical fixtures remain frozen, but their synthetic trigger views
    # are retired: no detector, adapter, alert, ID, or chart can revive 8h/12h.
    retired = {
        "spot_TRXUSDT_12h_production_frame.csv": "12h",
        "spot_ETHUSDT_8h_production_frame.csv": "8h",
        "spot_HYPEUSDT_8h_production_frame.csv": "8h",
        "spot_SHIBUSDT_8h_production_frame.csv": "8h",
        "spot_SHIBUSDT_12h_production_frame.csv": "12h",
    }
    for name, tf in retired.items():
        frame = pd.read_csv(_FIXTURES / "spot" / name,
                            parse_dates=["timestamp"])
        assert spot_adapter.detect_spot_patterns(frame, tf) == []
        with pytest.raises(ValueError, match="TF اسپات نامعتبر"):
            analyze_spot(frame, tf)

    # The remaining legal 1d fixture reaches the canonical live-edge winner.
    # The publication gate must independently replay its declared adaptive
    # window and accept the same exact-wick envelope without trusting a stamp.
    frame = pd.read_csv(
        _FIXTURES / "spot" / "spot_SHIBUSDT_1d_production_frame.csv",
        parse_dates=["timestamp"])
    raw = analyze_spot(frame, "1d")
    assert raw is not None and raw["name_slug"] == "CHANNEL_DESCENDING"

    real_validate = spot_adapter.validate_spot_public_geometry
    captured = {}

    def capture(command, _frame):
        captured["command"] = command
        return spot_adapter.SpotGeometryVerdict(True, "OK", {})

    monkeypatch.setattr(spot_adapter, "validate_spot_public_geometry", capture)
    command = spot_adapter.analysis_to_render_pattern(raw, frame)
    monkeypatch.setattr(spot_adapter, "validate_spot_public_geometry", real_validate)
    # The 30 Nov adapter preserves the exact detector command.  Final viewport
    # composition is a renderer/publication gate: it suppresses an over-wide
    # pair without trimming it or converting it to a different single rail.
    assert captured["command"]["type"] == "CHANNEL_DESCENDING"
    assert command is not None
    assert len(command["lines"]) == 2
    # the envelope replay itself is unchanged and still exact
    assert max(int(line["touch_count"]) for line in captured["command"]["lines"]) >= 3
    assert min(int(line["touch_count"]) for line in captured["command"]["lines"]) >= 2
    for line in captured["command"]["lines"]:
        assert line["exact_anchor_pair"] is True
        assert len(line["points"]) == 2
        for point in line["points"]:
            assert float(point["price"]) == pytest.approx(
                line_y(line, int(point["index"])), rel=1e-9)
    verdict = real_validate(captured["command"], frame)
    assert verdict.allowed and verdict.reason == "OK"
    # Detection remains blob-exact to 30 Nov and therefore returns the pair;
    # publication then fails closed before allocating the final chart.
    published = spot_adapter.detect_spot_patterns(frame, "1d")
    assert len(published) == 1
    assert len(published[0]["lines"]) == 2
    from analysis.spot_pattern_engine import render_cryptocove_spot_chart
    candidate = SimpleNamespace(
        symbol="SHIBUSDT", trigger_timeframe="1d", status="INITIAL",
        direction="LONG", signal_id="SPOT-SHIB-COMPOSITION-REPLAY",
        metadata={
            "chart_view_tf": "1d", "exchange": "OURBIT",
            "render_patterns": [command], "pattern_type": command["type"],
            "spot_alert_stage": "INITIAL",
            "public_code": "SPOT-SHIB-COMPOSITION-REPLAY",
        },
    )
    assert render_cryptocove_spot_chart(frame, candidate) == b""


def test_exact_ena_tlbreak_trade_line_keeps_detector_authority_over_renderer_policy():
    import copy
    import json

    from analysis.models import SignalCandidate
    from analysis.publication_policy import geometry_publication_decision
    from analysis.render_kit import strict_standard_pivot_envelope_ok
    from analysis.tlbreak import (_render_line_from_points,
                                  attach_tlbreak_validated_line,
                                  fit_tlbreak_validated_line)

    root = _FIXTURES / "tlbreak"
    payload = json.loads((root / "tlbreak_ena_0230_payload.json").read_text())
    candidate = SignalCandidate.from_dict(payload)
    frame = pd.read_csv(root / "tlbreak_ENAUSDT_1h_to_0300.csv",
                        parse_dates=["timestamp"])
    frame = frame[frame["timestamp"] <= pd.Timestamp("2026-10-28 02:00")].reset_index(drop=True)
    line = fit_tlbreak_validated_line(frame, "HIGH")
    assert line is not None
    assert line.price_at(len(frame) - 1) == pytest.approx(
        payload["metadata"]["tl_rejection_line"], abs=1e-12,
    )
    exact = []
    for point in line.points:
        idx = int(point["index"])
        if abs(float(point["price"]) - float(line.price_at(idx))) \
                <= max(1e-12, abs(float(point["price"])) * 1e-8):
            exact.append({"index": idx, "price": float(point["price"]),
                          "ts": str(frame["timestamp"].iloc[idx])})
    assert len(exact) == 2
    command = _render_line_from_points([exact[0], exact[-1]], "HIGH", fitted=line)
    # This exact production edge exposes the policy mismatch: the TLBREAK
    # fitter used 5/5 outlier pivots, while the generic painter re-judges it
    # with independent 3/3 hybrid pivots.
    assert strict_standard_pivot_envelope_ok(command, frame) is False

    protected = copy.deepcopy(candidate.metadata)
    attach_tlbreak_validated_line(candidate, line, frame,
                                  side="HIGH", pattern_tf="1h")
    # Presentation serializes the detector-owned equation; it may not veto or
    # mutate the trade because another setup's pivot policy disagrees.
    for key, value in protected.items():
        assert candidate.metadata[key] == value
    rendered = candidate.metadata["tlbreak_display_pattern"]
    assert rendered["geometry_owner"] == "TLBREAK_DETECTOR"
    assert len(rendered["lines"]) == 1
    assert geometry_publication_decision(
        candidate, stage="confirmation").allowed is True


def test_exact_pin_production_frames_keep_zone_and_only_qualifying_native_line(monkeypatch):
    import dataclasses

    import analysis.setups_experimental as setups
    import analysis.setup_timeframes as setup_timeframes
    import analysis.setups_v7 as setups_v7
    import data.fetcher as fetcher
    from config import get_settings
    from data.fetcher import MarketBundle

    pin = _FIXTURES / "pin"
    cases = {
        "K119619": ("ETCUSDT", "15m", "DAYTRADE", "K119619_ETCUSDT_15m.csv",
                    "4h", "pin_ETCUSDT_4h_context_to_20261028_0400.csv",
                    "DEMAND", "DEMAND", None),
        "K130700": ("SOLUSDT", "30m", "SWING", "K130700_SOLUSDT_30m.csv",
                    "1d", "pin_SOLUSDT_1d_context_to_20261027_0000.csv",
                    "FVG", "DEMAND", None),
        "K240648": ("ENAUSDT", "2h", "SWING", "pin_ENAUSDT_2h_to_20261028_0800.csv",
                    "1d", "pin_ENAUSDT_1d_context_to_20261027_0000.csv",
                    "SUPPLY", "SUPPLY", None),
        "K648295": ("VVVUSDT", "30m", "SWING", "K648295_VVVUSDT_30m.csv",
                    "1d", "pin_VVVUSDT_1d_context_to_20261027_0000.csv",
                    "FVG", "DEMAND", None),
        "K719698": ("LINKUSDT", "4h", "SWING", "K719698_LINKUSDT_4h.csv",
                    "1d", "pin_LINKUSDT_1d_context_to_20261027_0000.csv",
                    "FLIP", "SUPPLY", None),
        # This frozen SHORT pin has a real native HIGH trendline: three
        # detector contacts and a 0.139877-ATR wick interaction. The old
        # two-edge-only association discarded it even though no second rail is
        # needed or allowed for a one-line trend.
        "K857666": ("ETCUSDT", "2h", "SWING", "pin_ETCUSDT_2h_to_20261028_1000.csv",
                    "1d", "pin_ETCUSDT_1d_context_to_20261027_0000.csv",
                    "FVG", "SUPPLY", "TRENDLINE"),
    }
    replay_settings = dataclasses.replace(get_settings(), full_scan_minutes=10**9)
    holder = {"frames": {}}

    def local_klines(_symbol, tf, *_args, **_kwargs):
        return holder["frames"].get(str(tf).lower(), holder["trigger"])

    monkeypatch.setattr(setups, "get_settings", lambda: replay_settings)
    monkeypatch.setattr(setups, "generate_viva_public_code",
                        lambda *_a, **_k: "VIVA-PINWALL-REPLAY")
    monkeypatch.setattr(fetcher, "get_klines", local_klines)
    # Geometry regression includes archived 30m/2h examples. The production
    # scanner retires those triggers, but the setup-owned detector must remain
    # replayable when an audit explicitly supplies that historical profile.
    monkeypatch.setattr(setup_timeframes, "setup_trigger_enabled",
                        lambda _setup, _tf: True)

    for code, (symbol, tf, style, trigger_name, context_tf, context_name,
               zone_kind, zone_bias, expected_pattern) in cases.items():
        trigger = pd.read_csv(pin / trigger_name, parse_dates=["timestamp"])
        context = pd.read_csv(pin / context_name, parse_dates=["timestamp"])
        holder["trigger"] = trigger
        holder["frames"] = {tf: trigger, context_tf: context}
        setups_v7.PROFILE_OVERRIDE[style] = (context_tf, context_tf, tf)
        try:
            candidate = setups.detect_pinbar_zone(
                MarketBundle(symbol, dict(holder["frames"]), {}), style,
            )
        finally:
            setups_v7.PROFILE_OVERRIDE.pop(style, None)
        assert candidate is not None, code
        md = candidate.metadata
        assert md["stop_owner"] == "PINVAL_DETECTOR", code
        assert md["stop_owner_policy"] == "PIN_EXTREME_SWING", code
        assert md["detector_stop"] == pytest.approx(candidate.sl), code
        assert md["stop_anchor_kind"] == "PIN_EXTREME_AND_LAST_SWING", code
        assert "stop_corridor" not in md, code
        if candidate.direction == "LONG":
            assert candidate.sl < md["stop_anchor"] < candidate.planned_entry, code
        else:
            assert candidate.sl > md["stop_anchor"] > candidate.planned_entry, code
        assert md["pinval_render_contract"] == "SETUP_OWNED_NATIVE_V2"
        assert md["pin_render_contract_locked"] is True
        assert md["pin_setup_owned_zones"] is True
        if expected_pattern is None:
            assert md["render_patterns"] == [], code
            assert md["render_line_watch"] == [], code
            assert md["pattern_type"] == "ZONE_REACTION", code
        else:
            assert len(md["render_patterns"]) == 1, code
            pattern = md["owned_pattern"]
            assert pattern["type"] == expected_pattern
            assert pattern["geometry_owner"] == "PINVAL_DETECTOR"
            assert pattern["pin_association_kind"] == "SINGLE_VALIDATED_TRENDLINE"
            assert pattern["pin_association_side"] == "HIGH"
            assert pattern["pin_association_touch_atr"] == pytest.approx(0.139877)
            assert len(pattern["lines"]) == 1  # never synthesize the opposite rail
            line = pattern["lines"][0]
            assert max(int(line.get("touch_count") or 0),
                       len(line.get("touch_evidence") or [])) >= 3
        assert md["render_htf_pattern"] is None
        assert len(md["render_zones"]) == 1
        assert md["render_zones"][0] == md["pin_authorizing_zone"] | {
            "setup_owned": True, "pin_authorizing": True,
        }
        assert md["render_zones"][0]["kind"] == zone_kind
        assert md["render_zones"][0]["bias"] == zone_bias


def test_exact_pin_frames_with_wrong_current_polarity_fail_closed(monkeypatch):
    import dataclasses

    import analysis.setups_experimental as setups
    import data.fetcher as fetcher
    from config import get_settings
    from data.fetcher import MarketBundle

    pin = _FIXTURES / "pin"
    rejected = {
        "K232518": ("ARBUSDT", "2h", "pin_ARBUSDT_2h_to_20261028_1000.csv",
                    "pin_ARBUSDT_1d_context_to_20261027_0000.csv"),
        "K799568": ("ENAUSDT", "30m", "K799568_ENAUSDT_30m.csv",
                    "pin_ENAUSDT_1d_context_to_20261027_0000.csv"),
        "K519497": ("ONDOUSDT", "2h", "pin_ONDOUSDT_2h_to_20261029_0400.csv",
                    "pin_ONDOUSDT_1d_context_to_20261028_0000.csv"),
    }
    replay_settings = dataclasses.replace(get_settings(), full_scan_minutes=10**9)
    holder = {}
    monkeypatch.setattr(setups, "get_settings", lambda: replay_settings)
    monkeypatch.setattr(setups, "generate_viva_public_code",
                        lambda *_a, **_k: "VIVA-PINWALL-REPLAY")
    monkeypatch.setattr(fetcher, "get_klines",
                        lambda *_a, **_k: holder["trigger"])
    for code, (symbol, tf, trigger_name, context_name) in rejected.items():
        trigger = pd.read_csv(pin / trigger_name, parse_dates=["timestamp"])
        context = pd.read_csv(pin / context_name, parse_dates=["timestamp"])
        holder["trigger"] = trigger
        candidate = setups.detect_pinbar_zone(
            MarketBundle(symbol, {tf: trigger, "1d": context}, {}), "SWING",
        )
        assert candidate is None, code


def test_spot_exact_pair_rejects_a_line_that_cuts_a_nearer_standard_pivot():
    """Candidate 10→50 may not cut the standard high at 30."""
    import math
    import numpy as np
    from analysis.viva_geometry import _side_lines

    n = 70
    close = np.full(n, math.log(80.0))
    high = np.full(n, math.log(81.0))
    low = np.full(n, math.log(79.0))
    # The 10→50 chord is 110→100 and sits at 105 on x=30; x=30 high=106
    # is a closer valid swing, so strict Spot semantics must reject that pair.
    pivots = [
        {"index": 10, "price": math.log(110.0), "kind": "H", "confirmed": True},
        {"index": 30, "price": math.log(106.0), "kind": "H", "confirmed": True},
        {"index": 50, "price": math.log(100.0), "kind": "H", "confirmed": True},
    ]
    for point in pivots:
        high[point["index"]] = point["price"]
    lines = _side_lines(
        {"open": close.copy(), "high": high, "low": low, "close": close},
        pivots, "upper", atr=math.log(1.02), n=n,
        exact_anchors=True, strict_envelope=True, max_cand=20,
    )
    assert lines
    assert all(tuple(i for i, _ in line.anchor_points) != (10, 50)
               for line in lines)
    for line in lines:
        assert len(line.anchor_points) == 2
        for idx, price in line.anchor_points:
            assert abs(line.price_at(idx) - price) <= price * 1e-10
