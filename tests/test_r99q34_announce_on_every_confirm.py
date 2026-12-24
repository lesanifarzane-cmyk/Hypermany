"""R99q34 — «هنوز در کانال های مجزا هیچ پیام تاییدی نمیاد .. درحالیکه ۶ تایید داشتیم».

Every confirmation now owns an immutable stage chart and reaches its main,
journal and setup-only destinations by reusing one Telegram file identity.
Text-only confirmation fallbacks are intentionally forbidden.
"""
import matplotlib
matplotlib.use("Agg")

import pytest


def _cand():
    from analysis.models import SignalCandidate
    return SignalCandidate(
        signal_id="r99q34", symbol="ZECUSDT", style="x", setup_code="PINVAL",
        setup_name="PINVAL", strategy_fa="f", direction="LONG", score=9,
        status="WATCH", entry_zone_bottom=1148.0, entry_zone_top=1152.0,
        # Horizon-coherent 4h plan: this file tests destination fan-out, not
        # the independent far-stop/target quality veto.
        planned_entry=1150.0, sl=1120.0, tp1=1175.0, tp2=1225.0,
        rr_tp1=0.8333333333, rr_tp2=2.5, bias="LONG", trigger_timeframe="4h",
        market={"asset_class": "CRYPTO", "venue": "BYBIT"},
        metadata={"market": "FUTURES", "engine": "SWING",
                  "public_code": "Z1", "stage_b_sent": True,
                  "stage_b_text_mid": 77,
                  "target_ladder": {
                      "entry": 1150.0, "original_sl": 1120.0,
                      "targets": [1175.0, 1200.0, 1225.0],
                      "weights": [60.0, 20.0, 20.0],
                      "final_reward_r": 2.5, "trigger_tf": "4h",
                      "plan_schema": "CANONICAL_3X_60_20_20_MIN_2_5R_V2",
                  }},
    )


def test_stage_b_confirmation_still_announces_with_same_artifact(monkeypatch):
    import bot.messages_v7 as M
    calls = []
    monkeypatch.setattr(M, "CHAT_ID_VIVA_SIGNALS", "")
    monkeypatch.setattr(M, "CHAT_ID_SWING_SHORT", "-1001")
    monkeypatch.setattr(M, "_stage_file_id",
                        lambda sid, stage: "CONFIRM-FILE" if stage == "confirmation" else "")
    monkeypatch.setattr(M, "_confirmed_chart_caption", lambda c: "confirmed")
    monkeypatch.setattr(M, "_setup_chain_get", lambda c: {"ready": 77})
    monkeypatch.setattr(M, "_setup_chain_set", lambda *a, **k: None)
    monkeypatch.setattr(
        M, "_post_stage_chart_then_text",
        lambda owner, stage, role, chart, text, target, **kw: (501, 502))
    monkeypatch.setattr(M, "tf_channel_publish_confirmed",
                        lambda c, chart=None, **kw:
                        calls.append((c.signal_id, chart, kw.get("file_id"))) or 4242)
    cand = _cand()
    assert M.send_confirmed(cand, None) is True
    assert calls == [("r99q34", None, "CONFIRM-FILE")]


def test_confirmation_without_immutable_chart_fails_closed(monkeypatch):
    import bot.messages_v7 as M
    calls = []
    monkeypatch.setattr(M, "_stage_file_id", lambda *a, **k: "")
    monkeypatch.setattr(M, "_stage_record", lambda *a, **k: {})
    monkeypatch.setattr(M, "_bypass_trigger_frame", lambda c: None)
    monkeypatch.setattr(M, "tf_channel_publish_confirmed",
                        lambda *a, **k: calls.append(1) or 4242)
    cand = _cand()
    cand.metadata.pop("stage_b_sent", None)
    assert M.send_confirmed(cand, None) is False
    assert calls == []


