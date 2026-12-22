"""Binance public spot kline streaming for the existing paper runtime."""
from __future__ import annotations

import json
import random
import sqlite3
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from queue import Empty, Full, Queue

import websocket

from .live_feed import CandleStore, FeedCycle, LiveCandleCollector, _validate_candles
from .market_data import Candle
from .providers import BinancePublicData, MarketDataError


HOST = "stream.binance.com"
URL = f"wss://{HOST}:9443/ws"
MARKET_DATA_HOST = "data-stream.binance.vision"
MARKET_DATA_URL = f"wss://{MARKET_DATA_HOST}:443/ws"
SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")


@dataclass(frozen=True)
class KlineEvent:
    symbol: str
    candle: Candle
    closed: bool


def parse_kline(payload: dict, symbols: tuple[str, ...], observed: datetime) -> KlineEvent:
    """Validate a Binance kline event, including source identity and exchange times."""
    try:
        if observed.tzinfo is None or observed.utcoffset() is None:
            raise ValueError("Observation timestamp must be timezone-aware")
        if payload["e"] != "kline":
            raise ValueError("Not a kline event")
        row = payload["k"]
        symbol = payload["s"]
        if symbol not in symbols or row["s"] != symbol or row["i"] != "1m":
            raise ValueError("Unexpected symbol or interval")
        start, close, event_time = row["t"], row["T"], payload["E"]
        if any(isinstance(v, bool) or not isinstance(v, int) for v in (start, close, event_time)):
            raise ValueError("Invalid exchange timestamps")
        if start % 60000 or close != start + 59999 or not start <= event_time <= close + 10001:
            raise ValueError("Misaligned kline or event timestamp")
        if not isinstance(row["x"], bool):
            raise ValueError("Missing candle-closed flag")
        if (row["x"] and event_time < close) or (not row["x"] and event_time > close):
            raise ValueError("Candle-closed flag conflicts with event time")
        observed_ms = observed.timestamp() * 1000
        if abs(observed_ms - event_time) > 30000:
            raise ValueError("Stale or future-dated kline event")
        candle = BinancePublicData._to_candle(
            [start, row["o"], row["h"], row["l"], row["c"], row["v"]]
        )
        if row["x"]:
            _validate_candles((candle,), 60, observed.astimezone(timezone.utc))
        elif not start <= observed_ms < close + 30001:
            raise ValueError("Forming candle is outside its expected time window")
        return KlineEvent(symbol, candle, row["x"])
    except (KeyError, TypeError, ValueError, OverflowError, OSError, MarketDataError) as exc:
        raise MarketDataError(f"Invalid Binance kline event: {exc}") from exc


