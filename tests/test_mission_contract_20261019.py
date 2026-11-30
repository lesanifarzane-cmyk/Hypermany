from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest


ROOT = Path(__file__).resolve().parents[1]


def _frame(n: int, freq: str = "15min", start: str = "2026-01-01") -> pd.DataFrame:
    ts = pd.date_range(start, periods=n, freq=freq, tz="UTC")
    return pd.DataFrame(
        {
            "timestamp": ts,
            "open": [100.0] * n,
            "high": [101.0] * n,
            "low": [99.0] * n,
            "close": [100.0] * n,
            "volume": [1_000.0] * n,
        }
    )


def _snapshot_candidate(tf: str = "15m") -> SimpleNamespace:
    return SimpleNamespace(
        signal_id="MISSION-SNAPSHOT",
        symbol="BTCUSDT",
        setup_code="PINVAL",
        direction="LONG",
        trigger_timeframe=tf,
        planned_entry=100.0,
        sl=96.0,
        tp1=104.0,
        tp2=112.0,
        confirmed_at="2026-01-01T08:00:00+00:00",
        metadata={
            "target_ladder": {
                "targets": [104.0, 108.0, 112.0],
                "weights": [60.0, 20.0, 20.0],
            },
            "render_patterns": [
                {
                    "type": "CHANNEL_ASCENDING",
                    "geometry_owner": "PINVAL_NATIVE_ASSOCIATION",
                    "lines": [
                        {
                            "side": "HIGH",
                            "slope": -0.1,
                            "intercept": 111.0,
                            "points": [
                                {"index": 2, "price": 110.8,
                                 "ts": "2026-01-01T00:30:00+00:00"},
                                {"index": 30, "price": 108.0,
                                 "ts": "2026-01-01T07:30:00+00:00"},
                            ],
                        }
                    ],
                }
            ],
            "owned_pattern": {
                "type": "CHANNEL_ASCENDING",
                "geometry_owner": "PINVAL_NATIVE_ASSOCIATION",
                "lines": [{"side": "HIGH", "slope": -0.1,
                           "intercept": 111.0,
                           "points": [{"index": 2, "price": 110.8},
                                      {"index": 30, "price": 108.0}]}],
            },
            "render_zones": [{"kind": "ENTRY", "low": 99.5, "high": 100.5}],
            "tool_entry_ts": "2026-01-01T08:00:00+00:00",
            "tool_anchor_ts": "2026-01-01T08:00:00+00:00",
        },
    )


def _ourbit_rows(n: int = 130) -> list[dict]:
    rows = []
    for i in range(n):
        turnover = float(50_000_000 - i * 100_000)
        rows.append(
            {
                "symbol": f"C{i:03d}USDT",
                "turnover24h": turnover,
                "volume24h": turnover / (10.0 + i),
                "last_price": 10.0 + i,
                "price_change_24h": float((i % 13) - 6),
                "spread_pct": 0.05,
                "funding_rate": 0.0001,
                "open_interest": turnover / 5.0,
            }
        )
    return rows


def test_ourbit_rank_helper_is_deterministic_exact_top_100():
    from data.ourbit import rank_ourbit_futures

    rows = _ourbit_rows()
    rows.insert(2, {"symbol": "BTCUSDC", "turnover24h": 10**12,
                    "volume24h": 10**9, "last_price": 1.0,
                    "price_change_24h": 50.0})
    ranked = rank_ourbit_futures(rows, limit=100)
    assert len(ranked) == 100
    assert [row["symbol"] for row in ranked] == [f"C{i:03d}USDT" for i in range(100)]
    assert [row["ourbit_rank"] for row in ranked] == list(range(1, 101))
    assert all(row["last_price"] > 0 for row in ranked)
    assert all(row["market_movement"] in {"UP", "DOWN", "FLAT"} for row in ranked)


