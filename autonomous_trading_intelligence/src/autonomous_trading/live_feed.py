"""Persistent, read-only live candle collection from public spot data.

This module stores completed OHLCV candles and feed-health events. It does not
create trading signals or submit orders.
"""
from __future__ import annotations

import json
import hashlib
import sqlite3
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path
from typing import Callable, Iterable

from .market_data import Candle
from .providers import BinancePublicData, BybitPublicData, MarketDataError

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
    provider: str = "unknown"
    data_sha256: str | None = None
    state: str | None = None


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
                latest_candle_utc TEXT, message TEXT NOT NULL,
                provider TEXT NOT NULL DEFAULT 'unknown',
                data_sha256 TEXT
            )""")
            health_columns = {
                row[1] for row in db.execute("PRAGMA table_info(feed_health)").fetchall()
            }
            if "provider" not in health_columns:
                db.execute(
                    "ALTER TABLE feed_health ADD COLUMN provider TEXT NOT NULL DEFAULT 'unknown'"
                )
            if "data_sha256" not in health_columns:
                db.execute("ALTER TABLE feed_health ADD COLUMN data_sha256 TEXT")
            if "state" not in health_columns:
                db.execute("ALTER TABLE feed_health ADD COLUMN state TEXT")
            db.execute("""CREATE TABLE IF NOT EXISTS runtime_state (
                symbol TEXT NOT NULL, interval TEXT NOT NULL,
                last_processed_timestamp TEXT NOT NULL,
                PRIMARY KEY(symbol, interval)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS candle_sources (
                symbol TEXT NOT NULL, interval TEXT NOT NULL, provider TEXT NOT NULL,
                PRIMARY KEY(symbol, interval)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS candle_observations (
                symbol TEXT NOT NULL, interval TEXT NOT NULL, timestamp TEXT NOT NULL,
                provider TEXT NOT NULL, data_sha256 TEXT NOT NULL, observed_at_utc TEXT NOT NULL,
                PRIMARY KEY(symbol, interval, timestamp, provider)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS stream_events (
                symbol TEXT NOT NULL, interval TEXT NOT NULL, timestamp TEXT NOT NULL,
                payload TEXT NOT NULL, sha256 TEXT NOT NULL, received_at_utc TEXT NOT NULL,
                PRIMARY KEY(symbol, interval, timestamp)
            )""")
            db.execute("""INSERT OR IGNORE INTO candle_sources(symbol, interval, provider)
                SELECT DISTINCT symbol, interval, 'Binance public spot REST API' FROM candles""")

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
                (symbol, observed_at_utc, healthy, fetched, inserted, latest_candle_utc, message, provider, data_sha256, state)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", (
                cycle.symbol, cycle.observed_at_utc, int(cycle.healthy), cycle.fetched,
                cycle.inserted, cycle.latest_candle_utc, cycle.message, cycle.provider,
                cycle.data_sha256, cycle.state or ("HEALTHY" if cycle.healthy else "DEGRADED"),
            ))

    def ensure_source(self, symbol: str, interval: str, provider: str) -> None:
        with self._connect() as db:
            db.execute("""INSERT OR IGNORE INTO candle_sources(symbol, interval, provider)
                VALUES (?, ?, ?)""", (symbol.upper(), interval, provider))
            row = db.execute(
                "SELECT provider FROM candle_sources WHERE symbol=? AND interval=?",
                (symbol.upper(), interval),
            ).fetchone()
        if row is None or row[0] != provider:
            raise MarketDataError(
                f"Stored {symbol.upper()} {interval} candles belong to {row[0] if row else 'unknown'}, "
                f"not {provider}; use a separate database to avoid mixing sources"
            )

    def get_source(self, symbol: str, interval: str) -> str | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT provider FROM candle_sources WHERE symbol=? AND interval=?",
                (symbol.upper(), interval),
            ).fetchone()
        return row[0] if row else None

    def record_observation(self, symbol: str, interval: str, candle: Candle,
                           provider: str, observed: datetime) -> None:
        timestamp = candle.timestamp.astimezone(timezone.utc).isoformat()
        row = (timestamp, candle.open, candle.high, candle.low, candle.close, candle.volume)
        digest = hashlib.sha256(json.dumps(
            [row], separators=(",", ":"), allow_nan=False
        ).encode("utf-8")).hexdigest()
        with self._connect() as db:
            db.execute("""INSERT OR IGNORE INTO candle_observations
                (symbol, interval, timestamp, provider, data_sha256, observed_at_utc)
                VALUES (?, ?, ?, ?, ?, ?)""",
                (symbol.upper(), interval, timestamp, provider, digest,
                 observed.astimezone(timezone.utc).isoformat()))
            stored = db.execute("""SELECT data_sha256 FROM candle_observations
                WHERE symbol=? AND interval=? AND timestamp=? AND provider=?""",
                (symbol.upper(), interval, timestamp, provider)).fetchone()
            if stored is None or stored[0] != digest:
                raise MarketDataError("Conflicting candle observation checksum")

    @staticmethod
    def stream_event_digest(symbol: str, timestamp: str, payload: str) -> str:
        identity = json.dumps([symbol.upper(), "1m", timestamp, payload],
                              separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(identity.encode()).hexdigest()

    def persist_stream_event(self, symbol: str, candle: Candle, observed: datetime) -> None:
        """Durably journal a validated closed event before acknowledging it in memory."""
        timestamp = candle.timestamp.astimezone(timezone.utc).isoformat()
        payload = json.dumps([candle.open, candle.high, candle.low, candle.close, candle.volume],
                             separators=(",", ":"), allow_nan=False)
        digest = self.stream_event_digest(symbol, timestamp, payload)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            stored_candle = db.execute("""SELECT open, high, low, close, volume FROM candles
                WHERE symbol=? AND interval='1m' AND timestamp=?""",
                (symbol.upper(), timestamp)).fetchone()
            if stored_candle is not None and tuple(stored_candle) != (
                candle.open, candle.high, candle.low, candle.close, candle.volume
            ):
                raise MarketDataError("WebSocket event conflicts with stored candle")
            db.execute("""INSERT OR IGNORE INTO stream_events
                (symbol, interval, timestamp, payload, sha256, received_at_utc)
                VALUES (?, '1m', ?, ?, ?, ?)""",
                (symbol.upper(), timestamp, payload, digest,
                 observed.astimezone(timezone.utc).isoformat()))
            row = db.execute("""SELECT payload, sha256 FROM stream_events
                WHERE symbol=? AND interval='1m' AND timestamp=?""",
                (symbol.upper(), timestamp)).fetchone()
            if row != (payload, digest):
                raise MarketDataError("Conflicting durable WebSocket event")

    def store_recovered_candle(self, symbol: str, candle: Candle) -> None:
        """Atomically compare the journal and stored candle before recovery insertion."""
        timestamp = candle.timestamp.astimezone(timezone.utc).isoformat()
        values = (candle.open, candle.high, candle.low, candle.close, candle.volume)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""SELECT open, high, low, close, volume FROM candles
                WHERE symbol=? AND interval='1m' AND timestamp=?""",
                (symbol.upper(), timestamp)).fetchone()
            if existing is not None and tuple(existing) != values:
                raise MarketDataError("Recovered candle conflicts with stored candle")
            event = db.execute("""SELECT payload, sha256 FROM stream_events
                WHERE symbol=? AND interval='1m' AND timestamp=?""",
                (symbol.upper(), timestamp)).fetchone()
            if event is not None:
                payload, digest = event
                if self.stream_event_digest(symbol, timestamp, payload) != digest or tuple(json.loads(payload)) != values:
                    raise MarketDataError("Recovered candle conflicts with durable WebSocket event")
            db.execute("""INSERT OR IGNORE INTO candles
                (symbol, interval, timestamp, open, high, low, close, volume)
                VALUES (?, '1m', ?, ?, ?, ?, ?, ?)""",
                (symbol.upper(), timestamp, *values))

    def pending_stream_events(self, symbols: Iterable[str]) -> tuple[tuple[str, Candle], ...]:
        """Read journal entries beyond the transactionally persisted paper cursor."""
        output = []
        with self._connect() as db:
            for symbol in symbols:
                rows = db.execute("""SELECT e.timestamp, e.payload, e.sha256
                    FROM stream_events e LEFT JOIN runtime_state r
                    ON e.symbol=r.symbol AND e.interval=r.interval
                    WHERE e.symbol=? AND e.interval='1m'
                    AND (r.last_processed_timestamp IS NULL OR e.timestamp > r.last_processed_timestamp)
                    ORDER BY e.timestamp LIMIT 1""", (symbol.upper(),)).fetchall()
                for timestamp, payload, digest in rows:
                    if self.stream_event_digest(symbol, timestamp, payload) != digest:
                        raise MarketDataError("Durable WebSocket event checksum mismatch")
                    try:
                        values = json.loads(payload)
                        candle = Candle(datetime.fromisoformat(timestamp), *values)
                    except (TypeError, ValueError, json.JSONDecodeError) as exc:
                        raise MarketDataError("Malformed durable WebSocket event") from exc
                    output.append((symbol.upper(), candle))
        return tuple(sorted(output, key=lambda row: (row[1].timestamp, row[0])))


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

    def __init__(self, store: CandleStore, provider: BinancePublicData | BybitPublicData | None = None,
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
        supported_intervals = getattr(self.provider, "INTERVALS", None)
        if supported_intervals is not None and interval not in supported_intervals:
            raise ValueError(
                f"{type(self.provider).__name__} does not support interval {interval}"
            )
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        output = []
        seconds = INTERVAL_SECONDS[interval]
        provider_name = getattr(self.provider, "provider_name", type(self.provider).__name__)
        for raw_symbol in symbols:
            symbol = raw_symbol.upper().strip()
            observed = self.clock().astimezone(timezone.utc)
            data_sha256 = None
            fetched_count = 0
            observed_latest = None
            try:
                candles = self.provider.fetch_klines(symbol, interval, limit)
                observed = self.clock().astimezone(timezone.utc)
                fetched_count = len(candles)
                if not candles:
                    raise MarketDataError("No completed candles returned")
                observed_latest = candles[-1].timestamp.astimezone(timezone.utc).isoformat()
                _validate_candles(candles, seconds, observed)
                canonical_rows = [
                    (
                        candle.timestamp.astimezone(timezone.utc).isoformat(),
                        candle.open, candle.high, candle.low, candle.close, candle.volume,
                    )
                    for candle in candles
                ]
                data_sha256 = hashlib.sha256(json.dumps(
                    canonical_rows, separators=(",", ":"), allow_nan=False,
                ).encode("utf-8")).hexdigest()
                source_name = getattr(self.provider, "candle_source_name", provider_name)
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
                prepare_source = getattr(self.provider, "prepare_source", None)
                if callable(prepare_source):
                    prepare_source(symbol, interval)
                self.store.ensure_source(symbol, interval, source_name)
                provenance_getter = getattr(self.provider, "provenance_for", None)
                actual_provider = provenance_getter(symbol) if callable(provenance_getter) else provider_name
                latest = candles[-1].timestamp.astimezone(timezone.utc)
                lag = (observed - latest).total_seconds()
                healthy = -1 <= lag <= seconds * self.maximum_lag_intervals
                inserted = self.store.upsert(symbol, interval, candles)
                if actual_provider != provider_name:
                    for candle in candles:
                        self.store.record_observation(
                            symbol, interval, candle, actual_provider, observed
                        )
                message = "ok" if healthy else f"Latest completed candle is stale or future-dated (lag={lag:.1f}s)"
                cycle = FeedCycle(symbol, len(candles), inserted, latest.isoformat(),
                                  observed.isoformat(), healthy, message, actual_provider,
                                  data_sha256)
            except Exception as exc:
                cycle = FeedCycle(symbol, fetched_count, 0, observed_latest,
                                  observed.isoformat(), False,
                                  f"{type(exc).__name__}: {exc}", provider_name,
                                  data_sha256)
            state_getter = getattr(self.provider, "feed_state", None)
            if callable(state_getter):
                state = state_getter(symbol)
                if cycle.healthy and state != "HEALTHY":
                    cycle = replace(cycle, healthy=False, message=f"Feed state is {state}")
                elif not cycle.healthy and state == "HEALTHY":
                    state = "DEGRADED"
                cycle = replace(cycle, state=state)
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
