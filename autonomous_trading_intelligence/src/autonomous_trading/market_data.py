"""CSV OHLCV ingestion and validation; standard-library only."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class Candle:
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True)
class DataQualityReport:
    rows_read: int
    candles_accepted: int
    rejected_rows: int
    duplicate_timestamps: int
    out_of_order_rows: int
    invalid_ohlc_rows: int
    invalid_volume_rows: int
    gaps_detected: int
    errors: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return (self.rejected_rows == 0 and self.duplicate_timestamps == 0
                and self.out_of_order_rows == 0 and self.gaps_detected == 0)


@dataclass(frozen=True)
class IngestionResult:
    candles: tuple[Candle, ...]
    report: DataQualityReport


_REQUIRED_COLUMNS = ("timestamp", "open", "high", "low", "close", "volume")


def _parse_timestamp(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("timestamp is missing")
    value = value.strip()
    try:
        # Numeric timestamps are interpreted as Unix seconds.
        if value.replace(".", "", 1).isdigit():
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("timestamp must include a timezone")
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError) as exc:
        raise ValueError(f"invalid timestamp: {value}") from exc


def _parse_candle(row: dict[str, str]) -> Candle:
    timestamp = _parse_timestamp(row["timestamp"])
    try:
        values = [float(row[name]) for name in ("open", "high", "low", "close", "volume")]
    except (TypeError, ValueError) as exc:
        raise ValueError("OHLCV values must be numeric") from exc
    candle = Candle(timestamp, *values)
    if any(value != value or value in (float("inf"), float("-inf")) for value in values):
        raise ValueError("OHLCV values must be finite")
    if min(candle.open, candle.high, candle.low, candle.close) <= 0:
        raise ValueError("prices must be positive")
    if candle.high < max(candle.open, candle.close, candle.low):
        raise ValueError("high is below another OHLC value")
    if candle.low > min(candle.open, candle.close, candle.high):
        raise ValueError("low is above another OHLC value")
    if candle.volume < 0:
        raise ValueError("volume cannot be negative")
    return candle


def ingest_csv(path: str | Path, expected_interval_seconds: int | None = None) -> IngestionResult:
    """Read OHLCV CSV, reject invalid rows, and report ordering/duplicate/gap issues.

    Required header: timestamp,open,high,low,close,volume.
    Timestamps must be timezone-aware ISO-8601 strings or Unix seconds.
    When an interval is supplied, timestamps must align to UTC interval opens;
    weekly candles are anchored to Monday 00:00 UTC.
    """
    if expected_interval_seconds is not None and (
        not isinstance(expected_interval_seconds, int) or expected_interval_seconds <= 0
    ):
        raise ValueError("expected_interval_seconds must be a positive integer")
    file_path = Path(path)
    accepted: list[Candle] = []
    errors: list[str] = []
    rows_read = rejected = duplicates = out_of_order = invalid_ohlc = invalid_volume = 0
    seen: set[datetime] = set()
    previous: datetime | None = None

    with file_path.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        headers = tuple((reader.fieldnames or ()))
        missing = [name for name in _REQUIRED_COLUMNS if name not in headers]
        if missing:
            raise ValueError(f"Missing required CSV columns: {', '.join(missing)}")

        for line_number, row in enumerate(reader, start=2):
            rows_read += 1
            try:
                candle = _parse_candle(row)
            except ValueError as exc:
                rejected += 1
                message = str(exc)
                if "volume" in message:
                    invalid_volume += 1
                elif any(token in message for token in ("price", "high", "low")):
                    invalid_ohlc += 1
                errors.append(f"line {line_number}: {message}")
                continue

            if expected_interval_seconds is not None:
                anchor = datetime(1970, 1, 5 if expected_interval_seconds == 604800 else 1,
                                  tzinfo=timezone.utc)
                if (candle.timestamp - anchor) % timedelta(seconds=expected_interval_seconds):
                    rejected += 1
                    errors.append(f"line {line_number}: timestamp is not interval-aligned")
                    continue
            if candle.timestamp in seen:
                duplicates += 1
                rejected += 1
                errors.append(f"line {line_number}: duplicate timestamp")
                continue
            if previous is not None and candle.timestamp < previous:
                out_of_order += 1
                rejected += 1
                errors.append(f"line {line_number}: timestamp out of order")
                continue

            seen.add(candle.timestamp)
            accepted.append(candle)
            previous = candle.timestamp

    gaps = 0
    if expected_interval_seconds is not None:
        for left, right in zip(accepted, accepted[1:]):
            delta = (right.timestamp - left.timestamp).total_seconds()
            if delta > expected_interval_seconds:
                gaps += int(delta // expected_interval_seconds) - 1
                errors.append(
                    f"gap between {left.timestamp.isoformat()} and {right.timestamp.isoformat()}"
                )

    report = DataQualityReport(
        rows_read=rows_read,
        candles_accepted=len(accepted),
        rejected_rows=rejected,
        duplicate_timestamps=duplicates,
        out_of_order_rows=out_of_order,
        invalid_ohlc_rows=invalid_ohlc,
        invalid_volume_rows=invalid_volume,
        gaps_detected=gaps,
        errors=tuple(errors),
    )
    return IngestionResult(tuple(accepted), report)



_INTERVAL_SECONDS = {
    "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "2h": 7200, "4h": 14400, "6h": 21600,
    "8h": 28800, "12h": 43200, "1d": 86400,
}


def resample_ohlcv(
    candles: tuple[Candle, ...] | list[Candle],
    source_interval: str,
    target_interval: str,
) -> tuple[Candle, ...]:
    """Aggregate lower-timeframe UTC candles into complete higher-timeframe bars.

    Incomplete buckets and buckets containing missing source candles are omitted.
    Source timestamps must be aligned to their interval and strictly chronological.
    """
    if source_interval not in _INTERVAL_SECONDS or target_interval not in _INTERVAL_SECONDS:
        raise ValueError("Unsupported resampling interval")
    source_seconds = _INTERVAL_SECONDS[source_interval]
    target_seconds = _INTERVAL_SECONDS[target_interval]
    if target_seconds <= source_seconds or target_seconds % source_seconds:
        raise ValueError("Target interval must be a larger exact multiple of source interval")
    ordered = list(candles)
    if not ordered:
        return ()
    if any(a.timestamp >= b.timestamp for a, b in zip(ordered, ordered[1:])):
        raise ValueError("Candles must be strictly chronological and unique")

    buckets: dict[int, list[Candle]] = {}
    for candle in ordered:
        if candle.timestamp.tzinfo is None:
            raise ValueError("Candle timestamps must be timezone-aware")
        epoch = int(candle.timestamp.astimezone(timezone.utc).timestamp())
        if epoch % source_seconds:
            raise ValueError("Source candle timestamp is not interval-aligned")
        bucket_start = epoch - epoch % target_seconds
        buckets.setdefault(bucket_start, []).append(candle)

    expected = target_seconds // source_seconds
    output = []
    for bucket_start in sorted(buckets):
        rows = buckets[bucket_start]
        if len(rows) != expected:
            continue
        first_epoch = int(rows[0].timestamp.astimezone(timezone.utc).timestamp())
        last_epoch = int(rows[-1].timestamp.astimezone(timezone.utc).timestamp())
        if first_epoch != bucket_start or last_epoch != bucket_start + target_seconds - source_seconds:
            continue
        output.append(Candle(
            timestamp=datetime.fromtimestamp(bucket_start, tz=timezone.utc),
            open=rows[0].open,
            high=max(row.high for row in rows),
            low=min(row.low for row in rows),
            close=rows[-1].close,
            volume=sum(row.volume for row in rows),
        ))
    return tuple(output)
