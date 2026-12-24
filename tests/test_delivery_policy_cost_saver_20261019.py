"""Regression proof for the setup-scoped COST_SAVER_V1 delivery contract."""
from __future__ import annotations

import numpy as np
import pytest


def _candidate(setup: str = "PINVAL"):
    from analysis.models import SignalCandidate

    return SignalCandidate(
        signal_id=f"cost-{setup.lower()}", symbol="BTCUSDT", style="DAYTRADE",
        setup_code=setup, setup_name=setup, strategy_fa=setup,
        direction="LONG", score=9, status="WATCH",
        entry_zone_bottom=99.0, entry_zone_top=101.0,
        planned_entry=100.0, sl=95.0, tp1=105.0, tp2=112.5,
        rr_tp1=1.0, rr_tp2=2.5, bias="BULLISH",
        trigger_timeframe="15m",
        market={"asset_class": "CRYPTO", "venue": "BYBIT"},
        metadata={
            "market": "FUTURES", "engine": "SWING",
            "public_code": f"C-{setup}",
            "target_ladder": {
                "entry": 100.0, "original_sl": 95.0,
                "targets": [105.0, 108.0, 112.5],
                "weights": [60.0, 20.0, 20.0],
            },
        },
    )


def _event(source: str = "PINVAL", kind: str = "TP1") -> dict:
    return {
        "event": kind, "signal_id": "viva-cost-1", "source": source,
        "strategy_fa": source, "symbol": "BTCUSDT", "style": "DAYTRADE",
        "direction": "LONG", "trigger_timeframe": "15m",
        "public_code": "COST-1", "entry": 100.0, "sl": 95.0,
        "original_sl": 95.0, "stop": 95.0,
        "targets": [105.0, 108.0, 112.5], "weights": [60.0, 20.0, 20.0],
        "hit_index": 1, "target_count": 3, "target": 105.0,
        "leg_price_move_pct": 5.0, "leg_full_roi_pct": 50.0,
        "leg_margin_roi_pct": 30.0, "leg_profit_usd": 5.0,
        "realized_profit_usd": 5.0, "realized_margin_roi_pct": 30.0,
        "margin": 10.0, "leverage": 10,
        "confirmed_at": "2026-10-19T08:00:00+00:00",
        "event_at": "2026-10-19T09:00:00+00:00",
    }


def test_default_profile_is_targeted_and_spot_is_unchanged(monkeypatch):
    import bot.delivery_policy as P

    # Autouse fixtures deliberately validate legacy formatters. Removing the
    # variable here proves the actual production default rather than an opt-in.
    monkeypatch.delenv("VIVA_DELIVERY_PROFILE", raising=False)
    pin = _candidate("PINVAL")
    spot = _candidate("SPOTBREAK")
    unrelated = _candidate("LSR")

    assert P.delivery_profile() == P.COST_SAVER_PROFILE
    assert P.is_cost_saver_futures(pin) is True
    assert P.is_cost_saver_futures(spot) is False
    assert P.is_cost_saver_futures(unrelated) is False
    assert P.detailed_alerts_enabled(pin) is False
    assert P.initial_alert_chart_enabled(pin) is True
    assert P.stage_a_enabled(pin) is False
    assert P.policy_snapshot(pin)["stage_b"] is False
    assert P.lifecycle_hit_charts_enabled(pin) is False
    assert P.intermediate_results_enabled(pin) is False
    assert P.final_to_main_enabled(pin) is False
    assert P.journal_enabled(pin) is False
    assert P.public_separators_enabled(pin) is False
    assert P.setup_confirm_copy_enabled(pin) is True
    assert P.setup_status_edits_enabled(pin) is True
    # Spot and unknown setup families retain the exact former delivery matrix.
    for subject in (spot, unrelated):
        assert P.detailed_alerts_enabled(subject) is True
        assert P.initial_alert_chart_enabled(subject) is True
        assert P.stage_a_enabled(subject) is True
        assert P.lifecycle_hit_charts_enabled(subject) is True
        assert P.intermediate_results_enabled(subject) is True
        assert P.final_to_main_enabled(subject) is True
        assert P.journal_enabled(subject) is True
        assert P.public_separators_enabled(subject) is True
        assert P.setup_confirm_copy_enabled(subject) is False
        assert P.setup_status_edits_enabled(subject) is True