def test_announce_publisher_never_retries_text_only(monkeypatch):
    import bot.messages_v7 as M
    seen = []

    def _post(owner, stage, role, chart, text, chat, **kw):
        seen.append((chart, kw.get("file_id")))
        return 0, 0

    monkeypatch.setattr(M, "_post_stage_chart_then_text", _post)
    monkeypatch.setattr(M, "_tf_channel_text", lambda c, line: "card")
    monkeypatch.setattr(M, "_chain_by_code_get", lambda code: {})
    monkeypatch.setattr(M, "_setup_chain_set_by_code", lambda code, d: None)
    monkeypatch.setattr(M, "_telegram_message_link", lambda *a: "")
    monkeypatch.setattr(M, "_public_code", lambda c: "Z1")
    monkeypatch.setattr(M, "CHAT_ID_SWING_SHORT", "-1001")
    mid = M.tf_channel_publish_confirmed(_cand(), chart=b"png")
    assert mid == 0
    assert seen == [(b"png", "")]


def test_routing_still_returns_the_right_board(monkeypatch):
    import bot.messages_v7 as M
    monkeypatch.setattr(M, "CHAT_ID_SWING_SHORT", "-1001")
    monkeypatch.setattr(M, "CHAT_ID_SWING_MID", "-1002")
    monkeypatch.setattr(M, "CHAT_ID_SWING_LONG", "-1003")
    assert M._setup_announce_channel("PINVAL") == "-1001"
    assert M._setup_announce_channel("PINWALLQ") == "-1001"
    for code in ("ALBROX", "TLBREAK"):
        assert M._setup_announce_channel(code) == "-1002"
    assert M._setup_announce_channel("TECHCLASSIC") == "-1003"
    assert M._setup_announce_channel("SPOTBREAK") == ""


# ── the card's OWN lexicon must tick (R99q34b) ───────────────────────────
def _real_card():
    """A REAL card from the real builder — not a hand-typed string."""
    import bot.messages_v7 as M
    from analysis.models import SignalCandidate
    c = SignalCandidate(
        signal_id="tick1", symbol="WLDUSDT", style="x", setup_code="PINVAL",
        setup_name="PINVAL", strategy_fa="f", direction="LONG", score=9,
        status="CONFIRMED", entry_zone_bottom=107.5, entry_zone_top=107.5,
        planned_entry=107.5, sl=96.75, tp1=110.0, tp2=112.0, rr_tp1=1.0,
        rr_tp2=2.0, bias="LONG", trigger_timeframe="4h",
        market={"asset_class": "CRYPTO", "venue": "BYBIT"},
        metadata={"market": "FUTURES", "engine": "SWING", "public_code": "WLD-1",
                  "target_ladder": {"targets": [110.0, 112.6, 115.0]}})
    return M._tf_channel_text(c, "🔗 آخرین نتیجه: <i>در انتظار نتیجه</i>")


def test_the_real_card_uses_persian_labels_and_english_digits():
    card = _real_card()
    assert "• هدف 1: <b>" in card          # what the ticker must understand


def test_ticking_a_real_card_hits_the_right_row():
    import bot.messages_v7 as M
    card = _real_card()
    ticked = M._tf_channel_apply_mark(card, "tp2", "https://t.me/x/2")
    assert "• ✅ هدف 2: <a href=\"https://t.me/x/2\"><b>" in ticked
    assert "• ✅ هدف 1:" not in ticked        # only TP2 ticked
    assert "• هدف 1: <b>" in ticked           # TP1 untouched
    # idempotent: a second hit never double-ticks
    assert M._tf_channel_apply_mark(ticked, "tp2", "https://t.me/x/2") == ticked


def test_ticking_the_stop_of_a_real_card():
    import bot.messages_v7 as M
    card = _real_card()
    ticked = M._tf_channel_apply_mark(card, "stop", "https://t.me/x/9")
    assert "🛑 استاپ: <a href=\"https://t.me/x/9\"><b>" in ticked
    assert M._tf_channel_apply_mark(ticked, "stop", "https://t.me/x/9") == ticked


def test_the_old_latin_lexicon_still_ticks():
    import bot.messages_v7 as M
    old = "🎯 اهداف\n• TP1: <b>1.17</b> · 2%\n"
    out = M._tf_channel_apply_mark(old, "tp1", "https://t.me/x/1")
    assert "• ✅ TP1: <a href=\"https://t.me/x/1\"><b>1.17</b></a>" in out