def test_scan_universe_reserves_three_exact_macro_seats(monkeypatch):
    from data import marketcap, ourbit, ranking, universe as u

    rows = _ourbit_rows()
    details = {
        f"C{i:03d}USDT": {"symbol": f"C{i:03d}_USDT",
                           "baseCoin": f"C{i:03d}", "quoteCoin": "USDT"}
        for i in range(120)
    }
    native_bases = {f"C{i:03d}" for i in range(120)}
    monkeypatch.setattr(ourbit, "get_ourbit_tickers", lambda use_cache=True: copy.deepcopy(rows))
    monkeypatch.setattr(ourbit, "get_contract_details",
                        lambda force=False: copy.deepcopy(details))
    monkeypatch.setattr(ourbit, "get_ourbit_hot_contracts",
                        lambda limit=100, use_cache=True: [])
    monkeypatch.setattr(ourbit, "ourbit_listed", lambda symbol: True)
    monkeypatch.setattr(ranking, "get_global_ranking", lambda: {})
    monkeypatch.setattr(ranking, "get_ranked_symbols", lambda: [])
    monkeypatch.setattr(marketcap, "top_crypto_bases",
                        lambda limit=100: set(native_bases))
    monkeypatch.setattr(u, "get_instruments", lambda: [])
    monkeypatch.setattr(u, "get_tickers", lambda use_cache=False: [])
    monkeypatch.setattr(u, "get_klines", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        u,
        "SETTINGS",
        SimpleNamespace(
            watchlist_refresh_minutes=60,
            watchlist_top_turnover=100,
            watchlist_top_relative_volume=20,
            watchlist_max_symbols=100,
            watchlist_prefilter_symbols=200,
            watchlist_min_turnover_usd=5_000_000.0,
            watchlist_max_spread_percent=0.25,
            watchlist_min_listing_days=14,
            watchlist_allowed_asset_classes="CRYPTO,METAL,COMMODITY",
            watchlist_max_forex_symbols=0,
            watchlist_max_tradfi_symbols=15,
        ),
    )

    symbols, metrics = u.DynamicUniverse()._build()
    # The three macro seats are no longer silently backfilled by crypto.  This
    # fixture omits XAU/SILVER/BRENTOIL, so the visible short list is exactly the
    # 97 crypto allocation rather than an incorrect 100-crypto composition.
    assert symbols == [f"C{i:03d}USDT" for i in range(97)]
    assert len(metrics) == 97
    assert [metrics[s]["ourbit_rank"] for s in symbols] == list(range(1, 98))
    assert all(metrics[s]["selection_source"] == "OURBIT_TURNOVER_FALLBACK"
               for s in symbols)


def test_futures_and_spot_ladders_are_three_equal_price_steps_with_60_20_20():
    from analysis.spot_engine import SPOT_WEIGHTS, spot_risk_levels
    from analysis.trade_management import EXIT_WEIGHTS, build_ladder

    long_ladder = build_ladder(100.0, 96.0, "LONG", {"tick_size": 0.01},
                               final_target=112.0, trigger_tf="1d")
    assert list(EXIT_WEIGHTS) == [60.0, 20.0, 20.0]
    assert long_ladder["weights"] == [60.0, 20.0, 20.0]
    t1, t2, t3 = long_ladder["targets"]
    assert [t1 - 100.0, t2 - t1, t3 - t2] == pytest.approx(
        [(t3 - 100.0) / 3.0] * 3
    )

    short_ladder = build_ladder(100.0, 104.0, "SHORT", {"tick_size": 0.01},
                                final_target=88.0, trigger_tf="1d")
    assert short_ladder["weights"] == [60.0, 20.0, 20.0]
    s1, s2, s3 = short_ladder["targets"]
    assert [100.0 - s1, s1 - s2, s2 - s3] == pytest.approx(
        [(100.0 - s3) / 3.0] * 3
    )

    spot = spot_risk_levels(close=100.0, upper=100.2, lower_vals=[95.0],
                            atr=1.0, path_abs=12.0, swing_low=97.0,
                            df_highs=[103.0, 108.0, 111.0])
    assert list(SPOT_WEIGHTS) == [60.0, 20.0, 20.0]
    p1, p2, p3 = [float(x) for x in spot["targets"]]
    assert [p1 - 100.0, p2 - p1, p3 - p2] == pytest.approx(
        [(p3 - 100.0) / 3.0] * 3
    )


