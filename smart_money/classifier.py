"""Fail-closed position transition classification for Hyperliquid fills."""
from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Optional

from smart_money.ids import event_identity, position_identity
from smart_money.models import (
    EventOrigin, EventType, FillRecord, MarketKind, PositionEvent,
    PositionState, TradeStyle, ZERO,
)


_EPSILON = Decimal("0.000000000001")


@dataclass(frozen=True)
class ClassificationOutcome:
    confirmed: bool
    event: PositionEvent | None
    next_state: PositionState | None
    reason: str = ""
    reconciliation_required: bool = False


def _same(a: Decimal, b: Decimal) -> bool:
    return abs(a - b) <= _EPSILON


def _sign(value: Decimal) -> int:
    return 1 if value > 0 else -1 if value < 0 else 0


def classify_event_type(previous_size: Decimal,
                        new_size: Decimal) -> Optional[EventType]:
    old_sign, new_sign = _sign(previous_size), _sign(new_size)
    if _same(previous_size, new_size):
        return None
    if old_sign == 0 and new_sign != 0:
        return EventType.OPEN
    if old_sign != 0 and new_sign == 0:
        return EventType.CLOSE
    if old_sign != new_sign:
        return EventType.REVERSE
    if abs(new_size) > abs(previous_size):
        return EventType.INCREASE
    if abs(new_size) < abs(previous_size):
        return EventType.REDUCE
    return None


def classify_trade_style(market: str, average_duration_hours: float,
                         leverage: Decimal) -> TradeStyle:
    if str(market).upper() == MarketKind.SPOT.value:
        return TradeStyle.HOLD_SPOT
    # Observed-behaviour estimate only, never a promise about future duration.
    if ((average_duration_hours > 0 and average_duration_hours <= 18.0)
            or leverage >= Decimal("10")):
        return TradeStyle.SCALP
    return TradeStyle.SWING


def _next_entry_price(previous: PositionState, fill: FillRecord,
                      base_type: EventType) -> Decimal:
    if base_type in {EventType.OPEN, EventType.REVERSE}:
        return fill.price
    if base_type == EventType.CLOSE:
        return ZERO
    if base_type == EventType.REDUCE:
        return previous.entry_price
    if base_type == EventType.INCREASE:
        old_abs = abs(previous.signed_size)
        added = abs(fill.signed_delta)
        total = old_abs + added
        if total <= 0:
            return fill.price
        return ((old_abs * previous.entry_price) + (added * fill.price)) / total
    return previous.entry_price


def classify_fill(fill: FillRecord, previous: PositionState | None, *,
                  origin: EventOrigin = EventOrigin.LIVE,
                  average_duration_hours: float = 0.0,
                  leverage: Decimal | None = None) -> ClassificationOutcome:
    """Classify only when durable state equals ``startPosition``.

    A mismatch is returned as a reconciliation requirement; it never becomes a
    price-only or inferred live event. A reversal is one stable event carrying
    explicit CLOSE and OPEN accounting legs.
    """
    if previous is None:
        previous = PositionState(
            wallet=fill.wallet, asset=fill.asset, market=fill.market)
    if previous.wallet != fill.wallet or previous.asset != fill.asset:
        return ClassificationOutcome(
            False, None, previous, "POSITION_IDENTITY_MISMATCH", True)
    if not _same(previous.signed_size, fill.start_position):
        return ClassificationOutcome(
            False, None, previous, "POSITION_START_MISMATCH", True)
    new_size = fill.new_position
    if fill.market == MarketKind.SPOT.value and (
            fill.start_position < 0 or new_size < 0):
        return ClassificationOutcome(
            False, None, previous, "NEGATIVE_SPOT_POSITION", True)
    base_type = classify_event_type(previous.signed_size, new_size)
    if base_type is None:
        return ClassificationOutcome(
            False, None, previous, "NO_SIZE_CHANGE", False)

    effective_leverage = leverage if leverage is not None else previous.leverage
    style = classify_trade_style(
        fill.market, average_duration_hours, effective_leverage)
    event_type = EventType.LIQUIDATION if fill.liquidation else base_type
    old_position_id = previous.position_id
    if base_type in {EventType.OPEN, EventType.REVERSE}:
        new_position_id = position_identity(
            fill.wallet, fill.asset, fill.fill_id)
        opened_at_ms = fill.time_ms
        root_message_id = 0
        last_message_id = 0
    else:
        new_position_id = old_position_id
        opened_at_ms = previous.opened_at_ms
        root_message_id = previous.root_message_id
        last_message_id = previous.last_message_id

    entry_price = _next_entry_price(previous, fill, base_type)
    direction = ("LONG" if new_size > 0 else "SHORT" if new_size < 0
                 else previous.direction)
    notional = max(abs(previous.signed_size), abs(new_size)) * fill.price
    if base_type is EventType.REVERSE:
        closed_size = abs(previous.signed_size)
        opened_size = abs(new_size)
    elif base_type in {EventType.REDUCE, EventType.CLOSE}:
        closed_size = abs(previous.signed_size) - abs(new_size)
        opened_size = ZERO
    else:
        closed_size = ZERO
        opened_size = abs(new_size) - abs(previous.signed_size)
    details: dict[str, object] = {
        "transition": base_type.value,
        "closed_size": format(max(ZERO, closed_size), "f"),
        "opened_size": format(max(ZERO, opened_size), "f"),
        "liquidation_evidence": bool(fill.liquidation),
        "source": "HYPERLIQUID_USER_FILLS",
    }
    if base_type is EventType.REVERSE:
        details["legs"] = [
            {"type": EventType.CLOSE.value,
             "direction": previous.direction,
             "size": format(abs(previous.signed_size), "f"),
             "position_id": old_position_id},
            {"type": EventType.OPEN.value,
             "direction": direction,
             "size": format(abs(new_size), "f"),
             "position_id": new_position_id},
        ]

    event_id = event_identity(
        fill.wallet, fill.asset, fill.fill_id, event_type.value,
        previous.signed_size, new_size)
    if base_type is EventType.OPEN:
        parent_event_id = ""
    else:
        parent_event_id = previous.last_event_id
    event = PositionEvent(
        event_id=event_id, event_type=event_type,
        base_event_type=base_type, origin=origin,
        wallet=fill.wallet, asset=fill.asset, market=fill.market,
        direction=direction, style=style, event_time_ms=fill.time_ms,
        source_fill_id=fill.fill_id, position_id=new_position_id,
        previous_position_id=old_position_id,
        parent_event_id=parent_event_id,
        previous_size=previous.signed_size, new_size=new_size,
        entry_price=entry_price, event_price=fill.price,
        notional_usd=notional, leverage=effective_leverage,
        closed_pnl=fill.closed_pnl, fee=fill.fee,
        recovered=origin is EventOrigin.RECOVERY, details=details)
    new_state = replace(
        previous, market=fill.market, signed_size=new_size,
        entry_price=entry_price, mark_price=fill.price,
        leverage=effective_leverage,
        position_value=abs(new_size) * fill.price,
        unrealized_pnl=ZERO if new_size == 0 else previous.unrealized_pnl,
        opened_at_ms=opened_at_ms, updated_at_ms=fill.time_ms,
        source_fill_id=fill.fill_id, position_id=new_position_id,
        last_event_id=event_id, root_message_id=root_message_id,
        last_message_id=last_message_id)
    return ClassificationOutcome(True, event, new_state)
