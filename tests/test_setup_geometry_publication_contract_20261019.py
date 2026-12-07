"""Setup-owned geometry publication regressions (2026-10-19).

No renderer fallback is permitted: a chart-bearing publication either carries
its detector-owned command or is suppressed before any public side effect.
"""
from __future__ import annotations

from types import SimpleNamespace

import pandas as pd


def _line(side="HIGH", price=110.0, touches=4):
    evidence = [
        {"index": index, "ts": f"2026-10-18 {index:02d}:00:00", "price": price}
        for index in (5, 11, 18, 25)[:touches]
    ]
    return {
        "side": side,
        "points": [evidence[0], evidence[-1]],
        "touch_count": len(evidence),
        "touch_evidence": evidence,
    }


def _candidate(setup, metadata, score=9):
    metadata = dict(metadata)
    metadata.setdefault("geometry_publication_required", True)
    return SimpleNamespace(
        signal_id=f"GEOMETRY-{setup}", symbol="BTCUSDT", setup_code=setup,
        score=score,
        market={"asset_class": "CRYPTO", "universe_role": "CRYPTO",
                "native_crypto": True},
        metadata=metadata,
    )


def test_chart_publication_requires_setup_owned_geometry_but_results_can_close():
    from analysis.publication_policy import geometry_publication_decision

    zone_only = _candidate("PINVAL", {
        "pinval_render_contract": "SETUP_OWNED_NATIVE_V2",
        "pin_authorizing_zone": {"bottom": 99.0, "top": 100.0},
        "render_patterns": [],
    })
    blocked = geometry_publication_decision(zone_only, stage="alert")
    assert blocked.allowed is False
    assert blocked.reason == "PINVAL_DETECTOR_GEOMETRY_MISSING"

    # Even an exact detector-authorising zone is context only. PINWALL quality
    # rides under PINVAL, so zone-only may never cross a public boundary.
    owned_zone = {
        "kind": "FVG", "bottom": 99.0, "top": 100.0,
        "bias": "DEMAND", "source": "POLARITY_FVG",
        "x0": 12, "ts0": "2026-10-19 01:00:00", "tf": "1h",
    }
    zone_native = _candidate("PINVAL", {
        "pinval_render_contract": "SETUP_OWNED_NATIVE_V2",
        "pin_authorizing_zone": owned_zone,
        "pin_setup_owned_zones": True,
        "pin_zone_locked": True,
        "pin_zone_bias": "DEMAND",
        "pin_zone_source": "POLARITY_FVG",
        "render_zones": [{**owned_zone, "setup_owned": True,
                           "pin_authorizing": True}],
    })
    assert geometry_publication_decision(zone_native, stage="alert").allowed is False
    # A pre-existing chain must still be able to publish its terminal receipt.
    assert geometry_publication_decision(zone_only, stage="verdict").allowed is True
    assert geometry_publication_decision(zone_only, stage="final").allowed is True

    weak_pin_pattern = {
        "type": "TRENDLINE", "law_slug": "TRENDLINE",
        "geometry_owner": "PINVAL_DETECTOR", "pinval_owned": True,
        "lines": [_line("LOW", 100.0, touches=3)],
    }
    assert geometry_publication_decision(
        _candidate("PINVAL", {"owned_pattern": weak_pin_pattern}),
        stage="confirmation",
    ).allowed is False
    pin_pattern = {
        "type": "TRENDLINE", "law_slug": "TRENDLINE",
        "geometry_owner": "PINVAL_DETECTOR", "pinval_owned": True,
        "lines": [_line("LOW", 100.0, touches=4)],
    }
    assert geometry_publication_decision(
        _candidate("PINVAL", {"owned_pattern": pin_pattern,
                               "geometry_owner": "PINVAL_DETECTOR"}),
        stage="confirmation",
    ).allowed is True

    # Legacy PINBAR commands are scalar candle levels, not structural geometry.
    scalar_pin = dict(pin_pattern, type="PINBAR", law_slug="PINBAR")
    assert geometry_publication_decision(
        _candidate("PINWALLQ", {"owned_pattern": scalar_pin}),
        stage="alert",
    ).allowed is False

    # Historical contaminated rows predate geometry_publication_required.  A
    # foreign owned payload must activate the audit by itself, never bypass it.
    contaminated = SimpleNamespace(
        signal_id="VIVA-PINWALL-LEGACY-CONTAMINATED",
        setup_code="PINWALL", score=9,
        metadata={"owned_pattern": {
            "type": "TRENDLINE", "law_slug": "TRENDLINE",
            "geometry_owner": "ALBROX_DETECTOR",
            "pin_association": True, "pinval_owned": True,
            "lines": [_line("HIGH", 110.0)],
        }},
    )
    legacy_block = geometry_publication_decision(contaminated, stage="update")
    assert legacy_block.allowed is False
    assert legacy_block.reason == "PINWALL_DETECTOR_GEOMETRY_MISSING"