def test_owned_open_1h_futures_tool_has_exactly_one_2h_escape_rung(monkeypatch):
    from bot import messages_v7 as m

    candidate = SimpleNamespace(
        trigger_timeframe="1h", setup_code="TECHCLASSIC", status="CONFIRMED",
        market={},
        metadata={
            "market": "FUTURES",
            "tool_entry_ts": "2026-01-01T00:00:00+00:00",
            "target_ladder": {"targets": [1, 2, 3], "weights": [60, 20, 20],
                              "hit_index": 0, "closed": False},
        },
    )
    data = _frame(80)

    monkeypatch.setattr(m, "_tool_escape", lambda *_a, **_k: 0)
    assert m._lifecycle_view_plan(candidate, frame=data) == ("1h", 0, "")

    monkeypatch.setattr(m, "_tool_escape", lambda *_a, **_k: 1)
    view, escaped, note = m._lifecycle_view_plan(candidate, frame=data)
    assert view == "2h" and escaped == 1
    assert "تایم تریگر" in note

    src = (ROOT / "bot/messages_v7.py").read_text(encoding="utf-8")
    assert 'LIFECYCLE_VIEW_LADDER = {"1h": ["2h"]}' in src
    assert "return str(ladder[0]) if ladder else base" in src


def test_confirmed_snapshot_restores_detached_geometry_anchors_ladder_and_trigger_tf():
    from analysis.quality_engine import apply_confirmed_snapshot, freeze_confirmed_snapshot

    candidate = _snapshot_candidate()
    original = copy.deepcopy(candidate.metadata)
    snap = freeze_confirmed_snapshot(candidate)
    assert snap["weights"] == [60.0, 20.0, 20.0]

    # Mutate both the live payload and nested objects that used to alias the
    # snapshot. The frozen copy must remain byte-for-byte detached.
    candidate.planned_entry = 555.0
    candidate.sl = 444.0
    candidate.tp1 = 600.0
    candidate.tp2 = 700.0
    candidate.trigger_timeframe = "4h"
    candidate.metadata["target_ladder"] = {"targets": [600.0], "weights": [100.0]}
    candidate.metadata["render_patterns"][0]["lines"][0]["slope"] = 99.0
    candidate.metadata["render_zones"] = []
    candidate.metadata["tool_entry_ts"] = "2030-01-01T00:00:00+00:00"
    candidate.metadata["owned_pattern"] = {"type": "FOREIGN", "lines": []}

    assert apply_confirmed_snapshot(candidate) is True
    assert candidate.planned_entry == 100.0
    # The canonical 15m stop policy runs before the immutable snapshot, so the
    # 4% legacy input is normalized once to the 2% ceiling and then restored.
    assert candidate.sl == 98.0
    assert candidate.tp1 == 104.0
    assert candidate.tp2 == 112.0
    assert candidate.trigger_timeframe == "15m"
    assert candidate.metadata["target_ladder"] == original["target_ladder"]
    assert candidate.metadata["render_patterns"] == original["render_patterns"]
    assert candidate.metadata["render_zones"] == original["render_zones"]
    assert pd.Timestamp(candidate.metadata["tool_entry_ts"]) == pd.Timestamp(
        original["tool_entry_ts"]).tz_convert("UTC").tz_localize(None)
    assert candidate.metadata["owned_pattern"] == original["owned_pattern"]


def test_non_techclassic_and_spot_have_no_pivot_selection_circles():
    from bot.messages_v7 import _draw_techclassic_pivot_circles

    class Axis:
        def __init__(self):
            self.calls = 0

        def scatter(self, *_args, **_kwargs):
            self.calls += 1

    ax = Axis()
    non_tech = SimpleNamespace(setup_code="PINVAL")
    tech = SimpleNamespace(setup_code="TECHCLASSIC")
    assert _draw_techclassic_pivot_circles(ax, non_tech, [1], [2], s=3) is False
    assert ax.calls == 0
    assert _draw_techclassic_pivot_circles(ax, tech, [1], [2], s=3) is True
    assert ax.calls == 1

    for rel in ["tools/render_spot_cryptocove.py", "analysis/spot_pattern_engine.py"]:
        src = (ROOT / rel).read_text(encoding="utf-8")
        assert ".scatter(" not in src, f"pivot-selection circle remains in {rel}"


