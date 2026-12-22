"""Broker-specific XAUUSD contract metadata and conservative sizing primitives.

XAUUSD is an OTC/CFD instrument: contract size, tick value, volume rules and
symbol naming vary by broker/account. This module deliberately has no universal
defaults. Populate it only from a broker's current instrument specification.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from math import floor, isfinite


@dataclass(frozen=True)
class XAUUSDContractSpec:
    broker: str
    broker_symbol: str
    quote_currency: str
    contract_size_oz_per_lot: float
    tick_size: float
    tick_value_per_lot: float
    minimum_lot: float
    lot_step: float
    maximum_lot: float
    observed_at_utc: datetime
    source: str

    def __post_init__(self) -> None:
        if not self.broker.strip() or not self.broker_symbol.strip():
            raise ValueError("Broker and broker symbol are required")
        if self.quote_currency.upper() != "USD":
            raise ValueError("XAUUSD contract quote currency must be USD")
        numeric = (
            self.contract_size_oz_per_lot, self.tick_size, self.tick_value_per_lot,
            self.minimum_lot, self.lot_step, self.maximum_lot,
        )
        if not all(isfinite(value) and value > 0 for value in numeric):
            raise ValueError("Contract and lot values must be positive and finite")
        if self.minimum_lot > self.maximum_lot:
            raise ValueError("minimum_lot cannot exceed maximum_lot")
        if self.minimum_lot > self.maximum_lot or self.lot_step > self.maximum_lot:
            raise ValueError("Invalid broker volume limits")
        if self.observed_at_utc.tzinfo is None or self.observed_at_utc.utcoffset() is None:
            raise ValueError("Instrument metadata timestamp must be timezone-aware")
        if not self.source.strip():
            raise ValueError("Metadata source/provenance is required")

    def validate_freshness(self, *, now: datetime | None = None,
                           maximum_age_seconds: int = 86400) -> None:
        if not isinstance(maximum_age_seconds, int) or maximum_age_seconds <= 0:
            raise ValueError("maximum_age_seconds must be a positive integer")
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("Current time must be timezone-aware")
        age = (current.astimezone(timezone.utc)
               - self.observed_at_utc.astimezone(timezone.utc)).total_seconds()
        if age < 0:
            raise ValueError("Instrument metadata timestamp is in the future")
        if age > maximum_age_seconds:
            raise ValueError("Instrument metadata is stale; refresh broker specification")

    def pnl_usd(self, *, entry: float, exit_price: float, lots: float) -> float:
        """Gross price P/L in USD; excludes spread, commission, swaps and slippage."""
        if not all(isfinite(v) for v in (entry, exit_price, lots)):
            raise ValueError("Prices and lots must be finite")
        if entry <= 0 or exit_price <= 0 or lots <= 0:
            raise ValueError("Prices and lots must be positive")
        ticks = (exit_price - entry) / self.tick_size
        return ticks * self.tick_value_per_lot * lots

    def lots_for_stop_risk(self, *, risk_budget_usd: float,
                           entry: float, stop: float) -> float:
        """Round down to broker lot step; return zero when the minimum lot is unsafe."""
        if not all(isfinite(v) for v in (risk_budget_usd, entry, stop)):
            raise ValueError("Risk budget and prices must be finite")
        if risk_budget_usd <= 0 or entry <= 0 or stop <= 0 or entry == stop:
            raise ValueError("Risk budget and distinct positive prices are required")
        stop_ticks = abs(entry - stop) / self.tick_size
        risk_per_lot = stop_ticks * self.tick_value_per_lot
        raw_lots = risk_budget_usd / risk_per_lot
        lots = floor(raw_lots / self.lot_step + 1e-12) * self.lot_step
        lots = min(lots, self.maximum_lot)
        if lots + 1e-12 < self.minimum_lot:
            return 0.0
        if lots * risk_per_lot > risk_budget_usd + 1e-8:
            return 0.0
        return round(lots, 10)
