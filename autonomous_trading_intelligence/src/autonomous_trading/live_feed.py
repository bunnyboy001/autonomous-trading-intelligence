"""Persistent, read-only live candle collection from public Binance spot data.

This module stores completed OHLCV candles and feed-health events. It does not
create trading signals or submit orders.
"""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path
from typing import Callable, Iterable

from .market_data import Candle
from .providers import BinancePublicData, MarketDataError

INTERVAL_SECONDS = {
    "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "2h": 7200, "4h": 14400, "6h": 21600,
    "8h": 28800, "12h": 43200, "1d": 86400, "3d": 259200,
    "1w": 604800,
}


def _validate_candles(candles: Iterable[Candle], seconds: int, observed: datetime) -> None:
    previous = None
    for candle in candles:
        if candle.timestamp.tzinfo is None or candle.timestamp.utcoffset() is None:
            raise MarketDataError("Candle timestamp must be timezone-aware")
        timestamp = candle.timestamp.astimezone(timezone.utc)
        anchor = 4 * 86400 if seconds == INTERVAL_SECONDS["1w"] else 0
        if (timestamp.timestamp() - anchor) % seconds != 0:
            raise MarketDataError("Candle timestamp is not aligned to its interval")
        if (observed - timestamp).total_seconds() < seconds:
            raise MarketDataError("Provider returned an incomplete or future candle")
        values = (candle.open, candle.high, candle.low, candle.close, candle.volume)
        if (not all(isfinite(value) for value in values)
                or min(values[:4]) <= 0 or candle.volume < 0
                or candle.high < max(candle.open, candle.close, candle.low)
                or candle.low > min(candle.open, candle.close, candle.high)):
            raise MarketDataError("Provider returned invalid OHLCV values")
        if previous is not None and (timestamp - previous).total_seconds() != seconds:
            raise MarketDataError("Candle sequence contains a gap, duplicate or out-of-order timestamp")
        previous = timestamp


@dataclass(frozen=True)
class FeedCycle:
    symbol: str
    fetched: int
    inserted: int
    latest_candle_utc: str | None
    observed_at_utc: str
    healthy: bool
    message: str


class CandleStore:
    """SQLite store with idempotent candle writes and a health audit trail."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS candles (
                symbol TEXT NOT NULL, interval TEXT NOT NULL, timestamp TEXT NOT NULL,
                open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL,
                close REAL NOT NULL, volume REAL NOT NULL,
                PRIMARY KEY(symbol, interval, timestamp)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS feed_health (
                id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL,
                observed_at_utc TEXT NOT NULL, healthy INTEGER NOT NULL,
                fetched INTEGER NOT NULL, inserted INTEGER NOT NULL,
                latest_candle_utc TEXT, message TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS runtime_state (
                symbol TEXT NOT NULL, interval TEXT NOT NULL,
                last_processed_timestamp TEXT NOT NULL,
                PRIMARY KEY(symbol, interval)
            )""")

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def upsert(self, symbol: str, interval: str, candles: Iterable[Candle]) -> int:
        rows = [(
            symbol.upper(), interval, c.timestamp.astimezone(timezone.utc).isoformat(),
            c.open, c.high, c.low, c.close, c.volume,
        ) for c in candles]
        if not rows:
            return 0
        with self._connect() as db:
            before = db.total_changes
            db.executemany("""INSERT OR IGNORE INTO candles
                (symbol, interval, timestamp, open, high, low, close, volume)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)""", rows)
            return db.total_changes - before

    def record_health(self, cycle: FeedCycle) -> None:
        with self._connect() as db:
            db.execute("""INSERT INTO feed_health
                (symbol, observed_at_utc, healthy, fetched, inserted, latest_candle_utc, message)
                VALUES (?, ?, ?, ?, ?, ?, ?)""", (
                cycle.symbol, cycle.observed_at_utc, int(cycle.healthy), cycle.fetched,
                cycle.inserted, cycle.latest_candle_utc, cycle.message,
            ))


    def get_runtime_cursor(self, symbol: str, interval: str) -> datetime | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT last_processed_timestamp FROM runtime_state WHERE symbol=? AND interval=?",
                (symbol.upper(), interval),
            ).fetchone()
        return datetime.fromisoformat(row[0]) if row else None

    def set_runtime_cursor(self, symbol: str, interval: str, timestamp: datetime) -> None:
        if timestamp.tzinfo is None:
            raise ValueError("Runtime cursor timestamp must be timezone-aware")
        with self._connect() as db:
            db.execute("""INSERT INTO runtime_state(symbol, interval, last_processed_timestamp)
                VALUES (?, ?, ?) ON CONFLICT(symbol, interval) DO UPDATE SET
                last_processed_timestamp=excluded.last_processed_timestamp""",
                (symbol.upper(), interval, timestamp.astimezone(timezone.utc).isoformat()))

    def load(self, symbol: str, interval: str, limit: int = 5000) -> tuple[Candle, ...]:
        if limit < 1:
            raise ValueError("limit must be positive")
        with self._connect() as db:
            rows = db.execute("""SELECT timestamp, open, high, low, close, volume
                FROM candles WHERE symbol=? AND interval=?
                ORDER BY timestamp DESC LIMIT ?""", (symbol.upper(), interval, limit)).fetchall()
        rows.reverse()
        return tuple(Candle(datetime.fromisoformat(r[0]), *map(float, r[1:])) for r in rows)