def test_explicit_journal_false_retires_destination_for_every_setup(monkeypatch):
    import bot.delivery_policy as P

    monkeypatch.setenv("VIVA_SEND_JOURNAL", "0")
    assert P.journal_enabled(_candidate("PINVAL")) is False
    assert P.journal_enabled(_candidate("SPOTBREAK")) is False
    assert P.journal_enabled(_candidate("LSR")) is False
    assert P.journal_enabled(None) is False


def test_legacy_profile_and_independent_override_are_reversible(monkeypatch):
    import bot.delivery_policy as P

    pin = _candidate("TECHCLASSIC")
    monkeypatch.setenv("VIVA_DELIVERY_PROFILE", "LEGACY_FULL")
    assert P.detailed_alerts_enabled(pin) is True
    assert P.lifecycle_hit_charts_enabled(pin) is True
    assert P.final_to_main_enabled(pin) is True
    assert P.setup_confirm_copy_enabled(pin) is False

    monkeypatch.setenv("VIVA_DELIVERY_PROFILE", "COST_SAVER_V1")
    monkeypatch.setenv("VIVA_RENDER_LIFECYCLE_HITS", "1")
    assert P.lifecycle_hit_charts_enabled(pin) is True
    assert P.intermediate_results_enabled(pin) is False


def test_initial_targeted_alert_skips_duplicate_detail_but_requires_chart(monkeypatch):
    import analysis.publication_freshness as freshness
    import bot.messages_v7 as M

    monkeypatch.setenv("VIVA_DELIVERY_PROFILE", "COST_SAVER_V1")
    # A stale operations override cannot violate the chart invariant.
    monkeypatch.setenv("VIVA_RENDER_INITIAL_ALERT_CHART", "0")
    candidate = _candidate("ALBROX")
    calls = []
    rendered = []
    monkeypatch.setattr(freshness, "initial_publication_freshness",
                        lambda *a, **k: (True, {}))
    monkeypatch.setattr(M, "_stamp_source_candle", lambda *a, **k: None)
    monkeypatch.setattr(M, "_publication_score_gate", lambda *a, **k: True)
    monkeypatch.setattr(
        M, "_stage_chart",
        lambda *a, **k: rendered.append((a, k)) or (b"png", "TG-ALERT"))
    monkeypatch.setattr(M, "build_educational_message",
                        lambda *a, **k: pytest.fail("detailed formatter ran"))
    monkeypatch.setattr(M, "send_signal_separator",
                        lambda *a, **k: pytest.fail("separator was sent"))
    monkeypatch.setattr(
        M, "_pro_slot_post",
        lambda *a, **k: calls.append(k) or 22)
    monkeypatch.setattr(M, "_setup_chain_get", lambda *a, **k: {})
    monkeypatch.setattr(M, "_setup_chain_set", lambda *a, **k: None)

    assert M.send_educational_setup(candidate, object()) is True
    assert len(rendered) == 1
    assert len(calls) == 1
    assert calls[0]["text_only"] is False
    assert calls[0]["chart"] is None  # file_id reuses the rendered artifact
    assert calls[0]["file_id"] == "TG-ALERT"
    assert "initial_watch_text_only" not in candidate.metadata
    assert "education_message_id" not in candidate.metadata


def test_initial_compact_never_falls_back_to_text_when_chart_is_missing(monkeypatch):
    import analysis.publication_freshness as freshness
    import bot.messages_v7 as M

    candidate = _candidate("TECHCLASSIC")
    monkeypatch.setenv("VIVA_DELIVERY_PROFILE", "COST_SAVER_V1")
    monkeypatch.setattr(freshness, "initial_publication_freshness",
                        lambda *a, **k: (True, {}))
    monkeypatch.setattr(M, "_stamp_source_candle", lambda *a, **k: None)
    monkeypatch.setattr(M, "_publication_score_gate", lambda *a, **k: True)
    monkeypatch.setattr(M, "_stage_chart", lambda *a, **k: (None, ""))
    monkeypatch.setattr(
        M, "_pro_slot_post",
        lambda *a, **k: pytest.fail("text-only compact fallback attempted"))
    assert M.send_educational_setup(candidate, object()) is False


