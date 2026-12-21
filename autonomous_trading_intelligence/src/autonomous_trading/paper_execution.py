"""Deterministic paper execution simulator with explicit fill assumptions."""

from __future__ import annotations
from dataclasses import dataclass
from enum import Enum
from math import isfinite
from datetime import datetime, timezone
from .models import Side, TradeIdea


class OrderStatus(str, Enum):
    REJECTED = "rejected"
    OPEN = "open"
    CLOSED = "closed"


@dataclass(frozen=True)
class PaperOrder:
    order_id: int
    symbol: str
    side: Side
    status: OrderStatus
    quantity: float
    entry_price: float
    stop_price: float
    target_price: float
    opened_at: str
    closed_at: str | None = None
    exit_price: float | None = None
    gross_pnl: float = 0.0
    fees: float = 0.0
    net_pnl: float = 0.0
    exit_reason: str | None = None
    point_value: float = 1.0
    fee_rate: float = 0.0
    slippage_rate: float = 0.0
    strategy: str = "unknown"
    signal_key: str | None = None


class PaperBroker:
    """In-memory paper broker; it cannot connect to or submit to a live venue."""

    def __init__(self, starting_equity: float = 10_000.0,
                 fee_rate: float = 0.0005, slippage_rate: float = 0.0002):
        if (not all(isfinite(x) for x in (starting_equity, fee_rate, slippage_rate))
                or starting_equity <= 0 or not 0 <= fee_rate < 1
                or not 0 <= slippage_rate < 1):
            raise ValueError("Invalid broker configuration")
        self.starting_equity = starting_equity
        self.equity = starting_equity
        self.fee_rate = fee_rate
        self.slippage_rate = slippage_rate
        self._orders: dict[int, PaperOrder] = {}
        self._next_id = 1

    @property
    def orders(self) -> tuple[PaperOrder, ...]:
        return tuple(self._orders.values())

    @property
    def open_orders(self) -> tuple[PaperOrder, ...]:
        return tuple(o for o in self._orders.values() if o.status is OrderStatus.OPEN)

    def open_position(
        self, idea: TradeIdea, quantity: float, *,
        point_value: float = 1.0, fee_rate: float | None = None,
        slippage_rate: float | None = None, strategy: str = "unknown",
        signal_key: str | None = None,
    ) -> PaperOrder:
        if not all(isfinite(x) for x in (quantity, point_value)) or quantity <= 0 or point_value <= 0:
            raise ValueError("Quantity and point value must be positive")
        fee_rate = self.fee_rate if fee_rate is None else fee_rate
        slippage_rate = self.slippage_rate if slippage_rate is None else slippage_rate
        if (not all(isfinite(x) for x in (fee_rate, slippage_rate))
                or not 0 <= fee_rate < 1 or not 0 <= slippage_rate < 1):
            raise ValueError("Fee and slippage rates must be finite and in [0, 1)")
        if idea.entry <= 0 or idea.stop <= 0 or idea.target <= 0:
            raise ValueError("Prices must be positive")
        if idea.side is Side.LONG and not idea.stop < idea.entry < idea.target:
            raise ValueError("Invalid long stop/entry/target geometry")
        if idea.side is Side.SHORT and not idea.target < idea.entry < idea.stop:
            raise ValueError("Invalid short stop/entry/target geometry")

        entry = idea.entry * (1 + slippage_rate if idea.side is Side.LONG else 1 - slippage_rate)
        fees = entry * quantity * point_value * fee_rate
        self.equity -= fees
        order = PaperOrder(
            self._next_id, idea.symbol, idea.side, OrderStatus.OPEN,
            quantity, entry, idea.stop, idea.target,
            datetime.now(timezone.utc).isoformat(), fees=fees, point_value=point_value,
            fee_rate=fee_rate, slippage_rate=slippage_rate,
            strategy=strategy, signal_key=signal_key,
        )
        self._orders[self._next_id] = order
        self._next_id += 1
        return order

    def process_bar(self, symbol: str, high: float, low: float, close: float,
                    open_price: float | None = None, bar_timestamp: datetime | None = None) -> tuple[PaperOrder, ...]:
        open_price = close if open_price is None else open_price
        if min(high, low, close, open_price) <= 0 or high < low or not low <= open_price <= high:
            raise ValueError("Invalid OHLC bar")
        closed = []
        for order in list(self.open_orders):
            if order.symbol != symbol:
                continue
            # OHLC does not reveal whether a stop/target was touched before or
            # after a mid-bar paper fill. Skip that partial entry candle rather
            # than using price action that predates the simulated order.
            if bar_timestamp is not None:
                opened = datetime.fromisoformat(order.opened_at)
                if opened.tzinfo is not None and opened.astimezone(timezone.utc) >= bar_timestamp.astimezone(timezone.utc):
                    continue
            stop_hit = low <= order.stop_price if order.side is Side.LONG else high >= order.stop_price
            target_hit = high >= order.target_price if order.side is Side.LONG else low <= order.target_price
            if stop_hit:
                # If the market opens through a stop, use the worse open price.
                if order.side is Side.LONG:
                    raw_exit = min(order.stop_price, open_price)
                else:
                    raw_exit = max(order.stop_price, open_price)
                reason = "stop"
            elif target_hit:
                raw_exit, reason = order.target_price, "target"
            else:
                continue

            exit_price = raw_exit * (1 - order.slippage_rate if order.side is Side.LONG else 1 + order.slippage_rate)
            gross = ((exit_price - order.entry_price) if order.side is Side.LONG
                     else (order.entry_price - exit_price)) * order.quantity * order.point_value
            exit_fees = exit_price * order.quantity * order.point_value * order.fee_rate
            net = gross - exit_fees
            self.equity += gross - exit_fees
            updated = PaperOrder(
                order.order_id, order.symbol, order.side, OrderStatus.CLOSED,
                order.quantity, order.entry_price, order.stop_price, order.target_price,
                order.opened_at, datetime.now(timezone.utc).isoformat(),
                exit_price, gross, order.fees + exit_fees, net - order.fees, reason,
                order.point_value, order.fee_rate, order.slippage_rate,
                order.strategy, order.signal_key,
            )
            self._orders[order.order_id] = updated
            closed.append(updated)
        return tuple(closed)

    def restore_orders(self, orders: tuple[PaperOrder, ...] | list[PaperOrder]) -> None:
        """Restore persisted order lifecycle and reconcile cash equity from ledger."""
        by_id = {}
        for order in orders:
            if order.order_id <= 0 or order.order_id in by_id:
                raise RuntimeError("Persisted paper order IDs are invalid or duplicated")
            numeric = (
                order.quantity, order.entry_price, order.stop_price, order.target_price,
                order.point_value, order.fee_rate, order.slippage_rate, order.fees,
                order.gross_pnl, order.net_pnl,
            )
            if (not order.symbol or not all(isfinite(value) for value in numeric)
                    or min(numeric[:5]) <= 0
                    or not 0 <= order.fee_rate < 1
                    or not 0 <= order.slippage_rate < 1):
                raise RuntimeError(f"Persisted paper order {order.order_id} has invalid values")
            if ((order.side is Side.LONG and not order.stop_price < order.entry_price < order.target_price)
                    or (order.side is Side.SHORT and not order.target_price < order.entry_price < order.stop_price)):
                raise RuntimeError(f"Persisted paper order {order.order_id} has invalid price geometry")
            if order.status is OrderStatus.CLOSED:
                if (order.exit_price is None or not isfinite(order.exit_price)
                        or order.exit_price <= 0 or not order.closed_at or not order.exit_reason):
                    raise RuntimeError(f"Persisted closed order {order.order_id} is incomplete")
            elif any(value is not None for value in (order.closed_at, order.exit_price, order.exit_reason)):
                raise RuntimeError(f"Persisted open order {order.order_id} contains exit fields")
            by_id[order.order_id] = order
        expected = self.starting_equity
        for order in by_id.values():
            if order.status is OrderStatus.CLOSED:
                expected += order.net_pnl
            elif order.status is OrderStatus.OPEN:
                expected -= order.entry_price * order.quantity * order.point_value * order.fee_rate
            else:
                raise RuntimeError("Persisted rejected orders cannot be restored as positions")
        if not isfinite(expected) or expected <= 0:
            raise RuntimeError("Paper order ledger reconciles to invalid equity")
        self._orders = by_id
        self._next_id = max(by_id, default=0) + 1
        self.equity = expected
