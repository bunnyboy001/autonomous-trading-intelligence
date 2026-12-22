"""Explicit data-quality diagnostics for Exness quote ticks and candles."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from .exness_quote_candles import ExnessQuoteCandle, INTERVAL_SECONDS
from .exness_tick_history import ExnessTick
from .providers import MarketDataError


@dataclass(frozen=True)
class TickGap:
    start_utc: datetime
    end_utc: datetime
    duration_seconds: float


@dataclass(frozen=True)
class CandleQuality:
    timestamp: datetime
    tick_count: int
    status: str


@dataclass(frozen=True)
class ExnessDataQualityReport:
    ticks_checked: int
    first_timestamp_utc: datetime | None
    last_timestamp_utc: datetime | None
    maximum_tick_gap_seconds: float
    tick_gaps: tuple[TickGap, ...]
    candle_count: int
    missing_candle_intervals: tuple[datetime, ...]
    candle_quality: tuple[CandleQuality, ...]
    minimum_ticks_per_candle: int


def assess_exness_data_quality(
    ticks: tuple[ExnessTick, ...] | list[ExnessTick],
    candles: tuple[ExnessQuoteCandle, ...] | list[ExnessQuoteCandle],
    *,
    max_tick_gap_seconds: float = 10.0,
    minimum_ticks_per_candle: int = 2,
) -> ExnessDataQualityReport:
    """Report observable gaps and sparse bars; never silently fill missing data.

    Thresholds are caller-selected diagnostics, not universal market-quality
    standards. Ticks and candles must be chronological and UTC-aware.
    """
    if max_tick_gap_seconds <= 0:
        raise ValueError("max_tick_gap_seconds must be positive")
    if minimum_ticks_per_candle < 1:
        raise ValueError("minimum_ticks_per_candle must be at least 1")

    normalized: list[datetime] = []
    for tick in ticks:
        if tick.timestamp.tzinfo is None or tick.timestamp.utcoffset() is None:
            raise MarketDataError("Tick timestamp must be timezone-aware")
        normalized.append(tick.timestamp.astimezone(timezone.utc))
    if any(b <= a for a, b in zip(normalized, normalized[1:])):
        raise MarketDataError("Ticks must be strictly chronological and unique")

    gaps = []
    for start, end in zip(normalized, normalized[1:]):
        duration = (end - start).total_seconds()
        if duration > max_tick_gap_seconds:
            gaps.append(TickGap(start, end, duration))

    if candles:
        interval = candles[0].interval
        if interval not in INTERVAL_SECONDS:
            raise MarketDataError("Unsupported candle interval")
        step = INTERVAL_SECONDS[interval]
        stamps = [c.timestamp for c in candles]
        if any(t.tzinfo is None or t.utcoffset() is None for t in stamps):
            raise MarketDataError("Candle timestamp must be timezone-aware")
        stamps = [t.astimezone(timezone.utc) for t in stamps]
        if any(b <= a for a, b in zip(stamps, stamps[1:])):
            raise MarketDataError("Candles must be strictly chronological and unique")
        if any(c.interval != interval for c in candles):
            raise MarketDataError("All candles must use the same interval")
        missing = []
        for start, end in zip(stamps, stamps[1:]):
            cursor = start.timestamp() + step
            while cursor < end.timestamp():
                missing.append(datetime.fromtimestamp(cursor, tz=timezone.utc))
                cursor += step
        quality = tuple(
            CandleQuality(c.timestamp.astimezone(timezone.utc), c.tick_count,
                          "adequate" if c.tick_count >= minimum_ticks_per_candle else "sparse")
            for c in candles
        )
    else:
        missing = []
        quality = ()

    return ExnessDataQualityReport(
        ticks_checked=len(normalized),
        first_timestamp_utc=normalized[0] if normalized else None,
        last_timestamp_utc=normalized[-1] if normalized else None,
        maximum_tick_gap_seconds=max(
            ((b - a).total_seconds() for a, b in zip(normalized, normalized[1:])),
            default=0.0,
        ),
        tick_gaps=tuple(gaps),
        candle_count=len(candles),
        missing_candle_intervals=tuple(missing),
        candle_quality=quality,
        minimum_ticks_per_candle=minimum_ticks_per_candle,
    )