class BinanceKlineStream:
    """Bounded, buffered reader; overflow or exhausted reconnects fail closed."""

    def __init__(self, symbols=SYMBOLS, *, queue_size=1024, max_attempts=5,
                 connect=None, clock=None, monotonic=None, jitter=None, store=None,
                 market_data_endpoint=False):
        self.symbols = tuple(dict.fromkeys(s.upper() for s in symbols))
        if not self.symbols or any(s not in SYMBOLS for s in self.symbols):
            raise ValueError("WebSocket supports BTCUSDT, ETHUSDT and SOLUSDT only")
        if (isinstance(queue_size, bool) or not isinstance(queue_size, int) or queue_size < 1
                or isinstance(max_attempts, bool) or not isinstance(max_attempts, int)
                or not 1 <= max_attempts <= 10):
            raise ValueError("queue_size must be positive and max_attempts must be in [1, 10]")
        self.events: Queue[KlineEvent] = Queue(maxsize=queue_size)
        self.max_attempts = max_attempts
        self.connect = connect or websocket.create_connection
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.monotonic = monotonic or time.monotonic
        self.jitter = jitter or random.random
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.connected = False
        self.last_seen: dict[str, float] = {}
        self.error = "not connected"
        self.thread: threading.Thread | None = None
        self.store = store
        self.host = MARKET_DATA_HOST if market_data_endpoint else HOST
        self.url = MARKET_DATA_URL if market_data_endpoint else URL
        self.observation_provider = (
            f"Binance public spot WebSocket kline ({self.url})" if market_data_endpoint
            else "Binance public spot WebSocket kline"
        )
        self.generation = 0

    def start(self) -> None:
        if self.store is None:
            raise RuntimeError("Durable candle store is required before starting the stream")
        if self.thread is not None:
            raise RuntimeError("Stream has already been started")
        self.thread = threading.Thread(target=self._run, name="binance-klines", daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=12)
            if self.thread.is_alive():
                raise RuntimeError("WebSocket reader did not stop")

    def status(self, symbol: str) -> tuple[bool, str]:
        with self.lock:
            age = self.monotonic() - self.last_seen.get(symbol, float("-inf"))
            if not self.connected:
                return False, self.error
            if age > 90:
                return False, "no fresh validated WebSocket event for symbol"
            return True, "ok"

    def feed_state(self, symbol: str) -> str:
        with self.lock:
            if "overflow" in self.error.lower():
                return "DEGRADED"
            if not self.connected:
                return "CONNECTING" if self.error in ("not connected", "connecting or awaiting subscription") else "DISCONNECTED"
            if self.monotonic() - self.last_seen.get(symbol, float("-inf")) > 90:
                return "STALE"
            return "HEALTHY"

    def _run(self) -> None:
        for attempt in range(self.max_attempts):
            if self.stop_event.is_set():
                break
            connection = None
            try:
                with self.lock:
                    self.connected = False
                    self.last_seen.clear()
                    self.error = "connecting or awaiting subscription"
                connection = self.connect(
                    self.url, timeout=5, http_no_proxy=[self.host], enable_multithread=True
                )
                connection.settimeout(5)
                connection.send(json.dumps({
                    "method": "SUBSCRIBE",
                    "params": [f"{s.lower()}@kline_1m" for s in self.symbols],
                    "id": 1,
                }))
                started = last_frame = last_ping = self.monotonic()
                subscribed = False
                while not self.stop_event.is_set():
                    now = self.monotonic()
                    if not subscribed and now - started > 15:
                        raise MarketDataError("Subscription acknowledgement timed out")
                    if now - last_frame > 90:
                        raise MarketDataError("WebSocket heartbeat is stale")
                    if now - last_ping >= 20:
                        connection.ping()
                        last_ping = now
                    try:
                        opcode, data = connection.recv_data(control_frame=True)
                    except websocket.WebSocketTimeoutException:
                        continue
                    last_frame = self.monotonic()
                    if opcode == websocket.ABNF.OPCODE_CLOSE:
                        raise MarketDataError("WebSocket closed by server")
                    if opcode in (websocket.ABNF.OPCODE_PING, websocket.ABNF.OPCODE_PONG):
                        continue
                    if opcode != websocket.ABNF.OPCODE_TEXT or len(data) > 65536:
                        raise MarketDataError("Unexpected WebSocket frame")
                    payload = json.loads(data)
                    if isinstance(payload, dict) and payload.get("id") == 1:
                        if payload.get("result", object()) is not None:
                            raise MarketDataError("WebSocket subscription rejected")
                        subscribed = True
                        with self.lock:
                            self.connected = True
                            self.error = ""
                            self.generation += 1
                        continue
                    if not subscribed or not isinstance(payload, dict):
                        raise MarketDataError("Market event received before subscription acknowledgement")
                    event = parse_kline(payload, self.symbols, self.clock())
                    if event.closed:
                        if self.store is not None:
                            self.store.persist_stream_event(event.symbol, event.candle, self.clock())
                        try:
                            self.events.put_nowait(event)
                        except Full as exc:
                            raise BufferError("Completed-candle queue overflow; operator review required") from exc
                    with self.lock:
                        self.last_seen[event.symbol] = self.monotonic()
            except (OSError, ValueError, TypeError, RuntimeError, BufferError, sqlite3.Error,
                    websocket.WebSocketException, json.JSONDecodeError) as exc:
                with self.lock:
                    self.connected = False
                    self.error = f"{type(exc).__name__}: {exc}"
                if self.store is not None:
                    state = "DEGRADED" if isinstance(exc, (BufferError, sqlite3.Error)) else "DISCONNECTED"
                    for symbol in self.symbols:
                        self.store.record_health(FeedCycle(
                            symbol, 0, 0, None, self.clock().astimezone(timezone.utc).isoformat(),
                            False, self.error, self.observation_provider, state=state,
                        ))
                if isinstance(exc, BufferError):
                    break
            finally:
                with self.lock:
                    self.connected = False
                    if not self.error:
                        self.error = "WebSocket connection ended"
                if connection is not None:
                    connection.close()
            if attempt + 1 < self.max_attempts and not self.stop_event.is_set():
                self.stop_event.wait(min(30.0, 0.5 * (2 ** attempt) * (0.5 + self.jitter())))
        with self.lock:
            self.connected = False
            if not self.stop_event.is_set():
                self.error = f"reconnect attempts exhausted: {self.error}"


