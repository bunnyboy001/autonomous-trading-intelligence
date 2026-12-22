"""Bid/ask-aware OHLC aggregation for Exness indicative tick history."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite

from .exness_tick_history import ExnessTick
from .providers import MarketDataError


INTERVAL_SECONDS = {
    "1m": 60, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "4h": 14400, "1d": 86400,
}


@dataclass(frozen=True)
class PriceOHLC:
    open: float
    high: float
    low: float
    close: float


@dataclass(frozen=True)
class ExnessQuoteCandle:
    timestamp: datetime
    interval: str
    bid: PriceOHLC
    ask: PriceOHLC
    mid: PriceOHLC
    tick_count: int
    average_spread: float
    maximum_spread: float


def _ohlc(values: list[float]) -> PriceOHLC:
    return PriceOHLC(values[0], max(values), min(values), values[-1])


def aggregate_exness_ticks(
    ticks: tuple[ExnessTick, ...] | list[ExnessTick],
    *,
    interval: str = "1m",
    include_incomplete: bool = False,
    as_of: datetime | None = None,
) -> tuple[ExnessQuoteCandle, ...]:
    """Aggregate ordered bid/ask ticks into UTC candles without inventing ticks.

    Bid, ask and midpoint OHLC are kept separately. A candle is omitted if it
    has no ticks. By default the currently open interval is omitted; pass an
    explicit timezone-aware as_of for deterministic historical processing.
    """
    if interval not in INTERVAL_SECONDS:
        raise ValueError(f"Unsupported interval: {interval}")
    current = as_of or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware")
    current = current.astimezone(timezone.utc)
    seconds = INTERVAL_SECONDS[interval]
    buckets: dict[int, list[ExnessTick]] = {}
    previous: datetime | None = None

    for tick in ticks:
        if tick.timestamp.tzinfo is None or tick.timestamp.utcoffset() is None:
            raise MarketDataError("Tick timestamp must be timezone-aware")
        timestamp = tick.timestamp.astimezone(timezone.utc)
        if previous is not None and timestamp <= previous:
            raise MarketDataError("Ticks must be strictly chronological and unique")
        if (not all(isfinite(v) for v in (tick.bid, tick.ask))
                or tick.bid <= 0 or tick.ask < tick.bid):
            raise MarketDataError("Tick bid/ask values are invalid")
        epoch = int(timestamp.timestamp())
        bucket = epoch - epoch % seconds
        buckets.setdefault(bucket, []).append(tick)
        previous = timestamp

    output = []
    for bucket in sorted(buckets):
        if not include_incomplete and bucket + seconds > current.timestamp():
            continue
        rows = buckets[bucket]
        bids = [row.bid for row in rows]
        asks = [row.ask for row in rows]
        mids = [(row.bid + row.ask) / 2 for row in rows]
        spreads = [row.ask - row.bid for row in rows]
        output.append(ExnessQuoteCandle(
            timestamp=datetime.fromtimestamp(bucket, tz=timezone.utc),
            interval=interval,
            bid=_ohlc(bids),
            ask=_ohlc(asks),
            mid=_ohlc(mids),
            tick_count=len(rows),
            average_spread=sum(spreads) / len(spreads),
            maximum_spread=max(spreads),
        ))
    return tuple(output)
