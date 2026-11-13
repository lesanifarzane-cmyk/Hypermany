"""Regression coverage for VIVA Telegram pairing, market isolation and early confirms."""
from types import SimpleNamespace


def test_chart_required_package_never_falls_back_to_text(monkeypatch):
    import bot.messages_v7 as M
    sent = []
    monkeypatch.setattr(M, "send_photo", lambda *a, **k: 0)
    monkeypatch.setattr(M, "send_message", lambda *a, **k: sent.append(a) or 123)
    photo_mid, text_mid = M._post_chart_then_text(
        b"png", "trade card", "-100123", require_chart=True)
    assert (photo_mid, text_mid) == (0, 0)
    assert sent == []


def test_candidate_lineage_never_crosses_spot_and_perpetual():
    from database.candidate_store import _same_alert_lineage

    def candidate(market):
        return SimpleNamespace(
            symbol="BTCUSDT", trigger_timeframe="4h", setup_code="PINVAL",
            direction="LONG", zone_mid=100.0,
            metadata={"market": market, "atr": 2.0},
        )

    assert _same_alert_lineage(candidate("SPOT"), candidate("FUTURES")) is False
    assert _same_alert_lineage(candidate("PERPETUAL"), candidate("FUTURES")) is True


def test_tohom_close_beyond_tp1_is_missed_not_confirmed(monkeypatch):
    import pandas as pd
    import main as App
    import analysis.tohom as TOHOM
    import analysis.confirm_r62 as Confirm

    cand = SimpleNamespace(
        signal_id="tohom-missed", symbol="BTCUSDT", direction="LONG",
        setup_code="ALBROX", sl=100.0, tp1=110.0, planned_entry=105.0,
        status="APPROACHING", confirmed_at="",
        metadata={"atr": 1.0},
    )
    def fake_eval(candidate, frame, sub_tf=None):
        candidate.metadata.update({
            "technical_confirmation_complete": True,
            "tohom_confirm_close": 111.0,
            "tohom_confirm_bar": "2026-11-14 12:00:00",
        })
        candidate.status = "CONFIRMED"
        candidate.confirmed_at = "2026-11-14T12:05:00+00:00"
        return True, candidate, "early"
    monkeypatch.setattr(TOHOM, "tohom_frame_tf", lambda c: "5m")
    monkeypatch.setattr(TOHOM, "evaluate_tohom_confirmation", fake_eval)
    monkeypatch.setattr(Confirm, "confirm_edge_at", lambda *a, **k: 0.0)
    frame = pd.DataFrame({
        "timestamp": pd.date_range("2026-11-14", periods=30, freq="5min"),
        "open": [100.0] * 30, "high": [101.0] * 30,
        "low": [99.0] * 30, "close": [100.0] * 30,
        "volume": [1000.0] * 30,
    })
    monkeypatch.setattr(App, "get_klines", lambda *a, **k: frame)
    ok, result, _ = App._r62_tohom_attempt(cand, 111.0, {})
    assert ok is False
    assert result.status == "APPROACHING"
    assert result.confirmed_at == ""
    assert result.metadata["tohom_entry_missed"] is True
    assert "technical_confirmation_complete" not in result.metadata


def test_tohom_close_inside_entry_ladder_can_confirm(monkeypatch):
    import pandas as pd
    import main as App
    import analysis.tohom as TOHOM
    import analysis.confirm_r62 as Confirm

    cand = SimpleNamespace(
        signal_id="tohom-valid", symbol="BTCUSDT", direction="LONG",
        setup_code="ALBROX", sl=100.0, tp1=110.0, planned_entry=105.0,
        status="APPROACHING", confirmed_at="",
        metadata={"atr": 1.0},
    )
    def fake_eval(candidate, frame, sub_tf=None):
        candidate.metadata.update({
            "technical_confirmation_complete": True,
            "tohom_confirm_close": 105.0,
            "tohom_confirm_bar": "2026-11-14 12:00:00",
        })
        candidate.status = "CONFIRMED"
        candidate.confirmed_at = "2026-11-14T12:05:00+00:00"
        return True, candidate, "early"
    monkeypatch.setattr(TOHOM, "tohom_frame_tf", lambda c: "5m")
    monkeypatch.setattr(TOHOM, "evaluate_tohom_confirmation", fake_eval)
    monkeypatch.setattr(Confirm, "confirm_edge_at", lambda *a, **k: 0.0)
    frame = pd.DataFrame({
        "timestamp": pd.date_range("2026-11-14", periods=30, freq="5min"),
        "open": [100.0] * 30, "high": [101.0] * 30,
        "low": [99.0] * 30, "close": [100.0] * 30,
        "volume": [1000.0] * 30,
    })
    monkeypatch.setattr(App, "get_klines", lambda *a, **k: frame)
    ok, result, _ = App._r62_tohom_attempt(cand, 105.0, {})
    assert ok is True
    assert result.planned_entry == 105.0
    assert result.metadata["fast_break_bar"] == "2026-11-14 12:00:00"


