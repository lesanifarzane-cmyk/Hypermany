"""Zone module (owner 2026-12-24): accumulation/distribution zones from the tape."""
from __future__ import annotations

from smart_money.zone_module import detect_zones

T0 = 1_797_200_000_000


def _bars(n=60, *, base=100.0, drift=0.15, vol=100_000.0, bump_last=True):
    bars = []
    for i in range(n):
        t = T0 + i * 300_000
        px = base + drift * i
        bars.append({
            "open_time_ms": t, "close_time_ms": t + 299_999,
            "open": px, "high": px * 1.01, "low": px * 0.99,
            "close": px * 1.005, "volume_quote": vol,
        })
        if bump_last and i == n - 1:
            bars[-1]["volume_quote"] = vol * 5.0
    return bars


def test_empty_tape_is_neutral():
    z = detect_zones([], price=1.0, direction="LONG")
    assert z["kind"] == "NEUTRAL"
    assert z["confidence"] == 0.0
    assert z["support"] == 0.0


def test_thin_tape_is_neutral():
    z = detect_zones(_bars(n=5), price=100.0, direction="LONG")
    assert z["kind"] == "NEUTRAL"


def test_long_tape_reports_accumulation_or_neutral_honestly():
    bars = _bars(n=80, base=90.0, drift=0.5)
    z = detect_zones(bars, price=120.0, direction="LONG")
    assert z["kind"] in ("ACCUMULATION", "NEUTRAL")
    assert z["support"] > 0 and z["resistance"] > z["support"]
    assert z["volume_share"] >= 0.0


def test_short_tape_reports_distribution_or_neutral():
    bars = _bars(n=80, base=120.0, drift=-0.5)
    z = detect_zones(bars, price=90.0, direction="SHORT")
    assert z["kind"] in ("DISTRIBUTION", "NEUTRAL")
    assert z["support"] > 0 and z["resistance"] > z["support"]


def test_zones_carry_swing_levels_not_fake_precision():
    z = detect_zones(_bars(n=60), price=100.0, direction="LONG")
    # LONG bias: support at the tape low, resistance at the tape high.
    assert 0 < z["support"] <= z["resistance"]
