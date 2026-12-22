"""Bounded observation of public Binance and Bybit streams; never executes trades."""
from __future__ import annotations

import argparse
import hashlib
import json
import queue
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import websocket

from .binance_stream import MARKET_DATA_HOST, MARKET_DATA_URL, SYMBOLS, parse_kline
from .live_feed import _validate_candles
from .providers import BybitPublicData, MarketDataError


BYBIT_HOST = "stream.bybit.com"
BYBIT_URL = "wss://stream.bybit.com/v5/public/spot"


def _bybit_event(payload: dict, observed: datetime):
    try:
        topic = payload["topic"]
        symbol = topic.removeprefix("kline.1.")
        if topic != f"kline.1.{symbol}" or symbol not in SYMBOLS:
            raise ValueError("unexpected Bybit topic")
        rows = payload["data"]
        if not isinstance(rows, list) or len(rows) != 1:
            raise ValueError("unexpected Bybit kline count")
        row = rows[0]
        start, end, event_ms = row["start"], row["end"], payload["ts"]
        if (any(isinstance(v, bool) or not isinstance(v, int) for v in (start, end, event_ms))
                or start % 60000 or end != start + 59999 or row["interval"] != "1"
                or not isinstance(row["confirm"], bool)):
            raise ValueError("invalid Bybit interval or close flag")
        if abs(observed.timestamp() * 1000 - event_ms) > 30000:
            raise ValueError("stale or future Bybit event")
        if (event_ms < start or (row["confirm"] and event_ms < end)
                or (not row["confirm"] and event_ms > end)):
            raise ValueError("Bybit event time conflicts with candle")
        candle = BybitPublicData._to_candle(
            [start, row["open"], row["high"], row["low"], row["close"], row["volume"]]
        )
        if row["confirm"]:
            _validate_candles((candle,), 60, observed)
        return symbol, candle, row["confirm"], (observed.timestamp() * 1000 - event_ms)
    except (KeyError, TypeError, ValueError, OverflowError, MarketDataError) as exc:
        raise MarketDataError(f"Invalid Bybit public kline: {exc}") from exc


class Observation:
    """Track only confirmed live events; duplicates never advance a series."""

    def __init__(self):
        self.forming = {(p, s): 0 for p in ("binance", "bybit") for s in SYMBOLS}
        self.closed = {(p, s): {} for p in ("binance", "bybit") for s in SYMBOLS}
        self.duplicates = 0
        self.max_latency_ms = {(p, s): None for p in ("binance", "bybit") for s in SYMBOLS}

    def add(self, provider, symbol, candle, closed, latency_ms):
        key = (provider, symbol)
        if key not in self.closed:
            raise MarketDataError("Unexpected provider or symbol")
        prior_latency = self.max_latency_ms[key]
        self.max_latency_ms[key] = max(latency_ms, prior_latency if prior_latency is not None else latency_ms)
        if not closed:
            self.forming[key] += 1
            return
        series = self.closed[key]
        timestamp = candle.timestamp
        if timestamp in series:
            if series[timestamp] != candle:
                raise MarketDataError(f"{provider} {symbol}: conflicting duplicate candle")
            self.duplicates += 1
            return
        if series and (timestamp - max(series)).total_seconds() != 60:
            raise MarketDataError(f"{provider} {symbol}: missing or out-of-order candle")
        series[timestamp] = candle

    def summary(self, elapsed, now=None):
        markets = {}
        for symbol in SYMBOLS:
            left = self.closed[("binance", symbol)]
            right = self.closed[("bybit", symbol)]
            common = sorted(left.keys() & right.keys())
            compared = common[-5:]
            consistent = len(compared) == 5 and all(
                (b - a).total_seconds() == 60 for a, b in zip(compared, compared[1:])
            )
            if now is not None:
                consistent = consistent and bool(compared) and (
                    60 <= (now - compared[-1]).total_seconds() <= 150
                )
            max_deviation = 0.0
            checksums = {}
            for timestamp in compared:
                a, b = left[timestamp], right[timestamp]
                checksums[timestamp.isoformat()] = {
                    provider: hashlib.sha256(json.dumps(
                        [timestamp.isoformat(), c.open, c.high, c.low, c.close, c.volume],
                        separators=(",", ":"), allow_nan=False,
                    ).encode()).hexdigest() for provider, c in (("binance", a), ("bybit", b))
                }
                for x, y in zip((a.open, a.high, a.low, a.close),
                                (b.open, b.high, b.low, b.close)):
                    max_deviation = max(max_deviation, abs(x - y) / max(abs(x), abs(y)))
            consistent = consistent and max_deviation <= 0.02
            markets[symbol] = {
                "binance_completed": len(left), "bybit_completed": len(right),
                "binance_forming": self.forming[("binance", symbol)],
                "bybit_forming": self.forming[("bybit", symbol)],
                "binance_max_latency_ms": self.max_latency_ms[("binance", symbol)],
                "bybit_max_latency_ms": self.max_latency_ms[("bybit", symbol)],
                "compared_timestamps_utc": [t.isoformat() for t in compared],
                "normalized_candle_sha256": checksums,
                "maximum_ohlc_relative_deviation": max_deviation if compared else None,
                "consistent": consistent,
            }
        return {
            "elapsed_seconds": elapsed, "duplicates_ignored": self.duplicates,
            "markets": markets,
            "passed": elapsed >= 300 and all(
                item["consistent"] and item["binance_forming"] and item["bybit_forming"]
                for item in markets.values()
            ),
        }