def test_partial_telegram_cleanup_keeps_only_failed_receipts(monkeypatch):
    import bot.messages_v7 as M
    from types import SimpleNamespace

    candidate = SimpleNamespace(
        signal_id="cleanup-partial", created_at="2026-11-14T00:00:00+00:00",
        metadata={
            "education_chart_message_id": 11,
            "education_message_id": 12,
            "alert_posts_purged": False,
        },
    )
    chain = {"edu": 11, "anchor_pro": 13, "upd": 99, "approach": 13}
    monkeypatch.setattr(M, "_candidate_message_package",
                        lambda c: {"-100edu": [11, 12, 13]})
    monkeypatch.setattr(M, "delete_messages_detailed",
                        lambda chat, ids: ([11, 13], [12]))
    monkeypatch.setattr(M, "_setup_chain_get", lambda c: dict(chain))
    monkeypatch.setattr(M, "_setup_chain_set",
                        lambda c, value: chain.update(value))
    monkeypatch.setattr("database.candidate_store.candidate_status",
                        lambda sid: "APPROACHING")
    monkeypatch.setattr("database.candidate_store.update_candidate",
                        lambda c: None)

    result = M.purge_unconfirmed_candidate_package(candidate, return_details=True)
    assert result == {"attempted": 3, "deleted": 2, "failed": 1}
    assert "education_chart_message_id" not in candidate.metadata
    assert candidate.metadata["education_message_id"] == 12
    assert candidate.metadata["alert_posts_purged"] is False
    assert chain["edu"] == 0 and chain["anchor_pro"] == 0
    assert chain["upd"] == 99


def test_full_cleanup_merges_purged_timestamp_without_erasing_chain(monkeypatch):
    import bot.messages_v7 as M
    from types import SimpleNamespace

    candidate = SimpleNamespace(
        signal_id="cleanup-full", created_at="2026-11-14T00:00:00+00:00",
        metadata={"education_message_id": 21},
    )
    chain = {"edu": 21, "anchor_pro": 22, "upd": 23, "confirmed": 24}
    monkeypatch.setattr(M, "_candidate_message_package",
                        lambda c: {"-100edu": [21]})
    monkeypatch.setattr(M, "delete_messages_detailed",
                        lambda chat, ids: ([21], []))
    monkeypatch.setattr(M, "_setup_chain_get", lambda c: dict(chain))
    monkeypatch.setattr(M, "_setup_chain_set",
                        lambda c, value: chain.update(value))
    monkeypatch.setattr("database.candidate_store.candidate_status",
                        lambda sid: "APPROACHING")
    monkeypatch.setattr("database.candidate_store.update_candidate",
                        lambda c: None)
    monkeypatch.setattr("database.bot_kv.delete_keys", lambda keys: None)

    result = M.purge_unconfirmed_candidate_package(candidate, return_details=True)
    assert result == {"attempted": 1, "deleted": 1, "failed": 0}
    assert candidate.metadata["alert_posts_purged"] is True
    assert candidate.metadata["telegram_cleanup_status"] == "PURGED"
    assert chain["edu"] == 0
    assert chain["anchor_pro"] == 22 and chain["upd"] == 23
    assert chain["confirmed"] == 24
    assert chain["telegram_purged_at"]


def test_delete_messages_detailed_reports_exact_partial_success(monkeypatch):
    import bot.messages_v7 as M
    monkeypatch.setattr(M, "TOKEN", "test-token")
    monkeypatch.setattr(M, "_tg_post", lambda *a, **k: {"ok": False})
    monkeypatch.setattr(M, "delete_message", lambda chat, mid: int(mid) != 32)
    succeeded, failed = M.delete_messages_detailed("-100edu", [31, 32, 33])
    assert succeeded == [31, 33]
    assert failed == [32]


