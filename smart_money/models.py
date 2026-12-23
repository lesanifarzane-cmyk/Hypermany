"""Decimal-safe types shared only inside the Smart Money Radar package."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Any, Mapping

from smart_money.ids import fill_identity


ZERO = Decimal("0")


def decimal_value(value: Any, default: Decimal = ZERO) -> Decimal:
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else default
    except (InvalidOperation, TypeError, ValueError):
        return default


def decimal_text(value: Any) -> str:
    return format(decimal_value(value), "f")


def normalize_wallet(value: str) -> str:
    wallet = str(value or "").strip().lower()
    if len(wallet) != 42 or not wallet.startswith("0x"):
        raise ValueError("wallet must be a 42-character hexadecimal address")
    try:
        int(wallet[2:], 16)
    except ValueError as exc:
        raise ValueError("wallet must be hexadecimal") from exc
    return wallet


class MarketKind(str, Enum):
    PERP = "PERP"
    SPOT = "SPOT"


class EventType(str, Enum):
    OPEN = "OPEN"
    INCREASE = "INCREASE"
    REDUCE = "REDUCE"
    CLOSE = "CLOSE"
    REVERSE = "REVERSE"
    LIQUIDATION = "LIQUIDATION"


class EventOrigin(str, Enum):
    LIVE = "LIVE"
    POLL = "POLL"
    RECOVERY = "RECOVERY"
    # Compatibility alias for the first internal draft; serialized values use
    # RECOVERY and do not make an exactly-once claim.
    RECOVERED = "RECOVERY"


class TradeStyle(str, Enum):
    SCALP = "SCALP"
    SWING = "SWING"
    HOLD_SPOT = "SPOT HOLD"


def _explicit_true(value: Any) -> bool:
    return value is True or str(value or "").strip().lower() in {
        "1", "true", "yes", "liquidated", "liquidation"}


@dataclass(frozen=True)
class FillRecord:
    fill_id: str
    wallet: str
    asset: str
    market: str
    side: str
    price: Decimal
    size: Decimal
    start_position: Decimal
    time_ms: int
    closed_pnl: Decimal = ZERO
    fee: Decimal = ZERO
    order_id: str = ""
    trade_id: str = ""
    transaction_hash: str = ""
    liquidation: bool = False
    raw: Mapping[str, Any] = field(default_factory=dict, compare=False)

    @property
    def signed_delta(self) -> Decimal:
        return self.size if self.side == "B" else -self.size

    @property
    def new_position(self) -> Decimal:
        return self.start_position + self.signed_delta

    @classmethod
    def from_hyperliquid(cls, wallet: str, payload: Mapping[str, Any], *,
                         market: str | None = None):
        address = normalize_wallet(wallet)
        body = dict(payload or {})
        asset = str(body.get("coin") or "").strip()
        side_raw = str(body.get("side") or "").upper()
        side = "B" if side_raw in {"B", "BUY"} else (
            "A" if side_raw in {"A", "SELL"} else side_raw)
        price = decimal_value(body.get("px"))
        size = decimal_value(body.get("sz"))
        if "startPosition" not in body:
            raise ValueError("fill omits startPosition")
        start = decimal_value(body.get("startPosition"))
        try:
            time_ms = int(body.get("time") or 0)
        except (TypeError, ValueError):
            time_ms = 0
        if (not asset or side not in {"A", "B"} or price <= 0
                or size <= 0 or time_ms <= 0):
            raise ValueError("incomplete Hyperliquid fill")
        market_value = str(market or (
            MarketKind.SPOT.value if asset.startswith("@") or "/" in asset
            else MarketKind.PERP.value)).upper()
        if market_value not in {MarketKind.PERP.value, MarketKind.SPOT.value}:
            raise ValueError("unsupported market kind")
        direction_label = str(body.get("dir") or body.get("direction") or "")
        liquidation = (
            _explicit_true(body.get("liquidation"))
            or _explicit_true(body.get("liquidated"))
            or "liquidat" in direction_label.lower()
        )
        return cls(
            fill_id=fill_identity(address, body), wallet=address, asset=asset,
            market=market_value, side=side, price=price, size=size,
            start_position=start, time_ms=time_ms,
            closed_pnl=decimal_value(body.get("closedPnl")),
            fee=decimal_value(body.get("fee")),
            order_id=str(body.get("oid") or ""),
            trade_id=str(body.get("tid") or ""),
            transaction_hash=str(body.get("hash") or ""),
            liquidation=liquidation, raw=body,
        )


@dataclass
class PositionState:
    wallet: str
    asset: str
    market: str = MarketKind.PERP.value
    signed_size: Decimal = ZERO
    entry_price: Decimal = ZERO
    mark_price: Decimal = ZERO
    leverage: Decimal = ZERO
    position_value: Decimal = ZERO
    unrealized_pnl: Decimal = ZERO
    opened_at_ms: int = 0
    updated_at_ms: int = 0
    source_fill_id: str = ""
    position_id: str = ""
    last_event_id: str = ""
    root_message_id: int = 0
    last_message_id: int = 0

    @property
    def direction(self) -> str:
        return "LONG" if self.signed_size > 0 else (
            "SHORT" if self.signed_size < 0 else "FLAT")

    @property
    def is_open(self) -> bool:
        return self.signed_size != 0

    def to_record(self) -> dict[str, Any]:
        row = asdict(self)
        for key in ("signed_size", "entry_price", "mark_price", "leverage",
                    "position_value", "unrealized_pnl"):
            row[key] = decimal_text(row[key])
        return row

    @classmethod
    def from_record(cls, row: Mapping[str, Any] | None, *, wallet: str = "",
                    asset: str = "", market: str = MarketKind.PERP.value):
        if not row:
            return cls(wallet=normalize_wallet(wallet), asset=str(asset), market=market)
        data = dict(row)
        return cls(
            wallet=normalize_wallet(str(data.get("wallet") or wallet)),
            asset=str(data.get("asset") or asset),
            market=str(data.get("market") or market),
            signed_size=decimal_value(data.get("signed_size")),
            entry_price=decimal_value(data.get("entry_price")),
            mark_price=decimal_value(data.get("mark_price")),
            leverage=decimal_value(data.get("leverage")),
            position_value=decimal_value(data.get("position_value")),
            unrealized_pnl=decimal_value(data.get("unrealized_pnl")),
            opened_at_ms=int(data.get("opened_at_ms") or 0),
            updated_at_ms=int(data.get("updated_at_ms") or 0),
            source_fill_id=str(data.get("source_fill_id") or ""),
            position_id=str(data.get("position_id") or ""),
            last_event_id=str(data.get("last_event_id") or ""),
            root_message_id=int(data.get("root_message_id") or 0),
            last_message_id=int(data.get("last_message_id") or 0),
        )


@dataclass(frozen=True)
class PositionEvent:
    event_id: str
    event_type: EventType
    base_event_type: EventType
    origin: EventOrigin
    wallet: str
    asset: str
    market: str
    direction: str
    style: TradeStyle
    event_time_ms: int
    source_fill_id: str
    position_id: str
    previous_position_id: str
    parent_event_id: str
    previous_size: Decimal
    new_size: Decimal
    entry_price: Decimal
    event_price: Decimal
    notional_usd: Decimal
    leverage: Decimal
    closed_pnl: Decimal
    fee: Decimal
    recovered: bool
    details: Mapping[str, Any] = field(default_factory=dict)

    @property
    def before_size(self) -> Decimal:
        return self.previous_size

    @property
    def after_size(self) -> Decimal:
        return self.new_size

    @property
    def fill_price(self) -> Decimal:
        return self.event_price

    @property
    def realized_pnl(self) -> Decimal:
        return self.closed_pnl

    def to_record(self) -> dict[str, Any]:
        row = asdict(self)
        row["event_type"] = self.event_type.value
        row["base_event_type"] = self.base_event_type.value
        row["origin"] = self.origin.value
        row["style"] = self.style.value
        for key in ("previous_size", "new_size", "entry_price", "event_price",
                    "notional_usd", "leverage", "closed_pnl", "fee"):
            row[key] = decimal_text(row[key])
        row["recovered"] = bool(self.recovered)
        row["details"] = dict(self.details or {})
        return row

    @classmethod
    def from_record(cls, row: Mapping[str, Any]):
        data = dict(row)
        origin_raw = str(data.get("origin") or EventOrigin.LIVE.value)
        if origin_raw == "RECOVERED":
            origin_raw = EventOrigin.RECOVERY.value
        return cls(
            event_id=str(data["event_id"]),
            event_type=EventType(str(data["event_type"])),
            base_event_type=EventType(str(data.get("base_event_type")
                                          or data["event_type"])),
            origin=EventOrigin(origin_raw),
            wallet=normalize_wallet(str(data["wallet"])),
            asset=str(data["asset"]),
            market=str(data.get("market") or MarketKind.PERP.value),
            direction=str(data.get("direction") or ""),
            style=TradeStyle(str(data.get("style") or TradeStyle.SWING.value)),
            event_time_ms=int(data.get("event_time_ms") or 0),
            source_fill_id=str(data.get("source_fill_id") or ""),
            position_id=str(data.get("position_id") or ""),
            previous_position_id=str(data.get("previous_position_id") or ""),
            parent_event_id=str(data.get("parent_event_id") or ""),
            previous_size=decimal_value(data.get("previous_size")),
            new_size=decimal_value(data.get("new_size")),
            entry_price=decimal_value(data.get("entry_price")),
            event_price=decimal_value(data.get("event_price")),
            notional_usd=decimal_value(data.get("notional_usd")),
            leverage=decimal_value(data.get("leverage")),
            closed_pnl=decimal_value(data.get("closed_pnl")),
            fee=decimal_value(data.get("fee")),
            recovered=bool(data.get("recovered")),
            details=dict(data.get("details") or {}),
        )


@dataclass(frozen=True)
class WalletMetrics:
    wallet: str
    realized_net_30d: Decimal = ZERO
    realized_net_90d: Decimal = ZERO
    unrealized_pnl: Decimal = ZERO
    win_rate_30d: float = 0.0
    win_rate_90d: float = 0.0
    profit_factor_30d: float = 0.0
    profit_factor_90d: float = 0.0
    max_drawdown_90d: Decimal = ZERO
    consistency_score: float = 0.0
    average_trade_duration_hours: float = 0.0
    average_leverage: float = 0.0
    maximum_leverage: float = 0.0
    valid_closed_trades_30d: int = 0
    valid_closed_trades_90d: int = 0
    altcoin_trade_ratio: float = 0.0
    unique_altcoins_90d: int = 0
    known_crypto_trade_ratio: float = 0.0
    unsafe_exposure_fill_count_90d: int = 0
    largest_trade_profit_share: float = 0.0
    data_freshness_ms: int = 0
    data_complete: bool = False
    low_confidence_reason: str = ""
    score: float = 0.0
    rank: int = 0

    def to_dict(self) -> dict[str, Any]:
        row = asdict(self)
        for key in ("realized_net_30d", "realized_net_90d", "unrealized_pnl",
                    "max_drawdown_90d"):
            row[key] = decimal_text(row[key])
        return row

    @classmethod
    def from_dict(cls, row: Mapping[str, Any]):
        data = dict(row or {})
        return cls(
            wallet=normalize_wallet(str(data.get("wallet") or "")),
            realized_net_30d=decimal_value(data.get("realized_net_30d")),
            realized_net_90d=decimal_value(data.get("realized_net_90d")),
            unrealized_pnl=decimal_value(data.get("unrealized_pnl")),
            win_rate_30d=float(data.get("win_rate_30d") or 0.0),
            win_rate_90d=float(data.get("win_rate_90d") or 0.0),
            profit_factor_30d=float(data.get("profit_factor_30d") or 0.0),
            profit_factor_90d=float(data.get("profit_factor_90d") or 0.0),
            max_drawdown_90d=decimal_value(data.get("max_drawdown_90d")),
            consistency_score=float(data.get("consistency_score") or 0.0),
            average_trade_duration_hours=float(
                data.get("average_trade_duration_hours") or 0.0),
            average_leverage=float(data.get("average_leverage") or 0.0),
            maximum_leverage=float(data.get("maximum_leverage") or 0.0),
            valid_closed_trades_30d=int(data.get("valid_closed_trades_30d") or 0),
            valid_closed_trades_90d=int(data.get("valid_closed_trades_90d") or 0),
            altcoin_trade_ratio=float(data.get("altcoin_trade_ratio") or 0.0),
            unique_altcoins_90d=int(data.get("unique_altcoins_90d") or 0),
            known_crypto_trade_ratio=float(
                data.get("known_crypto_trade_ratio") or 0.0),
            unsafe_exposure_fill_count_90d=int(
                data.get("unsafe_exposure_fill_count_90d") or 0),
            largest_trade_profit_share=float(
                data.get("largest_trade_profit_share") or 0.0),
            data_freshness_ms=int(data.get("data_freshness_ms") or 0),
            data_complete=bool(data.get("data_complete")),
            low_confidence_reason=str(data.get("low_confidence_reason") or ""),
            score=float(data.get("score") or 0.0),
            rank=int(data.get("rank") or 0),
        )
