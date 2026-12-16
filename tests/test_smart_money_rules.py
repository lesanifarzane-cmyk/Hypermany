"""Owner rules 2026-12-15: tiers on messages, no confidence labels, SPOT label,
3-wallet same-direction gate, gold report content."""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from smart_money.classifier import classify_fill
from smart_money.formatting import format_event
from smart_money.models import EventOrigin, PositionState
from smart_money.tiers import (DIAMOND, GOLD, SILVER, WalletPosition, gold_report_rows,
                               make_signal_gate, wallet_tier)
from tests.test_smart_money_radar import fill


def test_message_shows_tier_and_no_confidence_words():
    outcome = classify_fill(
        fill(fill_id="rule-open", start="0", size="1", side="B", time_ms=7),
        None, origin=EventOrigin.POLL)
    text = format_event(outcome.event, outcome.next_state,
                        metrics={"win_rate_90d": 0.70}, wallet_rank=3)
    assert "GOLD" in text
    assert "وین ریت 70.0%" in text
    assert "اطمینان" not in text
    assert "کم‌اطمینان" not in text


def test_message_without_tier_is_labelled_unranked_not_low_confidence():
    outcome = classify_fill(
        fill(fill_id="rule-none", start="0", size="1", side="B", time_ms=8),
        None, origin=EventOrigin.POLL)
    text = format_event(outcome.event, outcome.next_state, metrics={"win_rate_90d": 0.4})
    assert "بدون سطح" in text
    assert "کم‌اطمینان" not in text


def test_tier_boundaries_follow_owner_rule():
    assert wallet_tier({"win_rate_90d": 0.80}) == DIAMOND
    assert wallet_tier({"win_rate_90d": 0.66}) == GOLD
    assert wallet_tier({"win_rate_90d": 0.60}) == SILVER
    assert wallet_tier({"win_rate_90d": 0.54}) is None


class _Store:
    def __init__(self, positions):
        self._positions = positions

    def list_positions(self, wallet=None, *, open_only=False):
        return list(self._positions)


def _pos(wallet, asset, size):
    return PositionState(wallet=wallet, asset=asset, signed_size=Decimal(size),
                         entry_price=Decimal("1"))


def _event(asset, new_size):
    return SimpleNamespace(asset=asset, new_size=Decimal(new_size))


def test_gate_needs_three_distinct_same_direction_wallets():
    store = _Store([_pos("a", "SOL", "1"), _pos("b", "SOL", "2"),
                    _pos("c", "SOL", "-1")])
    gate = make_signal_gate(store)
    assert gate(_event("SOL", "1")) is False          # only 2 long
    store = _Store([_pos("a", "SOL", "1"), _pos("b", "SOL", "2"),
                    _pos("c", "SOL", "3"), _pos("c", "SOL", "3")])
    assert make_signal_gate(store)(_event("SOL", "1")) is True  # duplicate wallet counted once -> 3 distinct


def test_gate_ignores_other_assets_and_opposite_side():
    store = _Store([_pos("a", "SOL", "1"), _pos("b", "SOL", "1"),
                    _pos("c", "BTC", "1"), _pos("d", "SOL", "-1")])
    assert make_signal_gate(store)(_event("SOL", "1")) is False


def test_gate_ignores_spot_by_default():
    spot_positions = [
        PositionState(wallet=w, asset="PURR", market="SPOT",
                      signed_size=Decimal("10"), entry_price=Decimal("0.5"))
        for w in ("a", "b", "c")
    ]
    spot_ev = SimpleNamespace(asset="PURR", market="SPOT", new_size=Decimal("10"))
    assert make_signal_gate(_Store(spot_positions))(spot_ev) is False


def test_gold_report_counts_long_short_out_of_total_gold_with_spot_label():
    tracked = {"a": GOLD, "b": DIAMOND, "c": SILVER}
    rows = gold_report_rows([
        WalletPosition("a", "[SPOT] PURR", "LONG", GOLD, 1.0, 0),
        WalletPosition("b", "[SPOT] PURR", "SHORT", DIAMOND, 1.0, 0),
        WalletPosition("c", "[SPOT] PURR", "LONG", SILVER, 1.0, 0),
    ], tracked)
    assert rows == [{"symbol": "[SPOT] PURR", "long": 1, "short": 1, "total_gold_wallets": 2}]