def test_message_boundary_combines_score_and_geometry_fail_closed(monkeypatch):
    monkeypatch.setenv("VIVA_SCORE10_WINDOW_ENABLED", "0")
    import bot.messages_v7 as messages

    zone_only = _candidate("PINVAL", {
        "pinval_render_contract": "SETUP_OWNED_NATIVE_V2",
        "render_patterns": [],
    }, score=9)
    assert messages._publication_score_gate(zone_only, "alert") is False

    owned = {
        "type": "TRENDLINE", "law_slug": "TRENDLINE",
        "geometry_owner": "PINVAL_DETECTOR", "pinval_owned": True,
        "lines": [_line("LOW", 100.0)],
    }
    healthy = _candidate("PINVAL", {
        "owned_pattern": owned, "geometry_owner": "PINVAL_DETECTOR",
    }, score=8)
    assert messages._publication_score_gate(healthy, "alert") is True
    healthy.score = 7
    assert messages._publication_score_gate(healthy, "alert") is False


def test_tlbreak_and_albrox_cannot_substitute_generic_render_patterns():
    from analysis.publication_policy import geometry_publication_decision

    generic = {"type": "TRENDLINE", "lines": [_line()]}
    tl_generic = _candidate("TLBREAK", {"render_patterns": [generic]})
    assert geometry_publication_decision(tl_generic, stage="alert").allowed is False

    tl_owned = dict(generic, geometry_owner="TLBREAK_DETECTOR")
    assert geometry_publication_decision(
        _candidate("TLBREAK", {
            "tlbreak_display_pattern": tl_owned,
            "tlbreak_display_owner": "TLBREAK_DETECTOR",
        }), stage="ready",
    ).allowed is True

    assert geometry_publication_decision(
        _candidate("ALBROX", {"render_patterns": [generic]}),
        stage="alert",
    ).allowed is False
    albrox_owned = dict(generic, geometry_owner="ALBROX_DETECTOR")
    assert geometry_publication_decision(
        _candidate("ALBROX", {
            "owned_pattern": albrox_owned,
            "geometry_owner": "ALBROX_DETECTOR",
        }), stage="confirmation",
    ).allowed is True

    # TECHCLASSIC is deliberately outside this new adapter/policy change.
    assert geometry_publication_decision(
        _candidate("TECHCLASSIC", {}), stage="alert").allowed is True


def _refine_frame():
    n = 30
    frame = pd.DataFrame({
        "timestamp": pd.date_range("2026-10-18", periods=n, freq="1h"),
        "open": [108.0] * n,
        "high": [109.0] * n,
        "low": [107.0] * n,
        "close": [108.0] * n,
        "volume": [1000.0] * n,
    })
    for idx in (5, 11, 18, 25):
        frame.loc[idx, "high"] = 110.0
    return frame


def _validated_upper_line():
    from analysis.viva_tlbreak import ValidatedLine

    return ValidatedLine(
        side="HIGH", slope=0.0, intercept=110.0,
        touch_count=4, fit_residual_atr=0.0,
        first_index=5, last_index=25,
        points=tuple({"index": idx, "price": 110.0}
                     for idx in (5, 11, 18, 25)),
        log_fit=False,
    )


def test_countertrend_tlbreak_route_freezes_same_line_in_pinval_contract(monkeypatch):
    import analysis.setups_experimental as setups

    refine = _refine_frame()
    trigger = pd.DataFrame({
        "timestamp": pd.date_range("2026-10-19", periods=8, freq="15min"),
        "open": [108.8] * 8,
        "high": [109.3] * 8,
        "low": [108.0] * 8,
        "close": [108.8] * 8,
        "volume": [1000.0] * 8,
    })
    trigger.loc[7, ["open", "high", "low", "close"]] = [109.5, 110.0, 108.2, 108.4]
    monkeypatch.setattr(
        setups, "get_settings",
        lambda: SimpleNamespace(viva_tlbreak_enabled=True),
    )
    monkeypatch.setattr(setups, "_parent_countertrend_1009",
                        lambda *_a, **_k: True)

    candidate = setups._tlbreak_rejection_scalp(
        SimpleNamespace(symbol="TESTUSDT"), "DAYTRADE",
        refine, "1h", _validated_upper_line(), None,
        trigger, "15m",
    )
    assert candidate is not None
    assert candidate.setup_code == "PINVAL"
    md = candidate.metadata
    assert md["pin_routed_from"] == "TLBREAK_REJECTION"
    assert md["pinval_render_contract"] == "SETUP_OWNED_NATIVE_V2"
    assert md["pin_render_contract_locked"] is True
    assert md["principal_geometry_locked"] is True
    assert md["geometry_owner"] == "PINVAL_DETECTOR"
    assert "tlbreak_display_pattern" not in md
    assert len(md["render_patterns"]) == 1
    assert md["owned_pattern"]["geometry_owner"] == "PINVAL_DETECTOR"
    assert md["owned_pattern"]["routed_from"] == "TLBREAK_REJECTION"
    assert [p["index"] for p in md["owned_pattern"]["lines"][0]["points"]] == [5, 25]
    assert len(md["render_zones"]) == 1
    assert md["render_zones"][0]["source"] == "TLBREAK_REJECTION_VALIDATED_LINE"


