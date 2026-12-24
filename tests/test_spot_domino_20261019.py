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
        "spot_lane": "LIVE",
        "spot_macro": False,
        "pattern_commands": [{
            "type": "WEDGE_FALLING",
            "shape": "converging",
            "spot_macro": False,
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
        "h1": 1005,
        "h2": 1006,
        "h3": 1007,
    }
    for index, stage in enumerate(SPOT_JOURNEY_SLOTS, start=1):
        claim = spot_chain_claim_stage(
            "BTCUSDT", "1d", "LIVE", "geometry-domino", stage,
            public_code="VIVA-SPOT-Y۱۲۳۴۵۶")
        assert claim["acquired"] is True
        assert claim["code"] == "VIVA-SPOT-Y123456"
        assert claim["reply_to"] == expected_parent[stage]
        assert claim["chart_required"] is (index == 1)
        stored = spot_chain_commit_stage(
            "BTCUSDT", "1d", "LIVE", "geometry-domino", stage,
            claim["code"], token=claim["token"],
            photo_mid=2001, text_mid=1000 + index)
        assert stored[stage] == 1000 + index

    final = spot_chain_snapshot("BTCUSDT", "1d", "LIVE")
    assert final["stage_sequence"] == list(SPOT_JOURNEY_SLOTS)
    assert final["charts"] == 1
    assert final["visual"]["photo"] == 2001
    assert final["code"] == "VIVA-SPOT-Y123456"


def test_later_stage_can_publish_directly_and_weaker_stage_cannot_walk_back(
        isolated_kv):
    from analysis.spot_engine import (
        spot_chain_claim_stage, spot_chain_commit_stage,
    )

    initial = spot_chain_claim_stage(
        "SOLUSDT", "1d", "LIVE", "geometry-strict", "initial",
        public_code="VIVA-SPOT-Y654321")
    assert initial["acquired"]
    spot_chain_commit_stage(
        "SOLUSDT", "1d", "LIVE", "geometry-strict", "initial",
        initial["code"], token=initial["token"],
        photo_mid=3001, text_mid=3002)

    # Owner correction: if the current observation is already break-watch,
    # TOUCH is obsolete and must not be backfilled first.
    watch = spot_chain_claim_stage(
        "SOLUSDT", "1d", "LIVE", "geometry-strict", "break_watch",
        public_code=initial["code"])
    assert watch["acquired"] is True
    assert watch["reply_to"] == 3002
    assert watch["chart_required"] is False
    spot_chain_commit_stage(
        "SOLUSDT", "1d", "LIVE", "geometry-strict", "break_watch",
        watch["code"], token=watch["token"],
        photo_mid=3001, text_mid=3004)

    touch = spot_chain_claim_stage(
        "SOLUSDT", "1d", "LIVE", "geometry-strict", "touch",
        public_code=initial["code"])
    assert touch["acquired"] is False
    assert touch["reason"] == "SUPERSEDED_BY_STRONGER_STAGE"


def test_confirmation_never_backfills_obsolete_warning_stages(monkeypatch):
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
            "spot_macro": False, "spot_lane": "LIVE",
        },
    )
    assert main._spot_ensure_confirmation_predecessor(
        candidate, {"1d": frame}) is True
    assert stages == []


def test_main_plans_only_the_current_strongest_stage():
    import main

    assert main._spot_domino_alert_prefix("initial") == ("initial",)
    assert main._spot_domino_alert_prefix("touch") == ("touch",)
    assert main._spot_domino_alert_prefix("break_watch") == ("break_watch",)
    assert main._spot_domino_alert_prefix("break_close") == ("break_close",)


def test_scan_owner_selects_strongest_stage_before_geometry_quality():
    from analysis.spot_engine import select_best_spot_timeframe

    initial = _item("INITIAL")
    watch = _item("NEAR_BREAK")
    for row in (initial, watch):
        row["spot_macro"] = False
        row["spot_lane"] = "LIVE"
        row["tf"] = "4h"
        row["pattern_commands"][0]["spot_macro"] = False
    initial["pattern_commands"][0]["spot_geometry_quality"] = 999.0
    watch["pattern_commands"][0]["spot_geometry_quality"] = 1.0
    selected = select_best_spot_timeframe([initial, watch])
    assert selected == [watch]


