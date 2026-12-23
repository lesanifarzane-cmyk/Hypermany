"""Owner correction: setup-confirmed cards keep live lifecycle links.

Every number in the three setup-specific confirmed channels is ASCII.  TP and
stop prices link to their exact hit/stop receipts, and FINAL exposes both its
chart and its text under the same immutable id in the win-rate channel.
"""
from __future__ import annotations

from types import SimpleNamespace


def _candidate():
    from analysis.models import SignalCandidate

    return SignalCandidate(
        signal_id="setup-links-1", symbol="BTCUSDT", style="DAYTRADE",
        setup_code="PINVAL", setup_name="PINVAL", strategy_fa="PINVAL",
        direction="LONG", score=9, status="CONFIRMED",
        entry_zone_bottom=99.0, entry_zone_top=101.0,
        planned_entry=100.0, sl=95.0, tp1=105.0, tp2=112.5,
        rr_tp1=1.0, rr_tp2=2.5, bias="BULLISH",
        trigger_timeframe="1h",
        market={"asset_class": "CRYPTO", "venue": "BYBIT"},
        metadata={
            "market": "FUTURES", "engine": "SWING",
            "public_code": "VIVA-PINVAL-K123456",
            "target_ladder": {
                "entry": 100.0, "original_sl": 95.0,
                "targets": [105.0, 108.0, 112.5],
                "weights": [60.0, 20.0, 20.0],
            },
        },
    )


def test_setup_confirmed_card_uses_only_english_digits(monkeypatch):
    import bot.messages_v7 as messages

    text = messages._tf_channel_text(
        _candidate(), "🔗 آخرین نتیجه: <i>در انتظار نتیجه</i>")
    assert not any(ch in text for ch in "۰۱۲۳۴۵۶۷۸۹")
    assert "1 ساعته" in text
    assert "هدف 1: <b>105" in text
    assert "هدف 2: <b>108" in text
    assert "هدف 3: <b>112.5" in text
    assert "استاپ: <b>95" in text
    assert "VIVA-PINVAL-K123456" in text


def test_ascii_tp_and_stop_numbers_link_to_their_exact_receipts():
    import bot.messages_v7 as messages

    card = messages._tf_channel_text(
        _candidate(), "🔗 آخرین نتیجه: <i>در انتظار نتیجه</i>")
    tp = messages._tf_channel_apply_mark(
        card, "tp1", "https://t.me/c/100/501")
    assert "• ✅ هدف 1:" in tp
    assert '<a href="https://t.me/c/100/501"><b>105</b></a>' in tp

    stopped = messages._tf_channel_apply_mark(
        tp, "stop", "https://t.me/c/100/509")
    assert "🛑 استاپ:" in stopped
    assert '<a href="https://t.me/c/100/509"><b>95</b></a>' in stopped


def test_profiles_and_stale_switch_never_disable_setup_status_links(monkeypatch):
    import bot.delivery_policy as policy

    for profile in ("COST_SAVER_V1", "LEGACY_FULL"):
        monkeypatch.setenv("VIVA_DELIVERY_PROFILE", profile)
        monkeypatch.setenv("VIVA_EDIT_SETUP_STATUS", "0")
        assert policy.setup_status_edits_enabled(_candidate()) is True


def test_final_section_links_chart_and_message_with_same_unique_id(monkeypatch):
    import bot.messages_v7 as messages

    code = "VIVA-PINVAL-K123456"
    chain = {
        "tfc_chat": "-100900",
        "tfc_mid": 41,
        "tfc_text": messages._tf_channel_text(
            _candidate(), "🔗 آخرین نتیجه: <i>در انتظار نتیجه</i>"),
    }
    edited = {}
    monkeypatch.setattr(messages, "_chain_by_code_get",
                        lambda value: dict(chain))
    monkeypatch.setattr(
        messages, "_tf_channel_edit",
        lambda chat, mid, text: edited.update(
            {"chat": chat, "mid": mid, "text": text}) or True)
    monkeypatch.setattr(messages, "_setup_chain_set_by_code",
                        lambda *a, **k: None)

    assert messages.tf_channel_mark_hit(
        code, "final", "-100777", 701, "نتیجه نهایی WIN",
        results_photo_mid=700)
    text = edited["text"]
    assert "🔗 نتیجه نهایی:" in text
    assert "https://t.me/c/777/700" in text
    assert "https://t.me/c/777/701" in text
    # One id on the original confirmed card plus the same id on both FINAL links.
    assert text.count(code) == 3
    assert "چارت نهایی" in text and "پیام نتیجه" in text
    assert not any(ch in text for ch in "۰۱۲۳۴۵۶۷۸۹")


def test_winrate_final_sender_passes_both_photo_and_text_receipts(monkeypatch):
    import bot.messages_v7 as messages

    event = {
        "event": "CLOSED", "result": "WIN", "published_lifecycle": True,
        "signal_id": "setup-links-1", "public_code": "VIVA-PINVAL-K123456",
        "source": "PINVAL", "strategy_fa": "PINVAL", "symbol": "BTCUSDT",
        "trigger_timeframe": "1h", "style": "DAYTRADE", "direction": "LONG",
        "entry": 100.0, "original_sl": 95.0, "sl": 95.0,
        "live_price": 112.5, "targets": [105.0, 108.0, 112.5],
        "hit_index": 3, "profit_usd": 12.0, "pnl": 12.5,
        "margin_roi_pct": 30.0,
    }
    owner = SimpleNamespace(metadata={})
    marked = []
    monkeypatch.setattr(messages, "_published_lifecycle_event",
                        lambda value: True)
    monkeypatch.setattr(messages, "_final_stage_artifact",
                        lambda value: (owner, b"png", ""))
    monkeypatch.setattr(messages, "_final_lifecycle_anchor", lambda value: 55)
    monkeypatch.setattr(messages, "_post_stage_chart_then_text",
                        lambda *a, **k: (900, 901))
    monkeypatch.setattr(messages, "public_separators_enabled",
                        lambda value: False)
    monkeypatch.setattr(messages, "setup_status_edits_enabled",
                        lambda value: True)
    monkeypatch.setattr(messages, "tf_channel_mark_hit",
                        lambda *a, **k: marked.append((a, k)) or True)
    monkeypatch.setattr(messages, "CHAT_ID_RESULTS", "-100777")

    assert messages.send_trade_result(event) == 901
    assert len(marked) == 1
    args, kwargs = marked[0]
    assert args[:4] == ("VIVA-PINVAL-K123456", "final", "-100777", 901)
    assert kwargs["results_photo_mid"] == 900