def test_non_techclassic_projection_contract_is_solid_through_live_plus_six():
    from analysis.render_contract import (PROJECTION_SOLID_FORWARD_BARS,
                                          projection_solid_end)

    assert PROJECTION_SOLID_FORWARD_BARS == 6
    assert projection_solid_end(20.0, 32.0) == pytest.approx(26.0)
    assert projection_solid_end(20.0, 24.0) == pytest.approx(24.0)

    active = (ROOT / "tools/render_spot_cryptocove.py").read_text(encoding="utf-8")
    legacy = (ROOT / "analysis/spot_pattern_engine.py").read_text(encoding="utf-8")
    assert "projection_solid_end" in active
    assert "projection_solid_end" in legacy
    assert "_hold = 5" not in legacy


def _owned_pattern(touches: int) -> dict:
    def line(side: str, level: float) -> dict:
        evidence = [
            {"index": 4, "price": level},
            {"index": 24, "price": level},
            {"index": 44, "price": level},
        ][:touches]
        return {
            "side": side,
            "slope": 0.0,
            "intercept": level,
            "points": evidence[:2],
            "touch_evidence": evidence,
            "touch_count": touches,
        }

    return {
        "type": "CHANNEL_ASCENDING",
        "law_slug": "CHANNEL_ASCENDING",
        "law_valid": True,
        "near_break": True,
        "lines": [line("HIGH", 101.0), line("LOW", 99.0)],
    }


def test_recall_calibration_accepts_strong_touching_detector_geometry_only():
    from analysis.pinval import (PIN_PATTERN_TOUCH_TOLERANCE_ATR,
                                 associate_pin_pattern)

    data = _frame(60)
    assert PIN_PATTERN_TOUCH_TOLERANCE_ATR == pytest.approx(0.75)

    strong_pattern = _owned_pattern(3)
    strong_pattern["near_break"] = False  # PIN reaction does not need breakout state
    strong = associate_pin_pattern(
        data, pin_index=59, direction="LONG", pin_low=99.6, pin_high=101.1,
        atr_value=1.0, patterns=[strong_pattern]
    )
    assert strong is not None
    assert strong["geometry_owner"] == "PINVAL_NATIVE_ASSOCIATION"

    weak_stub = associate_pin_pattern(
        data, pin_index=59, direction="LONG", pin_low=99.6, pin_high=101.1,
        atr_value=1.0, patterns=[_owned_pattern(2)]
    )
    assert weak_stub is None

    unrelated = associate_pin_pattern(
        data, pin_index=59, direction="LONG", pin_low=96.0, pin_high=97.0,
        atr_value=1.0, patterns=[_owned_pattern(3)]
    )
    assert unrelated is None


def test_publication_remains_fail_closed_for_foreign_or_watch_only_geometry():
    from analysis.publication_policy import geometry_publication_decision

    subject = SimpleNamespace(
        signal_id="ALBROX-WATCH",
        setup_code="ALBROX",
        metadata={
            "geometry_publication_required": True,
            "geometry_owner": "GENERIC_RENDER",
            "owned_pattern": {
                "type": "TRENDLINE",
                "geometry_owner": "GENERIC_RENDER",
                "lines": [{
                    "side": "HIGH", "slope": -0.1, "intercept": 105.0,
                    "points": [{"index": 5, "price": 104.5},
                               {"index": 25, "price": 102.5}],
                }],
            },
        },
    )
    decision = geometry_publication_decision(subject, stage="confirmation")
    assert decision.allowed is False
    assert decision.reason == "ALBROX_DETECTOR_GEOMETRY_MISSING"


def test_all_public_fallbacks_use_60_20_20():
    for rel in ["bot/messages_v7.py", "webapp_viva.py",
                "analysis/trade_management.py", "analysis/spot_engine.py"]:
        src = (ROOT / rel).read_text(encoding="utf-8")
        assert "[40.0, 30.0, 30.0]" not in src
        assert "[40, 30, 30]" not in src
        assert "[50, 30, 20]" not in src
