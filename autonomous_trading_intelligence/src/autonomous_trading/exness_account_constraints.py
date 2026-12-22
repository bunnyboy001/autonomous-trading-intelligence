"""Account-level execution constraints for Exness XAUUSD paper research.

All values must be read from the actual account/instrument specification.
This module intentionally ships no broker defaults.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from math import floor, isfinite
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class ExnessAccountConstraints:
    minimum_lot: float
    lot_step: float
    maximum_lot: float
    effective_max_leverage: float
    rollover_timezone: str
    rollover_time_local: str
    triple_swap_weekday: int
    triple_swap_multiplier: float = 3.0

    def __post_init__(self) -> None:
        values = (self.minimum_lot, self.lot_step, self.maximum_lot,
                  self.effective_max_leverage, self.triple_swap_multiplier)
        if not all(isfinite(v) and v > 0 for v in values):
            raise ValueError("Account constraints must be positive and finite")
        if self.minimum_lot > self.maximum_lot or self.lot_step > self.maximum_lot:
            raise ValueError("Invalid lot limits")
        if not isinstance(self.triple_swap_weekday, int) or not 0 <= self.triple_swap_weekday <= 6:
            raise ValueError("triple_swap_weekday must be 0=Monday through 6=Sunday")
        try:
            ZoneInfo(self.rollover_timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Unknown rollover timezone") from exc
        try:
            hour, minute = (int(part) for part in self.rollover_time_local.split(":"))
            time(hour, minute)
        except (ValueError, TypeError) as exc:
            raise ValueError("rollover_time_local must use HH:MM") from exc

    def round_lots_down(self, raw_lots: float) -> float:
        if not isfinite(raw_lots) or raw_lots <= 0:
            return 0.0
        lots = min(self.maximum_lot,
                   floor(raw_lots / self.lot_step + 1e-12) * self.lot_step)
        if lots + 1e-12 < self.minimum_lot:
            return 0.0
        return round(lots, 10)

    def required_margin_usd(self, *, price: float, lots: float,
                            contract_size_oz_per_lot: float) -> float:
        values = (price, lots, contract_size_oz_per_lot)
        if not all(isfinite(v) and v > 0 for v in values):
            raise ValueError("Margin inputs must be positive and finite")
        return price * lots * contract_size_oz_per_lot / self.effective_max_leverage

    def rollover_charges(self, *, entry_time: datetime, exit_time: datetime,
                         lots: float, swap_usd_per_lot_per_night: float) -> tuple[int, float]:
        """Count configured local rollover crossings, including triple-day weights."""
        if (entry_time.tzinfo is None or entry_time.utcoffset() is None
                or exit_time.tzinfo is None or exit_time.utcoffset() is None):
            raise ValueError("Rollover timestamps must be timezone-aware")
        if exit_time < entry_time:
            raise ValueError("Exit time cannot precede entry time")
        if not isfinite(lots) or lots <= 0 or not isfinite(swap_usd_per_lot_per_night):
            raise ValueError("Swap inputs are invalid")
        zone = ZoneInfo(self.rollover_timezone)
        hour, minute = (int(part) for part in self.rollover_time_local.split(":"))
        local_start = entry_time.astimezone(zone)
        local_end = exit_time.astimezone(zone)
        day = local_start.date()
        last_day = local_end.date()
        count = 0
        weighted_nights = 0.0
        while day <= last_day:
            boundary = datetime.combine(day, time(hour, minute), tzinfo=zone)
            if entry_time < boundary <= exit_time:
                weight = (self.triple_swap_multiplier
                          if day.weekday() == self.triple_swap_weekday else 1.0)
                count += 1
                weighted_nights += weight
            day += timedelta(days=1)
        return count, weighted_nights * lots * swap_usd_per_lot_per_night