class LiveCandleCollector:
    """Polls completed public candles and persists them; fail-closed on stale data."""

    def __init__(self, store: CandleStore, provider: BinancePublicData | None = None,
                 clock: Callable[[], datetime] | None = None,
                 maximum_lag_intervals: float = 2.5):
        if maximum_lag_intervals <= 0:
            raise ValueError("maximum_lag_intervals must be positive")
        self.store = store
        self.provider = provider or BinancePublicData()
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.maximum_lag_intervals = maximum_lag_intervals

    def collect_once(self, symbols: Iterable[str], interval: str = "1m", limit: int = 3) -> tuple[FeedCycle, ...]:
        if interval not in INTERVAL_SECONDS:
            raise ValueError(f"Unsupported interval: {interval}")
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        output = []
        seconds = INTERVAL_SECONDS[interval]
        for raw_symbol in symbols:
            symbol = raw_symbol.upper().strip()
            observed = self.clock().astimezone(timezone.utc)
            try:
                candles = self.provider.fetch_klines(symbol, interval, limit)
                if not candles:
                    raise MarketDataError("No completed candles returned")
                _validate_candles(candles, seconds, observed)
                existing = self.store.load(symbol, interval, limit)
                if existing and candles[-1].timestamp < existing[-1].timestamp:
                    raise MarketDataError("Provider returned older data than the stored latest candle")
                merged = {c.timestamp.astimezone(timezone.utc): c for c in existing}
                for candle in candles:
                    timestamp = candle.timestamp.astimezone(timezone.utc)
                    if timestamp in merged and merged[timestamp] != candle:
                        raise MarketDataError("Provider revised an existing completed candle")
                    merged[timestamp] = candle
                _validate_candles((merged[key] for key in sorted(merged)), seconds, observed)
                latest = candles[-1].timestamp.astimezone(timezone.utc)
                lag = (observed - latest).total_seconds()
                healthy = -1 <= lag <= seconds * self.maximum_lag_intervals
                inserted = self.store.upsert(symbol, interval, candles)
                message = "ok" if healthy else f"Latest completed candle is stale or future-dated (lag={lag:.1f}s)"
                cycle = FeedCycle(symbol, len(candles), inserted, latest.isoformat(),
                                  observed.isoformat(), healthy, message)
            except Exception as exc:
                cycle = FeedCycle(symbol, 0, 0, None, observed.isoformat(), False,
                                  f"{type(exc).__name__}: {exc}")
            self.store.record_health(cycle)
            output.append(cycle)
        return tuple(output)

    def run(self, symbols: Iterable[str], interval: str = "1m", poll_seconds: float = 15,
            max_cycles: int | None = None, stop_on_unhealthy: bool = False,
            sleep: Callable[[float], None] = time.sleep) -> tuple[FeedCycle, ...]:
        if poll_seconds < 1:
            raise ValueError("poll_seconds must be at least 1 second")
        if max_cycles is not None and max_cycles < 1:
            raise ValueError("max_cycles must be positive")
        history: list[FeedCycle] = []
        cycles = 0
        while max_cycles is None or cycles < max_cycles:
            batch = self.collect_once(symbols, interval)
            history.extend(batch)
            cycles += 1
            if stop_on_unhealthy and any(not item.healthy for item in batch):
                break
            if max_cycles is None or cycles < max_cycles:
                sleep(poll_seconds)
        return tuple(history)
