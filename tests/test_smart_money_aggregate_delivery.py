from __future__ import annotations

from decimal import Decimal

from smart_money.models import (
    EventOrigin, EventType, PositionEvent, PositionState, TradeStyle,
)
from smart_money.selection import TIER_A_ALT_CORE
from smart_money.telegram import OutboxWorker


class _Store:
    def __init__(self, events, *, selection_tier=TIER_A_ALT_CORE, win_rate=0.72):
        self._events = list(events)
        self.selection_tier = selection_tier
        self.win_rate = win_rate
        self.marked = []
        self.retried = []
        self.chart_reservations = []

    def claim_next_delivery(self, *, now_ms=None):
        if not self._events:
            return None
        return self._events.pop(0), {"delivery_attempts": 1}

    def get_position(self, wallet, asset):
        return PositionState(
            wallet=wallet, asset=asset, market="PERP",
            signed_size=Decimal("1"), entry_price=Decimal("100"),
            mark_price=Decimal("101"), opened_at_ms=1_700_000_000_000,
            position_id="pos-1")

    def parent_message_id(self, event):
        return 0

    def get_wallet(self, wallet):
        return {"selection_tier": self.selection_tier,
                "metrics": {"win_rate_90d": self.win_rate, "exact_entry": False}}

    def reserve_chart_slot(self, asset, window_start_ms, *, maximum=2):
        self.chart_reservations.append((asset, window_start_ms, maximum))
        return True

    def mark_aggregate_only_event(self, event_id, *, detail=""):
        self.marked.append((event_id, detail))

    def mark_delivery_retry(self, event_id, **kwargs):
        self.retried.append((event_id, kwargs))


def _event(event_id="event-open", base_type=EventType.OPEN):
    return PositionEvent(
        event_id=event_id, event_type=base_type,
        base_event_type=base_type, origin=EventOrigin.LIVE,
        wallet="0x" + "a" * 40, asset="BTC", market="PERP",
        direction="LONG", style=TradeStyle.SWING,
        event_time_ms=1_700_000_000_100, source_fill_id=f"fill-{event_id}",
        position_id="pos-1", previous_position_id="", parent_event_id="",
        previous_size=Decimal("0"), new_size=Decimal("1"),
        entry_price=Decimal("100"), event_price=Decimal("100"),
        notional_usd=Decimal("100"), leverage=Decimal("2"),
        closed_pnl=Decimal("0"), fee=Decimal("0"), recovered=False, details={})


class _Main:
    def __init__(self):
        self.sent = []
    def send(self, text, **kwargs):
        self.sent.append(text)
        return 1


class _Details:
    def __init__(self):
        self.sent = []
    def send_chart(self, chart, caption):
        self.sent.append((chart, caption))
        return 2


def test_aggregate_only_default_suppresses_text_and_per_wallet_charts():
    store = _Store([_event()])
    main, details = _Main(), _Details()
    worker = OutboxWorker(
        store, main, details=details, aggregate_only=True,
        signal_gate=lambda event: True,
        symbol_resolver=lambda _asset: "BTC_USDT",
        candle_fetcher=lambda symbol, *, end_ms: [{"t": 1.0, "o": 100, "h": 102, "l": 99, "c": 101}],
        chart_renderer=lambda candles, **kwargs: b"tier-png")
    assert worker.deliver_once(now_ms=1_700_000_000_200)
    assert main.sent == []
    assert details.sent == []  # per_wallet_charts defaults to False
    assert store.marked == [("event-open", "PER_EVENT_TEXT_SUPPRESSED")]


def test_aggregate_only_opt_in_per_wallet_chart_uses_real_tier_constant_and_isolated_budget():
    store = _Store([_event()], selection_tier="A_ALT_CORE")  # real DB value
    main, details = _Main(), _Details()
    rendered = []
    worker = OutboxWorker(
        store, main, details=details, aggregate_only=True, per_wallet_charts=True,
        signal_gate=lambda event: True,
        symbol_resolver=lambda _asset: "BTC_USDT",
        candle_fetcher=lambda symbol, *, end_ms: [{"t": 1.0, "o": 100, "h": 102, "l": 99, "c": 101}],
        chart_renderer=lambda candles, **kwargs: rendered.append(kwargs) or b"tier-png")
    assert worker.deliver_once(now_ms=1_700_000_000_200)
    assert main.sent == []
    assert len(details.sent) == 1
    assert details.sent[0][0] == b"tier-png"
    assert rendered[0]["symbol"] == "BTC_USDT"
    assert store.chart_reservations[0][0] == "wallet:BTC"
    assert store.marked == [("event-open", "PER_EVENT_TEXT_SUPPRESSED")]


def test_aggregate_only_rejects_bogus_tier_literal_and_never_retries_updates_or_below_gate():
    # Bogus literal "TIER_A_ALT_CORE" (previous bug) does NOT qualify for chart.
    bad_tier_store = _Store([_event()], selection_tier="TIER_A_ALT_CORE")
    details = _Details()
    worker = OutboxWorker(
        bad_tier_store, _Main(), details=details,
        aggregate_only=True, per_wallet_charts=True,
        signal_gate=lambda _e: True,
        symbol_resolver=lambda _a: "BTC_USDT",
        candle_fetcher=lambda *a, **k: [{"t": 1.0, "o": 1, "h": 2, "l": 1, "c": 1}],
        chart_renderer=lambda *a, **k: b"png")
    worker.deliver_once(now_ms=1_700_000_000_200)
    assert details.sent == []

    # CLOSE/REDUCE/INCREASE and below-threshold OPEN are suppressed cleanly (no retry/FAILED).
    update_store = _Store([
        _event("e-close", EventType.CLOSE),
        _event("e-reduce", EventType.REDUCE),
        _event("e-inc", EventType.INCREASE),
        _event("e-open-low", EventType.OPEN),
    ])
    w2 = OutboxWorker(
        update_store, _Main(), details=_Details(),
        aggregate_only=True, per_wallet_charts=True,
        signal_gate=lambda _e: False)
    while w2.deliver_once(now_ms=1_700_000_000_200):
        pass
    assert update_store.retried == []
    assert update_store.marked == [
        ("e-close", "PER_EVENT_UPDATE_SUPPRESSED"),
        ("e-reduce", "PER_EVENT_UPDATE_SUPPRESSED"),
        ("e-inc", "PER_EVENT_UPDATE_SUPPRESSED"),
        ("e-open-low", "PER_EVENT_TEXT_SUPPRESSED"),
    ]
