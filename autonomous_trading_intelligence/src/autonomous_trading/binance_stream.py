"""Binance public spot kline streaming for the existing paper runtime."""
from __future__ import annotations

import json
import random
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from queue import Empty, Full, Queue

import websocket

from .live_feed import CandleStore, LiveCandleCollector, _validate_candles
from .market_data import Candle
from .providers import BinancePublicData, MarketDataError


HOST = "stream.binance.com"
URL = f"wss://{HOST}:9443/ws"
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
                 connect=None, clock=None, monotonic=None, jitter=None):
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

    def start(self) -> None:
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
                    URL, timeout=5, http_no_proxy=[HOST], enable_multithread=True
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
                        continue
                    if not subscribed or not isinstance(payload, dict):
                        raise MarketDataError("Market event received before subscription acknowledgement")
                    event = parse_kline(payload, self.symbols, self.clock())
                    if event.closed:
                        try:
                            self.events.put_nowait(event)
                        except Full as exc:
                            raise BufferError("Completed-candle queue overflow; operator review required") from exc
                    with self.lock:
                        self.last_seen[event.symbol] = self.monotonic()
            except (OSError, ValueError, TypeError, RuntimeError, BufferError,
                    websocket.WebSocketException, json.JSONDecodeError) as exc:
                with self.lock:
                    self.connected = False
                    self.error = f"{type(exc).__name__}: {exc}"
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
        self.event: KlineEvent | None = None

    def fetch_last_price(self, symbol: str) -> float:
        return self.rest.fetch_last_price(symbol)

    def fetch_klines(self, symbol: str, interval: str, limit: int) -> tuple[Candle, ...]:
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
        self.wait_seconds = wait_seconds
        self.pending: KlineEvent | None = None
        super().__init__(store, _StreamProvider(store, stream, rest), clock=clock)

    def collect_once(self, symbols, interval="1m", limit=3):
        if interval != "1m":
            raise ValueError("Binance WebSocket collector supports 1m only")
        if self.pending is None:
            try:
                self.pending = self.stream.events.get(timeout=self.wait_seconds)
            except Empty:
                pass
        self.provider.event = self.pending
        try:
            result = super().collect_once(symbols, interval, limit)
            if self.pending is not None and any(
                item.symbol == self.pending.symbol and item.healthy for item in result
            ):
                self.store.record_observation(
                    self.pending.symbol, interval, self.pending.candle,
                    self.provider.provider_name, self.clock(),
                )
                self.pending = None
            return result
        finally:
            self.provider.event = None