def test_stronger_pending_stage_atomically_supersedes_weaker_sender(isolated_kv):
    from analysis.spot_engine import (
        spot_chain_claim_is_active, spot_chain_claim_stage,
    )

    initial = spot_chain_claim_stage(
        "XRPUSDT", "4h", "LIVE", "geometry-strong", "initial",
        public_code="VIVA-SPOT-Y777777")
    assert initial["acquired"] is True
    assert spot_chain_claim_is_active(
        "XRPUSDT", "4h", "LIVE", "geometry-strong", "initial",
        initial["token"]) is True

    watch = spot_chain_claim_stage(
        "XRPUSDT", "4h", "LIVE", "geometry-strong", "break_watch",
        public_code=initial["code"])
    assert watch["acquired"] is True
    assert spot_chain_claim_is_active(
        "XRPUSDT", "4h", "LIVE", "geometry-strong", "initial",
        initial["token"]) is False
    assert spot_chain_claim_is_active(
        "XRPUSDT", "4h", "LIVE", "geometry-strong", "break_watch",
        watch["token"]) is True


def test_superseded_sender_never_contacts_telegram(isolated_kv, monkeypatch):
    import bot.messages_v7 as messages
    from analysis.spot_engine import spot_chain_claim_stage

    calls = []
    monkeypatch.setattr(messages, "CHAT_ID_SPOT", "spot-test")
    monkeypatch.setattr(messages, "_publication_score_gate", lambda *a, **k: True)
    monkeypatch.setattr(
        messages, "_post_stage_chart_then_text",
        lambda *a, **k: calls.append((a, k)) or (9001, 9002))

    initial_claim = spot_chain_claim_stage(
        "XRPUSDT", "4h", "LIVE", "geometry-strong", "initial",
        public_code="VIVA-SPOT-Y777777")
    watch_claim = spot_chain_claim_stage(
        "XRPUSDT", "4h", "LIVE", "geometry-strong", "break_watch",
        public_code=initial_claim["code"])
    assert watch_claim["acquired"] is True

    stale = _item("INITIAL")
    stale.update({
        "symbol": "XRPUSDT", "tf": "4h", "spot_macro": False,
        "spot_lane": "LIVE", "spot_pattern_id": "geometry-strong",
        "_domino_stage": "initial", "_domino_claim": initial_claim,
    })
    assert messages.send_spot_alert(stale, b"png") == 0
    assert calls == []


def test_only_one_worker_can_claim_the_same_stage(isolated_kv):
    from analysis.spot_engine import spot_chain_claim_stage

    def claim_once(_):
        return spot_chain_claim_stage(
            "ETHUSDT", "3d", "LIVE", "geometry-race", "initial")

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

    chart_calls = []
    text_calls = []

    def package(*args, **kwargs):
        chart_calls.append(kwargs)
        return 701, 702

    def text_only(owner, stage, role, text, chat, **kwargs):
        text_calls.append({"owner": owner, "stage": stage, "role": role,
                           "chat": chat, **kwargs})
        return 704

    monkeypatch.setattr(messages, "CHAT_ID_SPOT", "spot-test")
    monkeypatch.setattr(messages, "_publication_score_gate", lambda *a, **k: True)
    monkeypatch.setattr(messages, "_post_stage_chart_then_text", package)
    monkeypatch.setattr(messages, "_post_stage_text_only", text_only)

    initial = _item("INITIAL")
    c1 = spot_chain_claim_stage(
        "BTCUSDT", "1d", "LIVE", "geometry-domino", "initial",
        public_code="VIVA-SPOT-Y123456")
    initial.update({"_domino_stage": "initial", "_domino_claim": c1})
    assert messages.send_spot_alert(initial, b"png") == 702

    touch = _item("TOUCH")
    c2 = spot_chain_claim_stage(
        "BTCUSDT", "1d", "LIVE", "geometry-domino", "touch",
        public_code="VIVA-SPOT-Y123456")
    assert c2["chart_required"] is False and c2["reuse_photo_mid"] == 701
    touch.update({"_domino_stage": "touch", "_domino_claim": c2})
    assert messages.send_spot_alert(touch, None) == 704

    assert len(chart_calls) == 1
    assert chart_calls[0]["reply_to"] is None
    assert chart_calls[0]["spot_domino"] is True
    assert text_calls[0]["reply_to"] == 702
    assert text_calls[0]["stage"] == "spot_touch"
    assert text_calls[0]["role"] == "spot"
    book = spot_chain_snapshot("BTCUSDT", "1d", "LIVE")
    assert book["initial"] == 702 and book["touch"] == 704
    assert book["charts"] == 1
    assert book["nodes"]["touch"]["photo"] == 701