def test_stage_a_and_tech_preview_stop_before_render_or_fetch(monkeypatch):
    import bot.messages_v7 as M

    monkeypatch.setenv("VIVA_DELIVERY_PROFILE", "COST_SAVER_V1")
    candidate = _candidate("TLBREAK")
    monkeypatch.setattr(M, "_publication_score_gate",
                        lambda *a, **k: pytest.fail("score/fetch path entered"))
    monkeypatch.setattr(M, "_stage_chart",
                        lambda *a, **k: pytest.fail("Stage A rendered"))
    assert M.send_stage_a_watch(candidate, 100.0, 0.5, 0.2) is False
    assert candidate.metadata["stage_a_internal_seen"] is True
    assert M.send_approaching(candidate, 100.0, 0.5) is False
    assert M.send_stage_b_ready(candidate, object(), 100.0, 0.1) is False
    assert "stage_b_sent" not in candidate.metadata
    # This function is TECHCLASSIC-only; its gate is before the get_klines import.
    assert M.send_technoclassic_preview({"symbol": "BTCUSDT"}) is False


def test_tp_and_stop_are_one_text_only_main_receipt(monkeypatch):
    import bot.messages_v7 as M

    monkeypatch.setenv("VIVA_DELIVERY_PROFILE", "COST_SAVER_V1")
    monkeypatch.setattr(M, "_ladder_reply_id", lambda *a, **k: 41)
    calls = []
    monkeypatch.setattr(
        M, "_post_stage_text_only",
        lambda sid, stage, role, text, target, **kw:
        calls.append((sid, stage, role, target, text)) or 77)
    monkeypatch.setattr(M, "_event_chart_candidate",
                        lambda *a, **k: pytest.fail("hit chart candidate built"))
    monkeypatch.setattr(M, "_lifecycle_chart_frame",
                        lambda *a, **k: pytest.fail("hit tape fetched"))
    marks = []
    monkeypatch.setattr(
        M, "tf_channel_mark_hit",
        lambda *a, **k: marks.append((a, k)) or True)

    for kind in ("TP1", "STOP"):
        event = _event("PINVAL", kind)
        assert M.send_ladder_event(event) == 77
    assert [(item[1], item[2]) for item in calls] == [
        ("tp1", "execution"), ("stop", "execution")]
    assert [entry[0][1] for entry in marks] == ["tp1", "stop"]
    assert all(entry[0][3] == 77 for entry in marks)


def test_setup_confirmation_copies_photo_but_keeps_legacy_formatter(monkeypatch):
    import bot.messages_v7 as M

    monkeypatch.setenv("VIVA_DELIVERY_PROFILE", "COST_SAVER_V1")
    candidate = _candidate("PINVAL")
    captured = {}
    formatter_calls = []
    monkeypatch.setattr(M, "_publication_score_gate", lambda *a, **k: True)
    monkeypatch.setattr(M, "_candidate_announce_channel", lambda *a, **k: "-200")
    monkeypatch.setattr(M, "_setup_announce_channel", lambda *a, **k: "-200")
    monkeypatch.setattr(M, "_stage_file_id", lambda *a, **k: "TG-FILE")
    monkeypatch.setattr(
        M, "_tf_channel_text",
        lambda owner, result: formatter_calls.append((owner.setup_code, result))
        or "LEGACY SETUP CONFIRMED CARD")
    monkeypatch.setattr(M, "_chain_by_code_get", lambda *a, **k: {})
    monkeypatch.setattr(M, "_setup_chain_set_by_code", lambda *a, **k: None)

    def post(owner, stage, role, chart, text, target, **kwargs):
        captured.update({"stage": stage, "role": role, "text": text,
                         "target": target, **kwargs})
        return 501, 502

    monkeypatch.setattr(M, "_post_stage_chart_then_text", post)
    assert M.tf_channel_publish_confirmed(
        candidate, file_id="TG-FILE", source_chat="-100",
        source_photo_mid=301, source_text_mid=302) == 502
    assert formatter_calls and formatter_calls[0][0] == "PINVAL"
    assert captured["text"] == "LEGACY SETUP CONFIRMED CARD"
    assert captured["copy_from_chat"] == "-100"
    assert captured["copy_from_message_id"] == 301
    # Main text supplies only the link identity; it is never copied as content.
    assert captured["copy_from_text_message_id"] == 0


