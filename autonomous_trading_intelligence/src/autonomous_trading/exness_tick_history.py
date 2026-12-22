"""Strict parser for Exness historical bid/ask tick-history CSV exports.

Exness tick-history exports are indicative quote history, not a record of
executed trades. This module only parses and validates the downloaded file;
it does not connect to a broker or place orders.
"""
from __future__ import annotations

import csv
import io
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, TextIO
from zipfile import ZipFile

from .providers import MarketDataError


@dataclass(frozen=True)
class ExnessTick:
    timestamp: datetime
    bid: float
    ask: float

    @property
    def spread(self) -> float:
        return self.ask - self.bid


@dataclass(frozen=True)
class TickImportReport:
    source: str
    symbol: str
    rows_read: int
    ticks_accepted: int
    rejected_rows: int
    first_timestamp_utc: str | None
    last_timestamp_utc: str | None


def _timestamp(value: str) -> datetime:
    raw = value.strip()
    if not raw:
        raise ValueError("timestamp is empty")
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"invalid timestamp: {raw}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def parse_exness_tick_csv(
    source: str | Path | TextIO,
    *,
    expected_symbol: str = "XAUUSDm",
    strict: bool = True,
) -> tuple[tuple[ExnessTick, ...], TickImportReport]:
    """Parse Exness CSV columns Exness, Symbol, Timestamp, Bid, Ask.

    Strict mode rejects the entire import on any malformed, mismatched,
    duplicate, or out-of-order row. Non-strict mode skips invalid rows but
    still rejects source-symbol mismatches.
    """
    if not expected_symbol or not expected_symbol.strip():
        raise ValueError("expected_symbol is required")
    should_close = False
    if hasattr(source, "read"):
        handle = source
        source_name = getattr(source, "name", "<stream>")
    else:
        path = Path(source)
        handle = path.open("r", newline="", encoding="utf-8-sig")
        source_name = str(path)
        should_close = True

    accepted: list[ExnessTick] = []
    rows_read = rejected = 0
    previous: datetime | None = None
    try:
        reader = csv.DictReader(handle)
        required = {"Symbol", "Timestamp", "Bid", "Ask"}
        headers = {name.strip() for name in (reader.fieldnames or []) if name}
        if not required.issubset(headers):
            raise MarketDataError(
                "Exness CSV must contain Symbol, Timestamp, Bid and Ask columns"
            )
        # Resolve original header spelling while allowing harmless whitespace.
        columns = {name.strip(): name for name in (reader.fieldnames or []) if name}
        for line, row in enumerate(reader, start=2):
            rows_read += 1
            try:
                symbol = (row.get(columns["Symbol"]) or "").strip()
                if symbol != expected_symbol:
                    raise MarketDataError(
                        f"Symbol mismatch at line {line}: expected {expected_symbol}, got {symbol or '<empty>'}"
                    )
                timestamp = _timestamp(row.get(columns["Timestamp"]) or "")
                bid = float(row.get(columns["Bid"]) or "nan")
                ask = float(row.get(columns["Ask"]) or "nan")
                if not math.isfinite(bid) or not math.isfinite(ask) or bid <= 0 or ask <= 0:
                    raise ValueError("bid and ask must be positive finite prices")
                if ask < bid:
                    raise ValueError("ask cannot be below bid")
                if previous is not None and timestamp <= previous:
                    raise ValueError("timestamps must be strictly increasing and unique")
                accepted.append(ExnessTick(timestamp, bid, ask))
                previous = timestamp
            except (ValueError, TypeError, MarketDataError) as exc:
                if isinstance(exc, MarketDataError) and "Symbol mismatch" in str(exc):
                    raise
                rejected += 1
                if strict:
                    raise MarketDataError(f"Invalid Exness tick row {line}: {exc}") from exc
    finally:
        if should_close:
            handle.close()

    report = TickImportReport(
        source=str(source_name),
        symbol=expected_symbol,
        rows_read=rows_read,
        ticks_accepted=len(accepted),
        rejected_rows=rejected,
        first_timestamp_utc=accepted[0].timestamp.isoformat() if accepted else None,
        last_timestamp_utc=accepted[-1].timestamp.isoformat() if accepted else None,
    )
    return tuple(accepted), report


def parse_exness_tick_zip(
    archive: str | Path,
    *,
    expected_symbol: str = "XAUUSDm",
    strict: bool = True,
) -> tuple[tuple[ExnessTick, ...], TickImportReport]:
    """Parse exactly one CSV member from an Exness tick-history ZIP archive."""
    path = Path(archive)
    with ZipFile(path) as bundle:
        members = [name for name in bundle.namelist()
                   if name.lower().endswith(".csv") and not name.startswith("__MACOSX/")]
        if len(members) != 1:
            raise MarketDataError(
                f"Expected exactly one CSV in Exness ZIP; found {len(members)}"
            )
        with bundle.open(members[0]) as raw:
            text = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
            ticks, report = parse_exness_tick_csv(
                text, expected_symbol=expected_symbol, strict=strict
            )
    return ticks, TickImportReport(
        source=f"{path}!{members[0]}", symbol=report.symbol,
        rows_read=report.rows_read, ticks_accepted=report.ticks_accepted,
        rejected_rows=report.rejected_rows,
        first_timestamp_utc=report.first_timestamp_utc,
        last_timestamp_utc=report.last_timestamp_utc,
    )