def test_spot_targets_are_text_only_even_when_chart_bytes_are_supplied(
        isolated_kv, monkeypatch):
    import bot.messages_v7 as messages
    from analysis.spot_engine import (
        spot_chain_claim_stage, spot_chain_commit_stage, spot_chain_snapshot,
    )

    initial = spot_chain_claim_stage(
        "BTCUSDT", "1d", "LIVE", "geometry-target-text", "initial",
        public_code="VIVA-SPOT-Y222222")
    spot_chain_commit_stage(
        "BTCUSDT", "1d", "LIVE", "geometry-target-text", "initial",
        initial["code"], token=initial["token"],
        photo_mid=8101, text_mid=8102)
    chart_calls, text_calls = [], []
    text_mids = iter((8203, 8204, 8205))
    monkeypatch.setattr(messages, "CHAT_ID_SPOT", "spot-test")
    monkeypatch.setattr(messages, "_publication_score_gate", lambda *a, **k: True)
    monkeypatch.setattr(
        messages, "_post_stage_chart_then_text",
        lambda *a, **k: chart_calls.append((a, k)) or (8201, 8202))

    def post_text(*args, **kwargs):
        text_calls.append((args, kwargs))
        return next(text_mids)

    monkeypatch.setattr(messages, "_post_stage_text_only", post_text)
    pos = {
        "code": initial["code"], "symbol": "BTCUSDT", "tf": "1d",
        "entry": 100.0, "stop": 90.0, "targets": [110.0, 120.0, 130.0],
        "weights": [60.0, 20.0, 20.0], "hits": [],
        "pattern": "WEDGE_FALLING", "spot_pattern_id": "geometry-target-text",
        "spot_lane": "LIVE", "render_patterns": [],
    }

    for index, (expected_mid, expected_parent) in enumerate(
            ((8203, 8102), (8204, 8203), (8205, 8204)), start=1):
        stage = f"h{index}"
        claim = spot_chain_claim_stage(
            "BTCUSDT", "1d", "LIVE", "geometry-target-text", stage,
            public_code=initial["code"])
        assert claim["acquired"] is True
        assert claim["chart_required"] is False
        assert claim["reuse_photo_mid"] == 8101
        assert claim["reply_to"] == expected_parent
        hit = {"kind": f"tp{index}", "index": index,
               "level": 100.0 + index * 10.0,
               "price": 101.0 + index * 10.0,
               "gain_pct": 1.0 + index * 10.0}
        assert messages.send_spot_hit(
            pos, hit, chart=b"must-be-ignored", file_id="must-be-ignored",
            slot=stage, chain_claim=claim) == expected_mid

    assert chart_calls == []
    assert [call[1]["reply_to"] for call in text_calls] == [8102, 8203, 8204]
    book = spot_chain_snapshot("BTCUSDT", "1d", "LIVE")
    assert [book[f"h{index}"] for index in range(1, 4)] == [8203, 8204, 8205]
    assert book["charts"] == 1
    for stage in ("h1", "h2", "h3"):
        assert book["nodes"][stage]["photo"] == 8101
        assert book["nodes"][stage]["visual_reused"] is True


def test_required_lifecycle_bypasses_optional_chart_cap(isolated_kv):
    from analysis import spot_engine

    day = spot_engine._spot_budget_day()
    isolated_kv.set_json("spot_quality_chart_budget", {
        day: {"total": spot_engine.SPOT_LIVE_CHART_DAILY_CAP,
              "live": spot_engine.SPOT_LIVE_CHART_DAILY_CAP,
              "macro": 0},
    })
    assert not spot_engine.spot_chart_budget_available("MACRO")
    assert not spot_engine.spot_chart_budget_available(
        "MACRO", required_lifecycle=True)
    assert not spot_engine.spot_chart_budget_available("LIVE")
    assert spot_engine.spot_chart_budget_available(
        "LIVE", required_lifecycle=True)
    assert spot_engine.spot_chart_budget_commit(
        "LIVE", required_lifecycle=True) == 1
    receipt = isolated_kv.get_json("spot_required_chart_receipts", {})
    assert receipt[day]["live"] == 1


def test_all_retired_macro_timeframes_are_dropped_before_selection():
    from analysis.spot_engine import select_best_spot_timeframe

    rows = []
    for tf in ("1d", "3d", "1w"):
        row = _item("MACRO_INSIDE")
        row.update({"tf": tf, "spot_pattern_id": f"geo-{tf}",
                    "spot_macro": True, "spot_lane": "MACRO"})
        row["pattern_commands"][0]["spot_macro"] = True
        rows.append(row)
    assert select_best_spot_timeframe(rows) == []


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
    end = source.index("\ndef ", start + 4)
    lane = source[start:end]
    ladder = lane.index("# Strongest-only Spot publication")
    confirmations = lane.index("for cand in pending")
    assert ladder < confirmations