def _reader(provider, events, stop):
    host, url = ((MARKET_DATA_HOST, MARKET_DATA_URL) if provider == "binance"
                 else (BYBIT_HOST, BYBIT_URL))
    connection = None
    try:
        connection = websocket.create_connection(url, timeout=5, http_no_proxy=[host],
                                                 enable_multithread=True)
        connection.settimeout(5)
        subscription = (
            {"method": "SUBSCRIBE", "params": [f"{s.lower()}@kline_1m" for s in SYMBOLS], "id": 1}
            if provider == "binance" else
            {"op": "subscribe", "args": [f"kline.1.{s}" for s in SYMBOLS]}
        )
        connection.send(json.dumps(subscription))
        acknowledged = False
        last_frame = last_ping = time.monotonic()
        while not stop.is_set():
            now = time.monotonic()
            if now - last_frame > 45:
                raise MarketDataError("stream heartbeat stale")
            if now - last_ping > 20:
                if provider == "bybit":
                    connection.send(json.dumps({"op": "ping"}))
                else:
                    connection.ping()
                last_ping = now
            try:
                opcode, data = connection.recv_data(control_frame=True)
            except websocket.WebSocketTimeoutException:
                continue
            last_frame = time.monotonic()
            if opcode == websocket.ABNF.OPCODE_CLOSE:
                raise MarketDataError("stream disconnected")
            if opcode in (websocket.ABNF.OPCODE_PING, websocket.ABNF.OPCODE_PONG):
                continue
            if opcode != websocket.ABNF.OPCODE_TEXT or len(data) > 65536:
                raise MarketDataError("unexpected WebSocket frame")
            payload = json.loads(data)
            if not isinstance(payload, dict):
                raise MarketDataError("stream payload is not an object")
            if provider == "binance" and payload.get("id") == 1:
                if payload.get("result", object()) is not None:
                    raise MarketDataError("Binance subscription rejected")
                acknowledged = True
                continue
            if provider == "bybit" and payload.get("op") == "subscribe":
                if payload.get("success") is not True:
                    raise MarketDataError("Bybit subscription rejected")
                acknowledged = True
                continue
            if provider == "bybit" and payload.get("op") in ("ping", "pong"):
                continue
            if not acknowledged:
                raise MarketDataError("market event before subscription acknowledgement")
            observed = datetime.now(timezone.utc)
            if provider == "binance":
                event = parse_kline(payload, SYMBOLS, observed)
                item = (event.symbol, event.candle, event.closed,
                        observed.timestamp() * 1000 - payload["E"])
            else:
                item = _bybit_event(payload, observed)
            events.put_nowait((provider, item))
    except (OSError, RuntimeError, ValueError, TypeError, queue.Full,
            websocket.WebSocketException) as exc:
        if not stop.is_set():
            try:
                events.put_nowait(("error", f"{provider}: {type(exc).__name__}: {exc}"))
            except queue.Full:
                stop.set()
    finally:
        if connection is not None:
            connection.close()


def observe(duration_limit=480):
    if not 360 <= duration_limit <= 900:
        raise ValueError("duration limit must be between 360 and 900 seconds")
    events = queue.Queue(maxsize=4096)
    stop = threading.Event()
    workers = [threading.Thread(target=_reader, args=(provider, events, stop), daemon=True)
               for provider in ("binance", "bybit")]
    observation = Observation()
    started_at = datetime.now(timezone.utc)
    started = time.monotonic()
    error = None
    gate_passed = False
    for worker in workers:
        worker.start()
    try:
        while time.monotonic() - started < duration_limit:
            if stop.is_set():
                error = "observation buffer overflowed"
                break
            try:
                provider, item = events.get(timeout=1)
            except queue.Empty:
                if any(not worker.is_alive() for worker in workers):
                    error = "stream worker stopped unexpectedly"
                    break
                continue
            if provider == "error":
                error = item
                break
            observation.add(provider, *item)
            summary = observation.summary(time.monotonic() - started, datetime.now(timezone.utc))
            if summary["passed"] and events.empty() and all(worker.is_alive() for worker in workers):
                gate_passed = True
                break
    except MarketDataError as exc:
        error = str(exc)
    finally:
        stop.set()
        for worker in workers:
            worker.join(timeout=8)
        if any(worker.is_alive() for worker in workers):
            error = "stream worker did not stop cleanly"
    if not gate_passed and error is None:
        error = "required observations not achieved before deadline"
    result = observation.summary(time.monotonic() - started, datetime.now(timezone.utc))
    result.update({
        "started_at_utc": started_at.isoformat(),
        "completed_at_utc": datetime.now(timezone.utc).isoformat(),
        "sources": {"binance": MARKET_DATA_URL, "bybit": BYBIT_URL},
        "disconnects": (0 if error is None else 1 if "disconnected" in error.lower() else None),
        "reconnects": 0, "error": error,
        "paper_execution": False,
    })
    result["passed"] = bool(result["passed"] and gate_passed and error is None)
    encoded = json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    result["report_sha256"] = hashlib.sha256(encoded).hexdigest()
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration-limit", type=int, default=480)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    if not 360 <= args.duration_limit <= 900:
        parser.error("--duration-limit must be between 360 and 900 seconds")
    with args.report.open("x", encoding="utf-8") as handle:
        result = observe(args.duration_limit)
        json.dump(result, handle, indent=2, allow_nan=False)
        handle.write("\n")
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