def test_pattern_id_ignores_scan_window_length_and_uses_pivot_anchors():
    from types import SimpleNamespace
    from analysis.pattern_engine import pattern_id_for

    upper = SimpleNamespace(
        points=[
            {"index": 10, "price": 110.0, "timestamp": "2026-11-01 00:00:00"},
            {"index": 25, "price": 108.0, "timestamp": "2026-11-03 12:00:00"},
            {"index": 41, "price": 106.0, "timestamp": "2026-11-06 04:00:00"},
        ],
        slope=-0.1, intercept=111.0, first_index=10,
    )
    lower = SimpleNamespace(
        points=[
            {"index": 12, "price": 100.0, "timestamp": "2026-11-01 08:00:00"},
            {"index": 28, "price": 102.0, "timestamp": "2026-11-04 00:00:00"},
            {"index": 44, "price": 104.0, "timestamp": "2026-11-06 16:00:00"},
        ],
        slope=0.1, intercept=99.0, first_index=12,
    )
    first = pattern_id_for("CHANNEL", "4h", upper, lower, 120)
    later_window = pattern_id_for("CHANNEL", "4h", upper, lower, 180)
    changed_anchor = SimpleNamespace(
        points=[*upper.points[:-1],
                {"index": 41, "price": 106.0, "timestamp": "2026-11-06 08:00:00"}],
        slope=-0.1, intercept=111.0, first_index=10,
    )
    changed = pattern_id_for("CHANNEL", "4h", changed_anchor, lower, 180)
    assert first == later_window
    assert first != changed


def test_same_pattern_id_absorbs_zone_drift_but_not_a_new_pattern():
    from database.candidate_store import _same_alert_lineage

    def candidate(pid, zone):
        return SimpleNamespace(
            symbol="LINKUSDT", trigger_timeframe="2h", setup_code="ALBROX",
            direction="LONG", zone_mid=zone,
            metadata={"pattern_id": pid, "atr": 1.0},
        )

    assert _same_alert_lineage(candidate("channel-abc", 10.0),
                               candidate("channel-abc", 11.0)) is True
    assert _same_alert_lineage(candidate("channel-abc", 10.0),
                               candidate("channel-def", 10.0)) is False


def test_stage_b_has_no_trade_tool_and_defers_live_anchor():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    source = (root / "bot" / "messages_v7.py").read_text(encoding="utf-8")
    assert "generate_chart(_df73, candidate, confirmed=False)" in source
    assert "preconfirm_tool=True" not in source
    assert 'candidate.metadata.pop("tool_entry_ts", None)' in source
    assert 'candidate.metadata.pop("tool_anchor_ts", None)' in source


def test_stage_c_activation_posts_confirmation_chart_before_text(monkeypatch):
    from types import SimpleNamespace
    import bot.messages_v7 as M

    candidate = SimpleNamespace(
        signal_id="stage-c-pair", symbol="BTCUSDT", setup_code="PINVAL",
        direction="LONG", planned_entry=100.0,
        metadata={"stage_b_text_mid": 77, "confirmed_snapshot": {}},
    )
    posted = {}
    chain = {}
    monkeypatch.setattr(M, "_live_price_for_message", lambda c: 101.0)
    monkeypatch.setattr(M, "_confirmed_chart_caption", lambda c: "confirmed text")
    monkeypatch.setattr(M, "_public_code", lambda c: "VIVA-TEST")
    monkeypatch.setattr(M, "_chart_label", lambda **k: "chart label")
    monkeypatch.setattr(M, "_telegram_message_link", lambda *a: "https://t.me/x/99")
    monkeypatch.setattr(M, "_setup_chain_get", lambda c: dict(chain))
    monkeypatch.setattr(M, "_setup_chain_set", lambda c, value: chain.update(value))
    monkeypatch.setattr(M, "_sig_mirror", lambda *a, **k: 0)
    monkeypatch.setattr(M, "CHAT_ID_EXECUTION", "-100exec")
    monkeypatch.setattr(M, "_LAST_PHOTO_FILE", {88: "telegram-file-id"})

    def post(chart, text, target, **kwargs):
        posted.update({"chart": chart, "text": text, "target": target, **kwargs})
        return 88, 99
    monkeypatch.setattr(M, "_post_chart_then_text", post)

    assert M._send_activation_reply(candidate, b"confirmation-png") is True
    assert posted["chart"] == b"confirmation-png"
    assert posted["text"].endswith("confirmed text")
    assert posted["target"] == "-100exec"
    assert posted["reply_to"] == 77
    assert posted["require_chart"] is True
    assert candidate.metadata["confirmation_photo_message_id"] == 88
    assert candidate.metadata["confirmation_chart_message_id"] == 99
    assert candidate.metadata["confirmation_chart_sent"] is True
    assert candidate.metadata["confirmation_message_sent"] is True


