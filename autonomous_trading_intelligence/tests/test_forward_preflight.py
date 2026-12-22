"""Synthetic test messages: never evidence of live market data."""
from datetime import datetime, timedelta, timezone
from queue import Queue
from threading import Event
from unittest.mock import MagicMock, patch

import pytest
import websocket

from autonomous_trading.binance_stream import (
    BinanceKlineStream, MARKET_DATA_HOST, MARKET_DATA_URL, SYMBOLS,
)
from autonomous_trading.forward_preflight import Observation, _bybit_event, _reader, observe
from autonomous_trading.market_data import Candle
from autonomous_trading.providers import MarketDataError


START = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)


def candle(offset=0, price=100):
    return Candle(START + timedelta(minutes=offset), price, price + 2, price - 1, price + 1, 10)


def test_five_consecutive_comparisons_and_five_minutes_required():
    observation = Observation()
    for symbol in SYMBOLS:
        for provider in ("binance", "bybit"):
            observation.add(provider, symbol, candle(), False, 10)
            for offset in range(5):
                observation.add(provider, symbol, candle(offset), True, 20)
    assert not observation.summary(299)["passed"]
    result = observation.summary(300)
    assert result["passed"]
    assert all(len(market["compared_timestamps_utc"]) == 5
               for market in result["markets"].values())
    assert not observation.summary(300, START + timedelta(minutes=10))["passed"]
    assert observation.summary(300, START + timedelta(minutes=6))["passed"]


def test_duplicates_are_ignored_conflicts_and_gaps_are_rejected():
    observation = Observation()
    observation.add("binance", "BTCUSDT", candle(), True, 10)
    observation.add("binance", "BTCUSDT", candle(), True, 10)
    assert observation.duplicates == 1
    with pytest.raises(MarketDataError, match="conflicting duplicate"):
        observation.add("binance", "BTCUSDT", candle(price=110), True, 10)
    with pytest.raises(MarketDataError, match="missing or out-of-order"):
        observation.add("binance", "BTCUSDT", candle(2), True, 10)


def test_cross_exchange_price_conflict_fails_closed():
    observation = Observation()
    for symbol in SYMBOLS:
        for provider in ("binance", "bybit"):
            observation.add(provider, symbol, candle(), False, 10)
            for offset in range(5):
                observation.add(provider, symbol,
                                candle(offset, 110 if provider == "bybit" else 100), True, 10)
    assert not observation.summary(300)["passed"]


def bybit_payload(confirm=False):
    start = int(START.timestamp() * 1000)
    return {
        "topic": "kline.1.BTCUSDT",
        "ts": start + (60000 if confirm else 10000),
        "data": [{"start": start, "end": start + 59999, "interval": "1",
                  "open": "100", "high": "102", "low": "99", "close": "101",
                  "volume": "10", "confirm": confirm}],
    }


def test_bybit_confirmation_timestamp_and_symbol_validation():
    symbol, result, closed, _ = _bybit_event(bybit_payload(True), START + timedelta(seconds=61))
    assert symbol == "BTCUSDT" and result.timestamp == START and closed
    payload = bybit_payload()
    payload["data"][0]["confirm"] = "false"
    with pytest.raises(MarketDataError, match="close flag"):
        _bybit_event(payload, START + timedelta(seconds=10))
    payload = bybit_payload(True)
    payload["data"][0]["end"] -= 1
    with pytest.raises(MarketDataError, match="interval"):
        _bybit_event(payload, START + timedelta(seconds=61))
    with pytest.raises(MarketDataError, match="stale"):
        _bybit_event(bybit_payload(True), START + timedelta(minutes=3))
    payload = bybit_payload()
    payload["ts"] = int(START.timestamp() * 1000) + 60000
    with pytest.raises(MarketDataError, match="conflicts"):
        _bybit_event(payload, START + timedelta(seconds=60))


def test_subscription_rejection_and_disconnect_stop_observation():
    for frame, expected in (
        (b'{"op":"subscribe","success":false}', "subscription rejected"),
        (b'{"op":"subscribe","success":true}', "stream disconnected"),
    ):
        connection = MagicMock()
        connection.recv_data.side_effect = [
            (websocket.ABNF.OPCODE_TEXT, frame),
            (websocket.ABNF.OPCODE_CLOSE, b""),
        ]
        events = Queue()
        with patch("autonomous_trading.forward_preflight.websocket.create_connection",
                   return_value=connection):
            _reader("bybit", events, Event())
        provider, error = events.get_nowait()
        assert provider == "error" and expected in error
        connection.close.assert_called_once()


def test_market_data_stream_endpoint_is_opt_in():
    legacy = BinanceKlineStream()
    stream = BinanceKlineStream(market_data_endpoint=True)
    assert stream.host == MARKET_DATA_HOST and stream.url == MARKET_DATA_URL
    assert MARKET_DATA_URL in stream.observation_provider
    assert legacy.host != stream.host


def test_observation_gate_uses_both_readers_and_requires_clean_shutdown():
    latest = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(minutes=1)

    class SyntheticThread:
        def __init__(self, *, target, args, daemon):
            self.provider, self.events, self.stop = args
            self.joined = False

        def start(self):
            for symbol in SYMBOLS:
                row = Candle(latest, 100, 102, 99, 101, 10)
                self.events.put((self.provider, (symbol, row, False, 10)))
                for offset in range(4, -1, -1):
                    row = Candle(latest - timedelta(minutes=offset), 100, 102, 99, 101, 10)
                    self.events.put((self.provider, (symbol, row, True, 10)))

        def is_alive(self):
            return not self.joined

        def join(self, timeout):
            assert self.stop.is_set()
            self.joined = True

    ticks = iter([0] + [301] * 100)
    with patch("autonomous_trading.forward_preflight.threading.Thread", SyntheticThread), \
            patch("autonomous_trading.forward_preflight.time.monotonic", side_effect=lambda: next(ticks)):
        result = observe(360)
    assert result["passed"] and not result["paper_execution"]
    assert result["reconnects"] == 0 and result["disconnects"] == 0
    assert all(len(market["normalized_candle_sha256"]) == 5
               for market in result["markets"].values())
