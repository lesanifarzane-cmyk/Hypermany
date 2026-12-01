"""Regression contract for the chart-required Spot domino and execution cap."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest


@pytest.fixture()
def isolated_kv(tmp_path, monkeypatch):
    monkeypatch.setenv("CANDIDATE_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CANDIDATE_DB_PATH", str(tmp_path / "spot-domino.db"))
    from database import bot_kv

    bot_kv._reset_cache()
    yield bot_kv
    bot_kv._reset_cache()


def _item(stage="INITIAL"):
    return {
        "stage": stage,
        "symbol": "BTCUSDT",
        "tf": "1d",
        "side": "HIGH",
        "pattern": "WEDGE_FALLING",
        "pattern_fa": "گوه نزولی",
        "rule_fa": "قانون هندسی",
        "close": 100.0,
        "edge": 101.0,
        "atr": 2.0,
        "distance_pct": 1.0,
        "vol_ratio": 1.0,
        "spot_pattern_id": "geometry-domino",
        "spot_lane": "MACRO",
        "spot_macro": True,
        "pattern_commands": [{
            "type": "WEDGE_FALLING",
            "shape": "converging",
            "spot_macro": True,
            "lines": [
                {"side": "HIGH", "x0": 0, "x1": 20, "slope": -0.1,
                 "intercept": 103, "touch_indices": [0, 10, 20]},
                {"side": "LOW", "x0": 0, "x1": 20, "slope": 0.02,
                 "intercept": 95, "touch_indices": [1, 11, 19]},
            ],
        }],
    }


def test_atomic_domino_has_exact_stage_parents_and_ascii_id(isolated_kv):
    from analysis.spot_engine import (
        SPOT_JOURNEY_SLOTS, spot_chain_claim_stage,
        spot_chain_commit_stage, spot_chain_snapshot,
    )

    expected_parent = {
        "initial": 0,
        "touch": 1001,
        "break_watch": 1002,
        "break_close": 1003,
        "confirm": 1004,
        "h1": 1001,
        "h2": 1006,
        "h3": 1007,
    }
    for index, stage in enumerate(SPOT_JOURNEY_SLOTS, start=1):
        claim = spot_chain_claim_stage(
            "BTCUSDT", "1d", "MACRO", "geometry-domino", stage,
            public_code="VIVA-SPOT-Y۱۲۳۴۵۶")
        assert claim["acquired"] is True
        assert claim["code"] == "VIVA-SPOT-Y123456"
        assert claim["reply_to"] == expected_parent[stage]
        stored = spot_chain_commit_stage(
            "BTCUSDT", "1d", "MACRO", "geometry-domino", stage,
            claim["code"], token=claim["token"],
            photo_mid=2000 + index, text_mid=1000 + index)
        assert stored[stage] == 1000 + index

    final = spot_chain_snapshot("BTCUSDT", "1d", "MACRO")
    assert final["stage_sequence"] == list(SPOT_JOURNEY_SLOTS)
    assert final["charts"] == 8
    assert final["code"] == "VIVA-SPOT-Y123456"


def test_nonadjacent_lifecycle_stage_fails_closed(isolated_kv):
    from analysis.spot_engine import (
        spot_chain_claim_stage, spot_chain_commit_stage,
    )

    initial = spot_chain_claim_stage(
        "SOLUSDT", "1d", "MACRO", "geometry-strict", "initial",
        public_code="VIVA-SPOT-Y654321")
    assert initial["acquired"]
    spot_chain_commit_stage(
        "SOLUSDT", "1d", "MACRO", "geometry-strict", "initial",
        initial["code"], token=initial["token"],
        photo_mid=3001, text_mid=3002)
    skipped_touch = spot_chain_claim_stage(
        "SOLUSDT", "1d", "MACRO", "geometry-strict", "break_watch",
        public_code=initial["code"])
    assert skipped_touch["acquired"] is False
    assert skipped_touch["reason"] == "PREDECESSOR_MISSING"
    touch = spot_chain_claim_stage(
        "SOLUSDT", "1d", "MACRO", "geometry-strict", "touch",
        public_code=initial["code"])
    assert touch["acquired"] is True
    assert touch["reply_to"] == 3002


def test_confirmation_bootstrap_materializes_all_four_predecessors(monkeypatch):
    import main

    stages = []

    def publish(item, bundles, stage):
        stages.append((stage, main._spot_domino_display_stage(item, stage)))
        return {"ok": True, "posted": True, "mid": 4000 + len(stages)}

    monkeypatch.setattr(main, "_spot_publish_domino_alert_stage", publish)
    frame = pd.DataFrame({
        "high": [102.0, 103.0], "low": [98.0, 99.0],
        "close": [100.0, 102.0],
    })
    candidate = SimpleNamespace(
        symbol="BTCUSDT", trigger_timeframe="1d", planned_entry=102.0,
        signal_id="VIVA-SPOT-Y123456", confirmed_at="2026-10-19T00:00:00Z",
        metadata={
            "public_code": "VIVA-SPOT-Y123456",
            "spot_pattern_id": "geometry-prefix",
            "pattern_type": "WEDGE_FALLING",
            "render_patterns": [{"type": "WEDGE_FALLING"}],
            "spot_macro": True, "spot_lane": "MACRO",
        },
    )
    assert main._spot_ensure_confirmation_predecessor(
        candidate, {"1d": frame}) is True
    assert stages == [
        ("initial", "MACRO_INSIDE"),
        ("touch", "TOUCH"),
        ("break_watch", "NEAR_BREAK"),
        ("break_close", "BREAK_UP"),
    ]


def test_only_one_worker_can_claim_the_same_stage(isolated_kv):
    from analysis.spot_engine import spot_chain_claim_stage

    def claim_once(_):
        return spot_chain_claim_stage(
            "ETHUSDT", "3d", "MACRO", "geometry-race", "initial")

    with ThreadPoolExecutor(max_workers=6) as pool:
        claims = list(pool.map(claim_once, range(12)))
    assert sum(bool(row.get("acquired")) for row in claims) == 1


def test_spot_package_links_photo_to_parent_and_text_to_own_photo(monkeypatch):
    import bot.messages_v7 as messages

    seen = {}

    def photo(image, caption, chat, **kwargs):
        seen["photo_parent"] = kwargs.get("reply_to_message_id")
        return 501

    def text(body, chat, **kwargs):
        seen["text_parent"] = kwargs.get("reply_to_message_id")
        return 502

    monkeypatch.setattr(messages, "send_photo", photo)
    monkeypatch.setattr(messages, "send_message", text)
    photo_mid, text_mid = messages._post_chart_then_text(
        b"png", "explanation", "spot", reply_to=400,
        required_chart=True, spot_domino=True)
    assert (photo_mid, text_mid) == (501, 502)
    assert seen == {"photo_parent": 400, "text_parent": 501}


def test_spot_sender_commits_initial_then_touch_to_same_chain(
        isolated_kv, monkeypatch):
    import bot.messages_v7 as messages
    from analysis.spot_engine import spot_chain_claim_stage, spot_chain_snapshot

    calls = []
    mids = iter([(701, 702), (703, 704)])

    def package(*args, **kwargs):
        calls.append(kwargs)
        return next(mids)

    monkeypatch.setattr(messages, "CHAT_ID_SPOT", "spot-test")
    monkeypatch.setattr(messages, "_publication_score_gate", lambda *a, **k: True)
    monkeypatch.setattr(messages, "_post_stage_chart_then_text", package)

    initial = _item("INITIAL")
    c1 = spot_chain_claim_stage(
        "BTCUSDT", "1d", "MACRO", "geometry-domino", "initial",
        public_code="VIVA-SPOT-Y123456")
    initial.update({"_domino_stage": "initial", "_domino_claim": c1})
    assert messages.send_spot_alert(initial, b"png") == 702

    touch = _item("TOUCH")
    c2 = spot_chain_claim_stage(
        "BTCUSDT", "1d", "MACRO", "geometry-domino", "touch",
        public_code="VIVA-SPOT-Y123456")
    touch.update({"_domino_stage": "touch", "_domino_claim": c2})
    assert messages.send_spot_alert(touch, b"png") == 704

    assert calls[0]["reply_to"] is None
    assert calls[1]["reply_to"] == 702
    assert all(call["spot_domino"] is True for call in calls)
    book = spot_chain_snapshot("BTCUSDT", "1d", "MACRO")
    assert book["initial"] == 702 and book["touch"] == 704


def test_required_lifecycle_bypasses_optional_chart_cap(isolated_kv):
    from analysis import spot_engine

    day = spot_engine._spot_budget_day()
    isolated_kv.set_json("spot_quality_chart_budget", {
        day: {"total": (spot_engine.SPOT_LIVE_CHART_DAILY_CAP
                        + spot_engine.SPOT_MACRO_CHART_DAILY_CAP),
              "live": spot_engine.SPOT_LIVE_CHART_DAILY_CAP,
              "macro": spot_engine.SPOT_MACRO_CHART_DAILY_CAP},
    })
    assert not spot_engine.spot_chart_budget_available("MACRO")
    assert not spot_engine.spot_chart_budget_available("LIVE")
    assert spot_engine.spot_chart_budget_available(
        "MACRO", required_lifecycle=True)
    assert spot_engine.spot_chart_budget_commit(
        "MACRO", required_lifecycle=True) == 1
    receipt = isolated_kv.get_json("spot_required_chart_receipts", {})
    assert receipt[day]["macro"] == 1


def test_all_macro_timeframes_survive_selection():
    from analysis.spot_engine import select_best_spot_timeframe

    rows = []
    for tf in ("1d", "3d", "1w"):
        row = _item("MACRO_INSIDE")
        row["tf"] = tf
        row["spot_pattern_id"] = f"geo-{tf}"
        rows.append(row)
    selected = select_best_spot_timeframe(rows)
    assert {row["tf"] for row in selected} == {"1d", "3d", "1w"}


def test_spot_confirmation_card_keeps_identifier_digits_ascii():
    from analysis.models import SignalCandidate
    from bot.messages_v7 import _tf_channel_text

    candidate = SignalCandidate(
        signal_id="VIVA-SPOT-Y۱۲۳۴۵۶", symbol="BTCUSDT", style="GRAND",
        setup_code="SPOTBREAK", setup_name="Spot", strategy_fa="Spot",
        direction="LONG", score=8, status="CONFIRMED",
        entry_zone_bottom=100, entry_zone_top=101, planned_entry=101,
        sl=90, tp1=110, tp2=120, rr_tp1=1, rr_tp2=2, bias="BULL",
        trigger_timeframe="1d",
        metadata={"market": "SPOT", "public_code": "VIVA-SPOT-Y۱۲۳۴۵۶",
                  "target_ladder": {"targets": [110, 120, 130],
                                    "weights": [60, 20, 20]}},
    )
    text = _tf_channel_text(candidate, "result")
    assert "VIVA-SPOT-Y123456" in text
    assert "VIVA-SPOT-Y۱۲۳۴۵۶" not in text


def test_stale_env_three_cannot_widen_confirmed_cap(monkeypatch):
    from analysis import tiered_scan
    from config import CONFIRMED_POSITION_CAP

    monkeypatch.setenv("VIVA_MAX_CONCURRENT_POSITIONS", "3")
    assert CONFIRMED_POSITION_CAP == 2
    assert tiered_scan.concurrent_cap() == 2
    assert tiered_scan.concurrent_ok(1) is True
    assert tiered_scan.concurrent_ok(2) is False


def test_main_orders_spot_ladder_before_confirmation_loop():
    source = Path("main.py").read_text(encoding="utf-8")
    start = source.index("def run_spot_scan")
    ladder = source.index("# ── SPOT DOMINO V2", start)
    confirmations = source.index("for cand in pending", start)
    assert ladder < confirmations