def test_standard_confirmation_uses_live_frame_for_tool_anchor(monkeypatch):
    import pandas as pd
    import bot.messages_v7 as M
    import data.fetcher as Fetch

    from datetime import datetime, timezone
    from analysis.models import SignalCandidate, EvidenceItem
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat(timespec="seconds")
    candidate = SignalCandidate(
        signal_id="live-confirm", symbol="TSTUSDT", style="DAYTRADE",
        setup_code="PINVAL", setup_name="VIVA-PINVAL", strategy_fa="x",
        direction="LONG", score=8, status="CONFIRMED",
        entry_zone_bottom=99.9, entry_zone_top=100.0, planned_entry=99.95,
        sl=98.5, tp1=102.0, tp2=104.0, rr_tp1=2.0, rr_tp2=4.0,
        bias="BULLISH", trigger_timeframe="15m",
        evidence=[EvidenceItem("pin", "t", "d", True, 2)],
        confirmations=[], warnings=[], mandatory_gates={"rr": True},
        market={"turnover24h": 1e9, "spread_pct": 0.02, "tick_size": 0.01},
        metadata={"atr": 1.0, "public_code": "LIVE-1", "touched": True},
        created_at=now, confirmed_at=now)
    closed = pd.DataFrame({
        "timestamp": pd.date_range("2026-11-14 11:00:00", periods=3, freq="15min"),
        "open": [100.0] * 3, "high": [101.0] * 3, "low": [99.0] * 3,
        "close": [100.0] * 3, "volume": [1000.0] * 3,
    })
    live = pd.DataFrame({
        "timestamp": pd.date_range("2026-11-14 11:00:00", periods=4, freq="15min"),
        "open": [100.0] * 4, "high": [101.0] * 4, "low": [99.0] * 4,
        "close": [100.0, 100.1, 100.2, 100.3], "volume": [1000.0] * 4,
    })
    candidate.metadata["tool_entry_ts"] = "2026-11-14 10:00:00"
    candidate.metadata["tool_anchor_ts"] = "2026-11-14 10:00:00"
    monkeypatch.setattr(Fetch, "get_klines", lambda *a, **k: None)
    monkeypatch.setattr(M, "_bypass_trigger_frame", lambda c: live)
    rendered = {}
    def render(frame, cand, confirmed=False, **kwargs):
        rendered.update({"last_ts": str(frame["timestamp"].iloc[-1]),
                         "confirmed": confirmed,
                         "entry_ts": cand.metadata.get("tool_entry_ts"),
                         "anchor_ts": cand.metadata.get("tool_anchor_ts")})
        return b"PNG-LIVE"
    monkeypatch.setattr(M, "generate_chart", render)
    monkeypatch.setattr(M, "build_ladder", lambda *a, **k: {"targets": [102.0, 104.0]})
    monkeypatch.setattr(M, "_post_chart_then_text", lambda *a, **k: (101, 202))
    monkeypatch.setattr(M, "_setup_chain_get", lambda c: {})
    monkeypatch.setattr(M, "_setup_chain_set", lambda c, d: None)
    monkeypatch.setattr(M, "_public_code", lambda c: "LIVE-1")
    monkeypatch.setattr(M, "_chart_label", lambda **k: "label")
    monkeypatch.setattr(M, "_telegram_message_link", lambda *a: "")
    monkeypatch.setattr(M, "_sig_mirror", lambda *a, **k: None)
    monkeypatch.setattr(M, "tf_channel_publish_confirmed", lambda *a, **k: 0)
    monkeypatch.setattr(M, "_setup_announce_channel", lambda code: "")
    monkeypatch.setattr(M, "CHAT_ID_EXECUTION", "-100exec")

    assert M.send_confirmed(candidate, closed) is True
    expected = str(live["timestamp"].iloc[-1])
    assert rendered["last_ts"] == expected
    assert rendered["confirmed"] is True
    assert rendered["entry_ts"] == expected
    assert rendered["anchor_ts"] == expected
