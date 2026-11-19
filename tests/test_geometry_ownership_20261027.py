"""Geometry ownership regressions for the INJ/Pinwall/Albrox repair."""
from __future__ import annotations

from types import SimpleNamespace

import pandas as pd


def _frame(n=60):
    ts = pd.date_range("2026-10-01", periods=n, freq="15min", tz="UTC")
    return pd.DataFrame({
        "timestamp": ts,
        "open": [100 + i * .01 for i in range(n)],
        "high": [101 + i * .01 for i in range(n)],
        "low": [99 + i * .01 for i in range(n)],
        "close": [100.2 + i * .01 for i in range(n)],
        "volume": [1000] * n,
    })


def _line(side, p0=(5, 101.0), p1=(35, 102.0), timestamps=True):
    frame = _frame()
    pts = []
    for idx, price in (p0, p1):
        pts.append({"index": idx, "price": price,
                    "ts": frame["timestamp"].iloc[idx].isoformat() if timestamps else "None"})
    slope = (p1[1] - p0[1]) / (p1[0] - p0[0])
    return {"side": side, "slope": slope,
            "intercept": p0[1] - slope * p0[0], "x0": p0[0], "x1": 59,
            "points": pts}


def test_null_anchor_is_never_painted_or_healed_from_later_tape():
    from analysis.render_kit import _canonicalize_pattern_anchors

    bad_line = _line("HIGH", timestamps=False)
    for point in bad_line["points"]:
        point.pop("index", None)
    bad = {"type": "TRENDLINE", "lines": [bad_line]}
    assert _canonicalize_pattern_anchors([bad], _frame()) == []

    # An explicit native pivot index is the only permitted repair source.
    indexed = _line("HIGH", timestamps=False)
    for point in indexed["points"]:
        point.pop("ts", None)
    out = _canonicalize_pattern_anchors(
        [{"type": "TRENDLINE", "lines": [indexed]}], _frame())
    assert len(out) == 1
    assert all("2026-10" in p["ts"] for p in out[0]["lines"][0]["points"])


def test_rejected_pair_law_cannot_keep_stale_triangle_name(monkeypatch):
    import analysis.pattern_law as law
    from analysis.render_kit import _law_stamp

    monkeypatch.setattr(law, "pair_metrics", lambda *a, **k: {})
    monkeypatch.setattr(law, "classify_pair", lambda *a, **k: "NONE")
    monkeypatch.setattr(law, "near_break", lambda *a, **k: (False, {}))
    monkeypatch.setattr(law, "bias_of", lambda *a, **k: "NEUTRAL")
    monkeypatch.setattr(law, "break_side_of", lambda *a, **k: "")

    upper, lower = _line("HIGH"), _line("LOW", (5, 99), (35, 100))
    stamped = _law_stamp(
        {"type": "TRIANGLE_ASCENDING", "lines": [upper, lower]},
        _frame(), upper, lower, replace_type=True)
    assert stamped["type"] == "NONE"
    assert stamped["law_slug"] == "NONE"
    assert stamped["law_valid"] is False


def test_albrox_selector_drops_terminal_law_rejection():
    from analysis.albrox import albrox_select_patterns

    rejected = {"type": "TRIANGLE_ASCENDING", "law_slug": "NONE",
                "law_valid": False,
                "lines": [_line("HIGH"), _line("LOW", (5, 99), (35, 100))]}
    valid = {"type": "TRENDLINE", "law_valid": True,
             "lines": [_line("HIGH", (20, 101), (45, 102))]}
    selected = albrox_select_patterns([rejected, valid], live_idx=59)
    assert [p["type"] for p in selected] == ["TRENDLINE"]


def test_pinval_renderer_keeps_only_detector_owned_native_pivots():
    from analysis.pinval import pinval_apply_render_contract
    from analysis.pattern_law import engine_stamp

    owned = {"type": "TRENDLINE", "law_valid": True,
             "lines": [_line("LOW", (8, 99), (40, 100))]}
    unrelated = {"type": "CHANNEL_ASCENDING",
                 "lines": [_line("HIGH"), _line("LOW", (5, 99), (35, 100))]}
    cand = SimpleNamespace(metadata={
        "pinval_detected_pattern": owned,
        "render_patterns": [unrelated],
        "pattern_law_all": [unrelated],
        "render_htf_pattern": "CHANNEL_ASCENDING",
        "render_htf_tf": "4h",
    })
    pinval_apply_render_contract(cand, _frame())
    # The later common engine stamp must not resurrect the legacy HTF alias.
    engine_stamp(cand.metadata, _frame(), "PINVAL")
    assert cand.metadata["render_patterns"] == [owned]
    assert cand.metadata["pattern_law_all"] == [owned]
    assert cand.metadata["render_htf_pattern"] is None
    assert cand.metadata["render_htf_tf"] is None
    assert cand.metadata["render_line_watch"][0]["ts0"] == owned["lines"][0]["points"][0]["ts"]


def test_snapshot_restore_is_byte_value_immutable_even_with_new_frame():
    from analysis.snapshot_lock import lock_render_geometry, snapshot_key

    original = {"type": "TRENDLINE", "lines": [_line("HIGH")]}
    store = {snapshot_key("LOCK-20261027"): {
        "render_patterns": [original], "render_zones": [],
        "pattern_type": "TRENDLINE", "geom_law": "OLD-BUT-FROZEN",
    }}
    cand = SimpleNamespace(signal_id="LOCK-20261027", metadata={
        "render_patterns": [{"type": "RANGE", "lo": 1, "hi": 2}],
        "pattern_type": "RANGE",
    })
    newer = _frame(90)
    newer.loc[newer.index[-1], "close"] = 999.0
    assert lock_render_geometry(cand, store.get, store.__setitem__, frame=newer) == "RESTORED"
    assert cand.metadata["render_patterns"] == [original]
    assert cand.metadata["pattern_type"] == "TRENDLINE"
    assert store[snapshot_key("LOCK-20261027")]["geom_law"] == "OLD-BUT-FROZEN"
