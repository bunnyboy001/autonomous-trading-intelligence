"""Persistent public-provider capabilities, health and validated failover."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from math import isfinite
from pathlib import Path
from typing import Iterable

from .live_feed import CandleStore, INTERVAL_SECONDS, _validate_candles
from .market_data import Candle
from .providers import (
    BinancePublicData, BybitPublicData, CoinbasePublicData, KrakenPublicData, MarketDataError,
)


class HealthState(StrEnum):
    CONNECTING = "CONNECTING"
    HEALTHY = "HEALTHY"
    STALE = "STALE"
    DISCONNECTED = "DISCONNECTED"
    RESYNCHRONIZING = "RESYNCHRONIZING"
    DEGRADED = "DEGRADED"


def classify_failure(stage: str, *, error: Exception | str | None = None,
                     status_code: int | None = None) -> str:
    """Classify observed failures without inferring geographic causes."""
    text = str(error or "").lower()
    if "name or service not known" in text or "no address associated" in text or "gaierror" in text:
        return "dns_failure"
    if "timed out" in text or "timeout" in text:
        return f"{stage}_timeout"
    if stage == "tcp":
        return "connection_failure"
    if stage == "tls":
        return "tls_failure"
    if status_code == 429:
        return "rate_limited"
    if status_code == 451:
        return "legal_restriction_reported_not_geolocation_verified"
    if status_code == 403:
        return "http_access_denied_cause_unknown"
    if status_code is not None and 400 <= status_code < 600:
        return "http_rejection"
    return f"{stage}_failure"


@dataclass(frozen=True)
class ProviderHealth:
    provider: str
    transport: str
    symbol: str
    state: HealthState
    checked_at_utc: str
    reason: str = ""
    data_sha256: str | None = None


class ProviderCapabilityRegistry:
    """SQLite registry with independent provider/transport/instrument health."""

    def __init__(self, database: str | Path | CandleStore):
        self.path = database.path if isinstance(database, CandleStore) else Path(database)
        if str(self.path) != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS provider_capabilities(
                provider TEXT NOT NULL, quote_currency TEXT NOT NULL,
                symbols_json TEXT NOT NULL, intervals_json TEXT NOT NULL,
                rest_endpoint TEXT NOT NULL, websocket_endpoint TEXT NOT NULL,
                PRIMARY KEY(provider, quote_currency)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS provider_health(
                provider TEXT NOT NULL, transport TEXT NOT NULL, symbol TEXT NOT NULL,
                state TEXT NOT NULL, checked_at_utc TEXT NOT NULL, reason TEXT NOT NULL,
                data_sha256 TEXT, PRIMARY KEY(provider, transport, symbol)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS provider_samples(
                provider TEXT NOT NULL, quote_currency TEXT NOT NULL, symbol TEXT NOT NULL,
                interval TEXT NOT NULL, observed_at_utc TEXT NOT NULL,
                payload TEXT NOT NULL, sha256 TEXT NOT NULL,
                PRIMARY KEY(provider, quote_currency, symbol, interval, observed_at_utc)
            )""")

    def _connect(self):
        return sqlite3.connect(str(self.path), timeout=15)

    def register(self, provider: str, quote_currency: str, symbols: Iterable[str],
                 intervals: Iterable[str], rest_endpoint: str, websocket_endpoint: str) -> None:
        with self._connect() as db:
            db.execute("""INSERT INTO provider_capabilities VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider, quote_currency) DO UPDATE SET
                symbols_json=excluded.symbols_json, intervals_json=excluded.intervals_json,
                rest_endpoint=excluded.rest_endpoint, websocket_endpoint=excluded.websocket_endpoint""",
                (provider, quote_currency, json.dumps(sorted(set(symbols))),
                 json.dumps(sorted(set(intervals))), rest_endpoint, websocket_endpoint))

    def record(self, provider: str, transport: str, symbol: str, state: HealthState | str,
               reason: str = "", data_sha256: str | None = None,
               checked_at: datetime | None = None) -> None:
        state = HealthState(state)
        observed = checked_at or datetime.now(timezone.utc)
        if observed.tzinfo is None or observed.utcoffset() is None:
            raise ValueError("Provider health timestamp must be timezone-aware")
        with self._connect() as db:
            db.execute("""INSERT INTO provider_health VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider, transport, symbol) DO UPDATE SET
                state=excluded.state, checked_at_utc=excluded.checked_at_utc,
                reason=excluded.reason, data_sha256=excluded.data_sha256""",
                (provider, transport, symbol.upper(), state.value,
                 observed.astimezone(timezone.utc).isoformat(), reason, data_sha256))

    def get(self, provider: str, transport: str, symbol: str) -> ProviderHealth | None:
        with self._connect() as db:
            row = db.execute("""SELECT provider, transport, symbol, state, checked_at_utc,
                reason, data_sha256 FROM provider_health
                WHERE provider=? AND transport=? AND symbol=?""",
                (provider, transport, symbol.upper())).fetchone()
        return ProviderHealth(*row[:3], HealthState(row[3]), *row[4:]) if row else None

    def list_capabilities(self) -> list[dict]:
        with self._connect() as db:
            rows = db.execute("""SELECT provider, quote_currency, symbols_json,
                intervals_json, rest_endpoint, websocket_endpoint
                FROM provider_capabilities ORDER BY provider""").fetchall()
        return [{
            "provider": r[0], "quote_currency": r[1], "symbols": json.loads(r[2]),
            "intervals": json.loads(r[3]), "rest_endpoint": r[4], "websocket_endpoint": r[5],
        } for r in rows]

    def list_health(self) -> list[ProviderHealth]:
        with self._connect() as db:
            rows = db.execute("""SELECT provider, transport, symbol, state,
                checked_at_utc, reason, data_sha256 FROM provider_health
                ORDER BY provider, transport, symbol""").fetchall()
        return [ProviderHealth(*r[:3], HealthState(r[3]), *r[4:]) for r in rows]

    def record_sample(self, provider: str, quote_currency: str, symbol: str,
                      interval: str, candles: Iterable[Candle], observed: datetime) -> str:
        rows = [{
            "timestamp": c.timestamp.astimezone(timezone.utc).isoformat(),
            "open": c.open, "high": c.high, "low": c.low,
            "close": c.close, "volume": c.volume,
        } for c in candles]
        payload = json.dumps(rows, sort_keys=True, separators=(",", ":"), allow_nan=False)
        digest = hashlib.sha256(payload.encode()).hexdigest()
        with self._connect() as db:
            db.execute("""INSERT OR IGNORE INTO provider_samples VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (provider, quote_currency, symbol.upper(), interval,
                 observed.astimezone(timezone.utc).isoformat(), payload, digest))
        return digest


class ValidatedFailoverProvider:
    """Same-quote candle router that requires stored overlap before source switching."""

    def __init__(self, providers, store: CandleStore, registry: ProviderCapabilityRegistry,
                 *, quote_currency: str, maximum_price_deviation: float = 0.02,
                 minimum_overlap: int = 2):
        self.providers = tuple(p for p in providers if getattr(p, "quote_currency", None) == quote_currency)
        if not self.providers:
            raise ValueError(f"No public providers use quote currency {quote_currency}")
        if (not isfinite(maximum_price_deviation) or not 0 < maximum_price_deviation <= 0.1
                or minimum_overlap < 1):
            raise ValueError("Invalid failover overlap/deviation policy")
        self.store = store
        self.registry = registry
        self.quote_currency = quote_currency
        self.maximum_price_deviation = maximum_price_deviation
        self.minimum_overlap = minimum_overlap
        self.provider_name = f"Validated {quote_currency} public market-data router"
        self.candle_source_name = f"Validated public {quote_currency} router"
        self.INTERVALS = set.intersection(*(set(getattr(p, "INTERVALS", ())) for p in self.providers))
        self.selected: dict[str, object] = {}
        for provider in self.providers:
            name = provider.provider_name
            rest = getattr(provider, "BASE_URL", getattr(provider, "BASE_URLS", ("unknown",)))
            if isinstance(rest, tuple):
                rest = ",".join(rest)
            ws = getattr(provider, "WEBSOCKET_URL", "not configured")
            symbols = getattr(provider, "ROUTER_SYMBOLS", ())
            self.registry.register(name, quote_currency, symbols, provider.INTERVALS, str(rest), ws)

    def provenance_for(self, symbol: str) -> str:
        provider = self.selected.get(symbol.upper())
        return getattr(provider, "provider_name", self.provider_name)

    def feed_state(self, symbol: str) -> str:
        return HealthState.HEALTHY.value if symbol.upper() in self.selected else HealthState.DEGRADED.value

    def _validate_candidate(self, provider, symbol: str, interval: str, limit: int,
                            candles: tuple[Candle, ...], observed: datetime) -> str:
        if not candles:
            raise MarketDataError("Provider returned no candles")
        _validate_candles(candles, INTERVAL_SECONDS[interval], observed)
        if (observed - candles[-1].timestamp).total_seconds() > INTERVAL_SECONDS[interval] * 2.5:
            raise MarketDataError("Provider returned stale candles")
        digest = hashlib.sha256(json.dumps([
            (c.timestamp.astimezone(timezone.utc).isoformat(), c.open, c.high, c.low, c.close, c.volume)
            for c in candles
        ], separators=(",", ":"), allow_nan=False).encode()).hexdigest()
        return digest

    def prepare_source(self, symbol: str, interval: str) -> None:
        """Adopt only known same-quote source labels after a validated route succeeds."""
        existing = self.store.get_source(symbol, interval)
        if existing in (None, self.candle_source_name):
            return
        compatible = {
            getattr(provider, "candle_source_name", provider.provider_name)
            for provider in self.providers
        } | {provider.provider_name for provider in self.providers}
        if existing not in compatible:
            raise MarketDataError(
                f"Stored source {existing!r} is not a member of this {self.quote_currency} router"
            )
        with self.store._connect() as db:
            db.execute("""UPDATE candle_sources SET provider=?
                WHERE symbol=? AND interval=? AND provider=?""",
                (self.candle_source_name, symbol.upper(), interval, existing))

    def _compare_overlap(self, symbol: str, interval: str, candidate: tuple[Candle, ...]) -> None:
        existing = self.store.load(symbol, interval, max(self.minimum_overlap, 3))
        by_time = {c.timestamp.astimezone(timezone.utc): c for c in existing}
        overlaps = [(by_time[c.timestamp.astimezone(timezone.utc)], c) for c in candidate
                    if c.timestamp.astimezone(timezone.utc) in by_time]
        if len(overlaps) < self.minimum_overlap:
            raise MarketDataError(
                f"Failover needs {self.minimum_overlap} overlapping stored candles; found {len(overlaps)}"
            )
        for left, right in overlaps:
            for a, b in zip((left.open, left.high, left.low, left.close),
                            (right.open, right.high, right.low, right.close)):
                deviation = abs(a - b) / max(abs(a), abs(b))
                if deviation > self.maximum_price_deviation:
                    raise MarketDataError("Failover candle prices conflict with stored source")

    def fetch_klines(self, symbol: str, interval: str = "1m", limit: int = 3) -> tuple[Candle, ...]:
        symbol = symbol.upper()
        if interval not in self.INTERVALS:
            raise ValueError(f"No configured provider supports interval {interval}")
        failures = []
        observed = datetime.now(timezone.utc)
        for index, provider in enumerate(self.providers):
            name = provider.provider_name
            try:
                candles = tuple(provider.fetch_klines(symbol, interval, limit))
                observed = datetime.now(timezone.utc)
                digest = self._validate_candidate(provider, symbol, interval, limit, candles, observed)
                if index > 0:
                    self._compare_overlap(symbol, interval, candles)
                self.selected[symbol] = provider
                self.registry.record(name, "REST", symbol, HealthState.HEALTHY,
                                     "validated candle payload", digest, observed)
                self.registry.record(self.provider_name, "REST", symbol, HealthState.HEALTHY,
                                     f"selected {name}", digest, observed)
                return candles
            except (MarketDataError, OSError, ValueError, TypeError) as exc:
                failures.append(f"{name}: {exc}")
                self.registry.record(name, "REST", symbol, HealthState.DEGRADED,
                                     str(exc), checked_at=observed)
        self.registry.record(self.provider_name, "REST", symbol, HealthState.DEGRADED,
                             "; ".join(failures), checked_at=observed)
        raise MarketDataError("No validated public provider available: " + " | ".join(failures))

    def fetch_last_price(self, symbol: str) -> float:
        provider = self.selected.get(symbol.upper())
        fetcher = getattr(provider, "fetch_last_price", None)
        if not callable(fetcher):
            raise MarketDataError("Selected public provider has no validated ticker adapter")
        return fetcher(symbol)

    def fetch_instrument_spec(self, symbol: str, fee_rate: float = 0.001,
                              slippage_rate: float = 0.0005):
        provider = self.selected.get(symbol.upper())
        fetcher = getattr(provider, "fetch_instrument_spec", None)
        if not callable(fetcher):
            raise MarketDataError("Selected provider cannot supply instrument specifications")
        return fetcher(symbol, fee_rate, slippage_rate)