def test_confirmation_destination_copies_photo_and_sends_setup_text(monkeypatch):
    import bot.messages_v7 as M
    import bot.stage_artifacts as artifacts
    import database.publication_state as state
    from database.publication_state import PublicationClaim

    monkeypatch.setenv("VIVA_DELIVERY_PROFILE", "COST_SAVER_V1")
    claim = PublicationClaim(
        "ACQUIRED", "semantic", "confirmation", "announce", "-200",
        "viva-copy-1", "viva-copy-1", token="owner", state="RESERVED")
    monkeypatch.setattr(state, "claim_publication", lambda *a, **k: claim)
    monkeypatch.setattr(state, "mark_sending", lambda *a, **k: True)
    monkeypatch.setattr(state, "record_partial", lambda *a, **k: True)
    monkeypatch.setattr(state, "commit_publication", lambda *a, **k: True)
    monkeypatch.setattr(state, "mark_retryable", lambda *a, **k: True)
    monkeypatch.setattr(state, "mark_uncertain", lambda *a, **k: True)
    monkeypatch.setattr(artifacts, "get_delivery", lambda *a, **k: None)
    monkeypatch.setattr(artifacts, "record_delivery", lambda *a, **k: None)
    copies = []
    monkeypatch.setattr(
        M, "_copy_photo_message",
        lambda src_chat, src_mid, dst, **kw:
        copies.append(("photo", src_chat, src_mid, dst, kw.get("label"))) or 501)
    monkeypatch.setattr(
        M, "_copy_telegram_message",
        lambda *a, **k: pytest.fail("Main Confirmed text was copied"))
    monkeypatch.setattr(M, "_send_photo_file_id",
                        lambda *a, **k: pytest.fail("sendPhoto file_id path used"))
    monkeypatch.setattr(M, "send_photo",
                        lambda *a, **k: pytest.fail("PNG upload path used"))
    sent_text = []
    monkeypatch.setattr(
        M, "send_message",
        lambda text, dst, **kw: sent_text.append((text, dst)) or 502)

    assert M._post_stage_chart_then_text(
        "viva-copy-1", "confirmation", "announce", None,
        "LEGACY SETUP CONFIRMED CARD", "-200",
        file_id="TG-FILE", copy_from_chat="-100",
        copy_from_message_id=301, copy_from_text_message_id=0,
    ) == (501, 502)
    assert copies == [("photo", "-100", 301, "-200", "")]
    assert sent_text == [("LEGACY SETUP CONFIRMED CARD", "-200")]


def test_outbox_requires_main_only_for_targeted_tp(monkeypatch):
    import bot.publication_outbox as outbox
    import main as app

    monkeypatch.setenv("VIVA_DELIVERY_PROFILE", "COST_SAVER_V1")
    acknowledgements = []
    monkeypatch.setattr(outbox, "enqueue", lambda events: list(events))
    monkeypatch.setattr(outbox, "event_id",
                        lambda event: event["signal_id"] + ":" + event["event"])
    monkeypatch.setattr(outbox, "is_durable_event", lambda event: True)
    monkeypatch.setattr(outbox, "acknowledge",
                        lambda event: acknowledgements.append(event["signal_id"]))
    monkeypatch.setattr(outbox, "fail",
                        lambda *a, **k: pytest.fail("outbox was failed"))
    calls = []
    monkeypatch.setattr(app, "send_ladder_event",
                        lambda event: calls.append(("main", event["source"])) or 31)
    monkeypatch.setattr(app, "send_tp1_event",
                        lambda event: pytest.fail("results TP mirror was required"))
    monkeypatch.setattr(app, "record_telegram_event", lambda *a, **k: 31)
    monkeypatch.setattr(app, "set_last_tp_message_id", lambda *a, **k: None)
    monkeypatch.setattr(app, "set_first_tp_message_id", lambda *a, **k: None)
    monkeypatch.setattr(app, "attach_results_link",
                        lambda *a, **k: pytest.fail("results link was attached"))

    event = _event("ALBROX", "TP1")
    assert app._publish_trade_events([event]) == 1
    assert calls == [("main", "ALBROX")]
    assert acknowledgements == ["viva-cost-1"]


