"""Explicit bid/ask execution-cost estimates for XAUUSD paper research.

All broker-specific inputs must be verified from the user's own instrument and
account specification. No defaults are provided for contract size, commission,
swap or slippage.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from .models import Side


@dataclass(frozen=True)
class ExnessExecutionSpec:
    symbol: str
    contract_size_oz_per_lot: float
    commission_usd_per_lot_per_side: float
    slippage_price_per_side: float
    long_swap_usd_per_lot_per_night: float
    short_swap_usd_per_lot_per_night: float

    def __post_init__(self) -> None:
        values = (
            self.contract_size_oz_per_lot,
            self.commission_usd_per_lot_per_side,
            self.slippage_price_per_side,
            self.long_swap_usd_per_lot_per_night,
            self.short_swap_usd_per_lot_per_night,
        )
        if not self.symbol.strip() or not all(isfinite(x) for x in values):
            raise ValueError("Execution specification must be finite and named")
        if self.contract_size_oz_per_lot <= 0:
            raise ValueError("Contract size must be positive")
        if min(values[1:3]) < 0:
            raise ValueError("Commission and slippage cannot be negative")


@dataclass(frozen=True)
class QuoteFillEstimate:
    side: Side
    quantity_lots: float
    entry_fill: float
    exit_fill: float
    gross_pnl_usd: float
    commission_usd: float
    swap_usd: float
    net_pnl_usd: float
    spread_cost_usd: float
    slippage_cost_usd: float
    holding_nights: int


def estimate_quote_fill(
    *,
    side: Side,
    quantity_lots: float,
    entry_bid: float,
    entry_ask: float,
    exit_bid: float,
    exit_ask: float,
    holding_nights: int,
    spec: ExnessExecutionSpec,
) -> QuoteFillEstimate:
    """Estimate a round-trip fill using correct bid/ask sides and explicit costs.

    Longs buy at ask and sell at bid; shorts sell at bid and buy at ask.
    Slippage is applied adversely on both legs. Swap inputs are USD per lot
    per night and may be negative (charge) or positive (credit). The function
    does not model triple-swap calendars, holidays, financing changes or
    guaranteed fills.
    """
    values = (quantity_lots, entry_bid, entry_ask, exit_bid, exit_ask)
    if not all(isfinite(x) for x in values):
        raise ValueError("Prices and quantity must be finite")
    if quantity_lots <= 0 or min(entry_bid, entry_ask, exit_bid, exit_ask) <= 0:
        raise ValueError("Quantity and quote prices must be positive")
    if entry_ask < entry_bid or exit_ask < exit_bid:
        raise ValueError("Ask cannot be below bid")
    if not isinstance(holding_nights, int) or holding_nights < 0:
        raise ValueError("holding_nights must be a non-negative integer")

    slip = spec.slippage_price_per_side
    if side is Side.LONG:
        entry_fill = entry_ask + slip
        exit_fill = exit_bid - slip
        gross = (exit_fill - entry_fill) * quantity_lots * spec.contract_size_oz_per_lot
        swap_rate = spec.long_swap_usd_per_lot_per_night
        spread_cost = ((entry_ask - entry_bid) + (exit_ask - exit_bid)) * quantity_lots * spec.contract_size_oz_per_lot / 2
    elif side is Side.SHORT:
        entry_fill = entry_bid - slip
        exit_fill = exit_ask + slip
        gross = (entry_fill - exit_fill) * quantity_lots * spec.contract_size_oz_per_lot
        swap_rate = spec.short_swap_usd_per_lot_per_night
        spread_cost = ((entry_ask - entry_bid) + (exit_ask - exit_bid)) * quantity_lots * spec.contract_size_oz_per_lot / 2
    else:
        raise ValueError("Unsupported trade side")

    if entry_fill <= 0 or exit_fill <= 0:
        raise ValueError("Slippage-adjusted fill price is not positive")
    commission = (
        2 * spec.commission_usd_per_lot_per_side * quantity_lots
    )
    swap = swap_rate * quantity_lots * holding_nights
    slippage_cost = 2 * slip * quantity_lots * spec.contract_size_oz_per_lot
    net = gross - commission + swap
    return QuoteFillEstimate(
        side, quantity_lots, entry_fill, exit_fill, gross,
        commission, swap, net, spread_cost, slippage_cost, holding_nights,
    )
