"""Contract tests for exact final-result Telegram linking."""
from unittest.mock import patch

from bot.messages_v7 import _final_lifecycle_anchor


def test_initial_stop_loss_result_links_directly_to_confirmed():
    """Owner contract: FINAL → Confirmed for LOSS, never FINAL → Stop."""
    event = {"signal_id": "position-old", "result": "LOSS",
             "hit_index": 0, "pro_message_id": 901}
    with patch("bot.messages_v7._exact_event_message_id",
               side_effect=lambda sid, key, fallback=0:
               901 if key == "CONFIRMED" else (777 if key == "STOP" else 0)) as lookup:
        assert _final_lifecycle_anchor(event) == 901
    lookup.assert_called_once_with("position-old", "CONFIRMED", 901)


def test_protected_exit_after_tp2_still_links_directly_to_confirmed():
    """Owner contract: FINAL → Confirmed for WIN, never FINAL → latest TP."""
    event = {"signal_id": "position-10pm", "result": "WIN",
             "hit_index": 2, "pro_message_id": 999}
    with patch("bot.messages_v7._exact_event_message_id",
               side_effect=lambda sid, key, fallback=0:
               999 if key == "CONFIRMED" else (444 if key == "TP2" else 0)) as lookup:
        assert _final_lifecycle_anchor(event) == 999
    lookup.assert_called_once_with("position-10pm", "CONFIRMED", 999)


def test_full_ladder_win_uses_exact_confirmed_receipt_with_legacy_fallback():
    event = {"signal_id": "position-a", "result": "WIN",
             "hit_index": 3, "pro_message_id": 100}
    with patch("bot.messages_v7._exact_event_message_id", return_value=505) as lookup:
        assert _final_lifecycle_anchor(event) == 505
    lookup.assert_called_once_with("position-a", "CONFIRMED", 100)