def test_outbox_requires_results_only_for_targeted_final_but_spot_is_legacy(monkeypatch):
    import bot.publication_outbox as outbox
    import main as app

    monkeypatch.setenv("VIVA_DELIVERY_PROFILE", "COST_SAVER_V1")
    acknowledgements = []
    monkeypatch.setattr(outbox, "enqueue", lambda events: list(events))
    monkeypatch.setattr(outbox, "event_id",
                        lambda event: event["signal_id"] + ":" + event["event"])
    monkeypatch.setattr(outbox, "is_durable_event", lambda event: True)
    monkeypatch.setattr(outbox, "acknowledge",
                        lambda event: acknowledgements.append(event["signal_id"]))
    monkeypatch.setattr(outbox, "fail",
                        lambda *a, **k: pytest.fail("outbox was failed"))
    calls = []
    monkeypatch.setattr(app, "send_trade_close_event",
                        lambda event: calls.append(("main", event["source"])) or 10)
    monkeypatch.setattr(app, "send_trade_result",
                        lambda event: calls.append(("results", event["source"])) or 20)
    monkeypatch.setattr(app, "attach_results_link",
                        lambda a, b: calls.append(("link", a, b)))

    futures_final = _event("TECHCLASSIC", "CLOSED")
    futures_final.update({"signal_id": "viva-final-futures", "result": "WIN"})
    assert app._publish_trade_events([futures_final]) == 1
    assert calls == [("results", "TECHCLASSIC")]

    calls.clear()
    spot_final = _event("SPOTBREAK", "CLOSED")
    spot_final.update({"signal_id": "viva-final-spot", "result": "WIN"})
    assert app._publish_trade_events([spot_final]) == 1
    assert calls == [
        ("main", "SPOTBREAK"), ("results", "SPOTBREAK"), ("link", 10, 20)]
    assert acknowledgements == ["viva-final-futures", "viva-final-spot"]


def test_small_logo_uses_at4x_one_lanczos_and_white_composite(monkeypatch, tmp_path):
    from PIL import Image, ImageDraw
    import bot.messages_v7 as M

    # Transparent pixels intentionally contain black RGB, reproducing the
    # production @4x fringe. A gold ring exercises outer and inner alpha edges.
    image = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((20, 20, 492, 492), fill=(55, 44, 22, 72))
    draw.ellipse((28, 28, 484, 484), fill=(221, 177, 74, 255))
    draw.ellipse((142, 142, 370, 370), fill=(55, 44, 22, 72))
    draw.ellipse((152, 152, 360, 360), fill=(0, 0, 0, 0))
    at4x = tmp_path / "logo@4x.png"
    image.save(at4x)
    # A red master proves that the setup path cannot silently select it again.
    master = tmp_path / "master.png"
    Image.new("RGBA", (512, 512), (255, 0, 0, 255)).save(master)
    monkeypatch.setattr(M, "CHART_LOGO_PATH", str(at4x))
    monkeypatch.setattr(M, "CHART_LOGO_MASTER_PATH", str(master))
    M._setup_logo_image.cache_clear()
    mark = M._setup_logo_image(60)
    try:
        assert mark.shape[0] == 60
        assert mark.ndim == 3 and mark.shape[2] == 3  # opaque RGB before Agg
        assert mark.dtype == np.uint8
        source = Image.open(at4x).convert("RGBA")
        source = source.crop(source.getchannel("A").getbbox())
        width = round(source.width * 60 / source.height)
        resized = source.resize((width, 60), Image.Resampling.LANCZOS)
        white = Image.new("RGBA", resized.size, (255, 255, 255, 255))
        white.alpha_composite(resized)
        expected = np.asarray(white.convert("RGB"), dtype=np.uint8)
        # Exact required order: @4x -> ONE LANCZOS -> white -> RGB. The red
        # master, padding canvas and any post-composite resize would differ.
        assert np.array_equal(mark, expected)
    finally:
        M._setup_logo_image.cache_clear()