class _StreamProvider:
    provider_name = "Binance public spot WebSocket kline"
    candle_source_name = BinancePublicData.provider_name
    INTERVALS = {"1m"}

    def __init__(self, store: CandleStore, stream: BinanceKlineStream, rest: BinancePublicData):
        self.store, self.stream, self.rest = store, stream, rest
        self.provider_name = stream.observation_provider
        self.event: KlineEvent | None = None
        self.recovery_state: str | None = None
        self.recovery_error = ""

    def feed_state(self, symbol: str) -> str:
        return self.recovery_state or self.stream.feed_state(symbol)

    def fetch_last_price(self, symbol: str) -> float:
        return self.rest.fetch_last_price(symbol)

    def fetch_klines(self, symbol: str, interval: str, limit: int) -> tuple[Candle, ...]:
        if self.recovery_state is not None:
            raise MarketDataError(self.recovery_error or "REST resynchronization in progress")
        healthy, message = self.stream.status(symbol)
        if not healthy:
            raise MarketDataError(message)
        existing = self.store.load(symbol, interval, limit)
        if not existing:
            raise MarketDataError("Validated REST warm-up history is required")
        event = self.event
        if event is None or event.symbol != symbol:
            cursor = self.store.get_runtime_cursor(symbol, interval)
            if cursor is None or existing[-1].timestamp > cursor:
                raise MarketDataError("Awaiting a completed WebSocket candle for this cursor")
            return existing
        if not event.closed:
            raise MarketDataError("Forming candle cannot enter the completed-candle pipeline")
        if event.candle.timestamp <= existing[-1].timestamp:
            prior = next((c for c in existing if c.timestamp == event.candle.timestamp), None)
            if prior != event.candle:
                raise MarketDataError("Conflicting or unverifiable duplicate completed candle")
            cursor = self.store.get_runtime_cursor(symbol, interval)
            if event.candle.timestamp < existing[-1].timestamp and (
                cursor is None or existing[-1].timestamp > cursor
            ):
                raise MarketDataError("Queued event cannot certify a newer warm-up candle")
            return existing
        return (event.candle,)