def test_albrox_countertrend_route_strips_unrelated_albrox_geometry(monkeypatch):
    import analysis.setups_experimental as setups

    class Bundle:
        symbol = "TESTUSDT"
        ticker = {}

        def __init__(self, frames):
            self.frames = frames

        def get(self, tf):
            return self.frames.get(tf)

    zone = {"kind": "OB_SUPPLY", "bottom": 101.0, "top": 102.0,
            "ts": "2026-10-18 00:00:00", "score": 1}
    ts = pd.date_range("2026-10-18", periods=70, freq="15min")
    rows = [{"timestamp": stamp, "open": 100.6, "high": 100.8,
             "low": 100.4, "close": 100.6, "volume": 100.0}
            for stamp in ts]
    rows[-1].update({"open": 100.55, "high": 101.2,
                     "low": 100.3, "close": 100.5})
    frame = pd.DataFrame(rows)
    monkeypatch.setattr(setups, "_albrox_zones", lambda *_a, **_k: [zone])
    monkeypatch.setattr(setups, "_ensure_frames", lambda *_a, **_k: True)
    monkeypatch.setattr(setups, "_parent_countertrend_1009",
                        lambda *_a, **_k: True)

    candidate = setups._albrox_zone_lane(
        Bundle({"4h": frame, "15m": frame}), "DAYTRADE")
    assert candidate is not None
    assert candidate.setup_code == "PINVAL"
    md = candidate.metadata
    assert md["pin_routed_from"] == "ALBROX_LANEC"
    assert md["pinval_render_contract"] == "SETUP_OWNED_NATIVE_V2"
    assert len(md["render_zones"]) == 1
    assert md["render_zones"][0]["source"] == "ALBROX_ZONE_REJECTION"
    assert md.get("geometry_owner") != "ALBROX_DETECTOR"
    if isinstance(md.get("owned_pattern"), dict):
        assert md["owned_pattern"]["geometry_owner"] == "PINVAL_DETECTOR"


def test_albrox_missing_geometry_preserves_detection_and_blocks_publication(monkeypatch):
    import analysis.principal_geometry as principal
    import analysis.setups_experimental as setups
    from analysis.publication_policy import geometry_publication_decision

    class Bundle:
        symbol = "TESTUSDT"
        ticker = {}

        def __init__(self, frames):
            self.frames = frames

        def get(self, tf):
            return self.frames.get(tf)

    zone = {"kind": "OB_DEMAND", "bottom": 99.0, "top": 100.0,
            "ts": "2026-10-18 00:00:00", "score": 1}
    ts = pd.date_range("2026-10-18", periods=70, freq="15min")
    rows = [{"timestamp": stamp, "open": 100.4, "high": 100.6,
             "low": 100.2, "close": 100.4, "volume": 100.0}
            for stamp in ts]
    rows[-2].update({"open": 99.9, "high": 100.0,
                     "low": 99.6, "close": 99.8})
    rows[-1].update({"open": 100.4, "high": 100.9,
                     "low": 99.5, "close": 100.8})
    frame = pd.DataFrame(rows)
    monkeypatch.setattr(setups, "_albrox_zones", lambda *_a, **_k: [zone])
    monkeypatch.setattr(setups, "_ensure_frames", lambda *_a, **_k: True)
    monkeypatch.setattr(setups, "_albrox_owned_watch_pattern",
                        lambda *_a, **_k: None)
    monkeypatch.setattr(principal, "lock_principal_geometry",
                        lambda *_a, **_k: None)

    candidate = setups._albrox_zone_lane(
        Bundle({"4h": frame, "15m": frame}), "DAYTRADE")
    assert candidate is not None
    assert candidate.setup_code == "ALBROX"
    assert candidate.metadata["albrox_actionable_geometry"] is False
    assert candidate.metadata["geometry_publication_blocked"] == \
        "ALBROX_OWNED_GEOMETRY_NOT_PAINTABLE"
    decision = geometry_publication_decision(candidate, stage="alert")
    assert decision.allowed is False
    assert decision.reason == "ALBROX_DETECTOR_GEOMETRY_MISSING"


def test_tlbreak_home_does_not_relock_a_routed_pin(monkeypatch):
    import analysis.tlbreak as tlhome
    import analysis.setups_experimental as setups

    routed = SimpleNamespace(
        setup_code="PINVAL",
        metadata={"pinval_render_contract": "SETUP_OWNED_NATIVE_V2",
                  "render_zones": [{"source": "TLBREAK_REJECTION_VALIDATED_LINE"}]},
    )
    monkeypatch.setattr(setups, "detect_viva_tlbreak", lambda *_a, **_k: routed)
    touched = []
    monkeypatch.setattr(tlhome, "calibrate_tlbreak_render_geometry",
                        lambda *_a, **_k: touched.append(True))

    result = tlhome.tlbreak_detect(object(), "DAYTRADE")
    assert result is routed
    assert touched == []
    assert result.metadata["pinval_owned"] is True
    assert result.metadata["render_zones"] == [
        {"source": "TLBREAK_REJECTION_VALIDATED_LINE"}
    ]