class WebSocketCandleCollector(LiveCandleCollector):
    """Drain one completed event per cycle through existing validation and storage."""

    def __init__(self, store: CandleStore, stream: BinanceKlineStream,
                 rest: BinancePublicData, *, clock=None, wait_seconds=5):
        self.stream = stream
        if stream.store is not None and stream.store.path != store.path:
            raise ValueError("Stream and collector must use the same durable store")
        stream.store = store
        self.wait_seconds = wait_seconds
        self.pending: KlineEvent | None = None
        self.presented_event: KlineEvent | None = None
        self.synced_generation = -1
        self.recovery_failures = 0
        self.next_recovery = 0.0
        self.recovery_generation = -1
        super().__init__(store, _StreamProvider(store, stream, rest), clock=clock)

    def risk_ready(self, symbols) -> bool:
        if self.provider.recovery_state is not None:
            return False
        with self.stream.lock:
            if self.stream.generation and self.stream.generation != self.synced_generation:
                return False
        if any(not self.stream.status(symbol)[0] for symbol in symbols):
            return False
        for symbol, candle in self.store.pending_stream_events(symbols):
            if (self.presented_event is None or symbol != self.presented_event.symbol
                    or candle != self.presented_event.candle):
                return False
        return True

    def prepare(self, runtime) -> None:
        """Reconcile missed bars as historical skips before allowing live decisions."""
        with self.stream.lock:
            connected = self.stream.connected
            generation = self.stream.generation
        # A generation is assigned only after a real subscription acknowledgement.
        if not connected or generation == 0 or generation == self.synced_generation:
            return
        if generation != self.recovery_generation:
            self.recovery_generation = generation
            self.recovery_failures = 0
            self.next_recovery = 0.0
        self.provider.recovery_state = "RESYNCHRONIZING"
        self.provider.recovery_error = "REST resynchronization in progress"
        now_mono = self.stream.monotonic()
        if self.recovery_failures >= 5:
            self.provider.recovery_state = "DEGRADED"
            self.provider.recovery_error = "REST resynchronization retries exhausted"
            return
        if now_mono < self.next_recovery:
            self.provider.recovery_state = "DEGRADED"
            self.provider.recovery_error = "REST resynchronization retry is backing off"
            return
        try:
            for symbol in runtime.symbols:
                self.store.record_health(FeedCycle(
                    symbol, 0, 0, None, self.clock().astimezone(timezone.utc).isoformat(),
                    False, "REST resynchronization in progress",
                    self.provider.provider_name, state="RESYNCHRONIZING",
                ))
            for symbol in runtime.symbols:
                self._recover_symbol(runtime, symbol)
        except (MarketDataError, OSError, ValueError, TypeError, RuntimeError) as exc:
            self.recovery_failures += 1
            self.next_recovery = now_mono + min(60.0, 2 ** min(self.recovery_failures, 6))
            self.provider.recovery_state = "DEGRADED"
            self.provider.recovery_error = f"REST resynchronization failed: {type(exc).__name__}: {exc}"
            return
        with self.stream.lock:
            if not self.stream.connected or self.stream.generation != generation:
                self.provider.recovery_state = "DISCONNECTED"
                self.provider.recovery_error = "Connection changed during resynchronization"
                return
        self.synced_generation = generation
        self.recovery_failures = 0
        self.provider.recovery_state = None
        self.provider.recovery_error = ""

    def _recover_symbol(self, runtime, symbol: str) -> None:
        cursor = runtime._last_processed.get(symbol)
        if cursor is None:
            pending = self.store.pending_stream_events((symbol,))
            if not pending:
                return
            if runtime.engine.broker.open_orders:
                raise MarketDataError("Cannot initialize a recovery cursor with open positions")
            earliest = pending[0][1].timestamp.astimezone(timezone.utc).isoformat()
            with self.store._connect() as db:
                raw = db.execute("""SELECT timestamp, open, high, low, close, volume FROM candles
                    WHERE symbol=? AND interval='1m' AND timestamp < ?
                    ORDER BY timestamp DESC LIMIT ?""",
                    (symbol, earliest, runtime.minimum_history)).fetchall()
            history = tuple(Candle(datetime.fromisoformat(row[0]), *row[1:]) for row in reversed(raw))
            if len(history) < runtime.minimum_history:
                raise MarketDataError(f"{symbol}: insufficient pre-event history for recovery")
            _validate_candles(history, 60, self.clock().astimezone(timezone.utc))
            cursor = history[-1].timestamp.astimezone(timezone.utc)
            runtime.engine.persist_runtime_state(cursor=(symbol, "1m", cursor.isoformat()))
            runtime._last_processed[symbol] = cursor
        observed = self.clock().astimezone(timezone.utc)
        latest = datetime.fromtimestamp((int(observed.timestamp()) // 60 - 1) * 60, timezone.utc)
        count = int((latest - cursor).total_seconds() // 60)
        if count < 0 or count > 998:
            raise MarketDataError(f"{symbol}: invalid or too-old recovery cursor")
        if count and runtime.engine.broker.open_orders:
            raise MarketDataError("Cannot safely reconstruct paper fills across a disconnected interval with open positions")
        rows = self.provider.rest.fetch_klines(
            symbol, "1m", max(1, count + 1),
            start_time_ms=int(cursor.timestamp() * 1000),
            end_time_ms=int((latest + timedelta(minutes=1)).timestamp() * 1000) - 1,
        )
        if len(rows) != count + 1:
            raise MarketDataError(f"{symbol}: incomplete recovery response")
        finished = self.clock().astimezone(timezone.utc)
        if (finished - latest).total_seconds() > 150:
            raise MarketDataError(f"{symbol}: recovery response became stale")
        _validate_candles(rows, 60, finished)
        if rows[0].timestamp != cursor or rows[-1].timestamp != latest:
            raise MarketDataError(f"{symbol}: recovery response has unexpected timestamps")
        self.store.ensure_source(symbol, "1m", self.provider.candle_source_name)
        with self.store._connect() as db:
            for candle in rows:
                ts = candle.timestamp.astimezone(timezone.utc).isoformat()
                existing = db.execute("""SELECT open, high, low, close, volume FROM candles
                    WHERE symbol=? AND interval='1m' AND timestamp=?""", (symbol, ts)).fetchone()
                values = (candle.open, candle.high, candle.low, candle.close, candle.volume)
                if existing is not None and tuple(existing) != values:
                    raise MarketDataError(f"{symbol}: recovered candle conflicts with stored data")
                if candle.timestamp == cursor and existing is None:
                    raise MarketDataError(f"{symbol}: cursor candle missing from store")
                journal = db.execute("""SELECT payload, sha256 FROM stream_events
                    WHERE symbol=? AND interval='1m' AND timestamp=?""", (symbol, ts)).fetchone()
                if journal:
                    if self.store.stream_event_digest(symbol, ts, journal[0]) != journal[1] or tuple(json.loads(journal[0])) != values:
                        raise MarketDataError(f"{symbol}: REST and durable stream candle disagree")
                key = f"{symbol}|1m|{ts}"
                if candle.timestamp > cursor and runtime.trade_store.get_order_by_signal_key(key):
                    raise MarketDataError(f"{symbol}: unreconciled paper order at recovery cursor")
        for candle in rows[1:]:
            ts = candle.timestamp.astimezone(timezone.utc).isoformat()
            key = f"{symbol}|1m|{ts}"
            if runtime.trade_store.get_decision(key) is not None:
                raise MarketDataError(f"{symbol}: decision exists beyond recovery cursor")
            self.store.store_recovered_candle(symbol, candle)
            self.store.record_observation(symbol, "1m", candle,
                                          "Binance public spot REST recovery", observed)
            runtime.engine.persist_runtime_state(
                cursor=(symbol, "1m", ts),
                decision={
                    "signal_key": key, "symbol": symbol, "interval": "1m",
                    "candle_timestamp": ts, "regime": "not_evaluated",
                    "outcome": "skipped", "reason": "historical_resynchronization; no forward decision",
                    "recorded_at": observed.isoformat(),
                },
            )
            runtime._last_processed[symbol] = candle.timestamp.astimezone(timezone.utc)

    def collect_once(self, symbols, interval="1m", limit=3):
        if interval != "1m":
            raise ValueError("Binance WebSocket collector supports 1m only")
        self.presented_event = None
        if self.pending is None:
            journal = self.store.pending_stream_events(symbols)
            if journal:
                self.pending = KlineEvent(journal[0][0], journal[0][1], True)
            else:
                try:
                    self.pending = self.stream.events.get(timeout=self.wait_seconds)
                except Empty:
                    pass
        self.provider.event = self.pending
        try:
            result = super().collect_once(symbols, interval, limit)
            with self.stream.lock:
                generation = self.stream.generation
            needs_resync = generation and generation != self.synced_generation
            needs_resync = needs_resync or (
                generation and self.provider.recovery_state is None and any(
                    not item.healthy and (
                        item.state == "STALE" or "gap" in item.message.lower()
                        or "stale" in item.message.lower()
                    )
                    for item in result
                )
            )
            if needs_resync and self.provider.recovery_state is None:
                self.synced_generation = -1
                self.provider.recovery_state = "RESYNCHRONIZING"
                self.provider.recovery_error = "Gap, stale candle or reconnect detected; resynchronization required"
                result = tuple(replace(
                    item, healthy=False, state="RESYNCHRONIZING",
                    message=self.provider.recovery_error,
                ) for item in result)
                for item in result:
                    self.store.record_health(item)
            if self.pending is not None and any(
                item.symbol == self.pending.symbol and item.healthy for item in result
            ):
                self.store.record_observation(
                    self.pending.symbol, interval, self.pending.candle,
                    self.provider.provider_name, self.clock(),
                )
                self.presented_event = self.pending
                self.pending = None
            return result
        finally:
            self.provider.event = None
