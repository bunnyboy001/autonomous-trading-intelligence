import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import websocket

from autonomous_trading.binance_stream import (
    BinanceKlineStream, KlineEvent, MARKET_DATA_URL, WebSocketCandleCollector, parse_kline,
)
from autonomous_trading.engine import PaperTradingEngine
from autonomous_trading.live_feed import CandleStore, LiveCandleCollector
from autonomous_trading.market_data import Candle
from autonomous_trading.paper_execution import PaperBroker
from autonomous_trading.paper_runtime import PaperMarketRuntime
from autonomous_trading.portfolio_risk import InstrumentSpec
from autonomous_trading.providers import BinancePublicData, MarketDataError
from autonomous_trading.trade_store import TradeStore


NOW = datetime(2026, 12, 22, 12, 3, 5, tzinfo=timezone.utc)


def event(symbol="BTCUSDT", start=NOW.replace(minute=2, second=0), closed=True):
    timestamp = int(start.timestamp() * 1000)
    return {
        "e": "kline", "E": int(NOW.timestamp() * 1000), "s": symbol,
        "k": {"t": timestamp, "T": timestamp + 59999, "s": symbol, "i": "1m",
              "o": "100", "h": "101", "l": "99", "c": "100", "v": "10",
              "x": closed},
    }


class FakeRest:
    provider_name = BinancePublicData.provider_name

    def __init__(self, candles):
        self.candles = candles

    def fetch_klines(self, symbol, interval, limit):
        return tuple(self.candles[-limit:])

    def fetch_last_price(self, symbol):
        return 100.0


class FakeConnection:
    def __init__(self, messages):
        self.messages = iter(messages)
        self.sent = []
        self.closed = False
        self.pings = 0

    def settimeout(self, value):
        pass

    def send(self, value):
        self.sent.append(json.loads(value))

    def recv_data(self, control_frame=False):
        try:
            return websocket.ABNF.OPCODE_TEXT, json.dumps(next(self.messages))
        except StopIteration:
            raise websocket.WebSocketConnectionClosedException("test disconnect")

    def close(self):
        self.closed = True

    def ping(self):
        self.pings += 1


class BinanceStreamTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "stream.sqlite"
        self.history = [
            Candle(NOW.replace(second=0) - timedelta(minutes=101-i), 100, 101, 99, 100, 10)
            for i in range(100)
        ]
        self.store = CandleStore(self.db)
        self.rest = FakeRest(self.history)
        self.clock = lambda: NOW

    def ready_stream(self, symbols=("BTCUSDT",)):
        stream = BinanceKlineStream(symbols, clock=self.clock, monotonic=lambda: 10.0)
        stream.connected = True
        stream.last_seen = {symbol: 10.0 for symbol in symbols}
        return stream

    def warmup(self, symbols=("BTCUSDT",)):
        cycles = LiveCandleCollector(self.store, self.rest, clock=self.clock).collect_once(
            symbols, "1m", 100
        )
        self.assertTrue(all(c.healthy for c in cycles))
        for symbol in symbols:
            self.store.set_runtime_cursor(symbol, "1m", self.history[-1].timestamp)

    def test_parser_validates_closed_flag_identity_times_and_values(self):
        parsed = parse_kline(event(), ("BTCUSDT",), NOW)
        self.assertTrue(parsed.closed)
        self.assertEqual(parsed.candle.timestamp, NOW.replace(minute=2, second=0))
        forming = event(start=NOW.replace(second=0), closed=False)
        self.assertFalse(parse_kline(forming, ("BTCUSDT",), NOW).closed)
        for mutation in (
            lambda p: p["k"].update(x="true"),
            lambda p: p["k"].update(s="ETHUSDT"),
            lambda p: p["k"].update(T=p["k"]["T"] + 1),
            lambda p: p["k"].update(c="nan"),
            lambda p: p.update(E=p["E"] - 60000),
        ):
            payload = event()
            mutation(payload)
            with self.subTest(payload=payload), self.assertRaises(MarketDataError):
                parse_kline(payload, ("BTCUSDT",), NOW)
        with self.assertRaises(MarketDataError):
            parse_kline(event(start=NOW.replace(second=0)), ("BTCUSDT",), NOW)

    def test_reader_queues_closed_events_only_after_subscription(self):
        forming = event(start=NOW.replace(second=0), closed=False)
        connection = FakeConnection([
            {"result": None, "id": 1}, forming, event(), event("ETHUSDT"),
        ])
        stream = BinanceKlineStream(
            ("BTCUSDT", "ETHUSDT"), max_attempts=1,
            connect=lambda *a, **k: connection, clock=self.clock,
        )
        stream._run()
        self.assertEqual(stream.events.qsize(), 2)
        self.assertEqual([stream.events.get().symbol, stream.events.get().symbol],
                         ["BTCUSDT", "ETHUSDT"])
        self.assertEqual(connection.sent[0]["method"], "SUBSCRIBE")
        self.assertTrue(connection.closed)
        self.assertFalse(stream.status("BTCUSDT")[0])

    def test_reconnects_are_bounded_with_backoff(self):
        attempts, waits = [], []
        stream = BinanceKlineStream(("BTCUSDT",), max_attempts=3, jitter=lambda: .5)

        def fail(*args, **kwargs):
            attempts.append(1)
            raise OSError("offline")

        stream.connect = fail
        with patch.object(stream.stop_event, "wait", side_effect=lambda delay: waits.append(delay)):
            stream._run()
        self.assertEqual(len(attempts), 3)
        self.assertEqual(waits, [0.5, 1.0])
        self.assertIn("exhausted", stream.error)
        self.assertFalse(stream.status("BTCUSDT")[0])

    def test_idle_socket_sends_ping_and_handles_control_frame(self):
        clock = [0.0]

        class HeartbeatConnection(FakeConnection):
            calls = 0

            def recv_data(self, control_frame=False):
                self.calls += 1
                if self.calls == 1:
                    return websocket.ABNF.OPCODE_TEXT, '{"result": null, "id": 1}'
                if self.calls == 2:
                    clock[0] = 21
                    raise websocket.WebSocketTimeoutException("idle")
                if self.calls == 3:
                    return websocket.ABNF.OPCODE_PING, b"heartbeat"
                raise websocket.WebSocketConnectionClosedException("done")

        connection = HeartbeatConnection([])
        stream = BinanceKlineStream(
            ("BTCUSDT",), max_attempts=1, connect=lambda *a, **k: connection,
            monotonic=lambda: clock[0],
        )
        stream._run()
        self.assertEqual(connection.pings, 1)
        self.assertTrue(connection.closed)

    def test_overflow_fails_closed_instead_of_dropping_silently(self):
        connection = FakeConnection([{"result": None, "id": 1}, event(), event()])
        stream = BinanceKlineStream(
            ("BTCUSDT",), queue_size=1, max_attempts=3,
            connect=lambda *a, **k: connection, clock=self.clock,
        )
        stream._run()
        self.assertEqual(stream.events.qsize(), 1)
        self.assertIn("overflow", stream.error)
        self.assertFalse(stream.status("BTCUSDT")[0])

    def test_queue_drains_one_closed_candle_at_a_time_and_checksums(self):
        symbols = ("BTCUSDT", "ETHUSDT")
        self.warmup(symbols)
        stream = self.ready_stream(symbols)
        for symbol in symbols:
            stream.events.put(parse_kline(event(symbol), symbols, NOW))
        collector = WebSocketCandleCollector(
            self.store, stream, self.rest, clock=self.clock, wait_seconds=0
        )
        first = collector.collect_once(symbols, limit=100)
        self.assertTrue(all(c.healthy for c in first))
        self.assertEqual(first[0].inserted, 1)
        self.assertEqual(stream.events.qsize(), 1)
        self.store.set_runtime_cursor(
            "BTCUSDT", "1m", self.store.load("BTCUSDT", "1m")[-1].timestamp
        )
        second = collector.collect_once(symbols, limit=100)
        self.assertEqual(second[1].inserted, 1)
        self.assertEqual(len(second[1].data_sha256), 64)
        self.assertEqual(second[1].provider, "Binance public spot WebSocket kline")
        self.assertEqual(self.store.get_source("ETHUSDT", "1m"), self.rest.provider_name)
        with self.store._connect() as db:
            observations = db.execute(
                "SELECT symbol, provider, data_sha256 FROM candle_observations ORDER BY symbol"
            ).fetchall()
        self.assertEqual([row[0] for row in observations], list(symbols))
        self.assertTrue(all(row[1] == second[1].provider and len(row[2]) == 64
                            for row in observations))

    def test_market_only_endpoint_is_recorded_with_candle(self):
        self.warmup()
        stream = BinanceKlineStream(
            ("BTCUSDT",), clock=self.clock, monotonic=lambda: 10.0,
            market_data_endpoint=True,
        )
        stream.connected = True
        stream.last_seen = {"BTCUSDT": 10.0}
        stream.events.put(parse_kline(event(), ("BTCUSDT",), NOW))
        collector = WebSocketCandleCollector(
            self.store, stream, self.rest, clock=self.clock, wait_seconds=0
        )
        result = collector.collect_once(("BTCUSDT",), limit=100)[0]
        self.assertTrue(result.healthy)
        with self.store._connect() as db:
            provider = db.execute(
                "SELECT provider FROM candle_observations WHERE symbol='BTCUSDT'"
            ).fetchone()[0]
        self.assertIn(MARKET_DATA_URL, provider)
        self.assertEqual(result.provider, provider)

    def test_market_only_endpoint_is_used_for_stream_connection(self):
        connection = FakeConnection([{"result": None, "id": 1}])
        with patch("autonomous_trading.binance_stream.websocket.create_connection",
                   return_value=connection) as connect:
            stream = BinanceKlineStream(("BTCUSDT",), max_attempts=1,
                                        market_data_endpoint=True)
            stream._run()
        self.assertEqual(connect.call_args.args[0], MARKET_DATA_URL)
        self.assertEqual(connect.call_args.kwargs["http_no_proxy"], ["data-stream.binance.vision"])
        self.assertTrue(connection.closed)

    def test_one_stale_symbol_blocks_all_symbols_for_resynchronization(self):
        symbols = ("BTCUSDT", "ETHUSDT")
        self.warmup(symbols)
        stream = self.ready_stream(symbols)
        stream.generation = 1
        stream.last_seen["ETHUSDT"] = -100
        collector = WebSocketCandleCollector(
            self.store, stream, self.rest, clock=self.clock, wait_seconds=0
        )
        collector.synced_generation = 1
        result = collector.collect_once(symbols, limit=100)
        self.assertTrue(all(not cycle.healthy and cycle.state == "RESYNCHRONIZING"
                            for cycle in result))

    def test_duplicates_gaps_stale_and_disconnect_fail_closed(self):
        self.warmup()
        stream = self.ready_stream()
        collector = WebSocketCandleCollector(
            self.store, stream, self.rest, clock=self.clock, wait_seconds=0
        )
        old = self.history[-1]
        stream.events.put(KlineEvent("BTCUSDT", old, True))
        self.assertTrue(collector.collect_once(["BTCUSDT"], limit=100)[0].healthy)
        stream.events.put(KlineEvent("BTCUSDT", Candle(old.timestamp, 100, 102, 99, 100, 10), True))
        result = collector.collect_once(["BTCUSDT"], limit=100)[0]
        self.assertFalse(result.healthy)
        self.assertIn("duplicate", result.message)
        self.assertIsNotNone(collector.pending)

        gap_stream = self.ready_stream()
        gap_stream.events.put(KlineEvent(
            "BTCUSDT", Candle(NOW.replace(second=0), 100, 101, 99, 100, 10), True
        ))
        later = lambda: NOW + timedelta(minutes=1)
        gap_collector = WebSocketCandleCollector(
            self.store, gap_stream, self.rest, clock=later, wait_seconds=0
        )
        self.assertFalse(gap_collector.collect_once(["BTCUSDT"], limit=100)[0].healthy)
        self.assertEqual(self.store.load("BTCUSDT", "1m")[-1], old)
        gap_stream.last_seen["BTCUSDT"] = -100
        self.assertIn("fresh", gap_stream.status("BTCUSDT")[1])
        gap_stream.connected = False
        self.assertFalse(gap_stream.status("BTCUSDT")[0])

    def test_disconnected_pending_event_is_not_discarded(self):
        self.warmup()
        stream = self.ready_stream()
        stream.events.put(parse_kline(event(), ("BTCUSDT",), NOW))
        stream.connected = False
        collector = WebSocketCandleCollector(
            self.store, stream, self.rest, clock=self.clock, wait_seconds=0
        )
        self.assertFalse(collector.collect_once(["BTCUSDT"], limit=100)[0].healthy)
        self.assertIsNotNone(collector.pending)
        stream.connected = True
        self.assertTrue(collector.collect_once(["BTCUSDT"], limit=100)[0].healthy)
        self.assertIsNone(collector.pending)

    def test_observation_write_failure_preserves_pending_event(self):
        self.warmup()
        stream = self.ready_stream()
        stream.events.put(parse_kline(event(), ("BTCUSDT",), NOW))
        collector = WebSocketCandleCollector(
            self.store, stream, self.rest, clock=self.clock, wait_seconds=0
        )
        with patch.object(self.store, "record_observation", side_effect=OSError("disk error")):
            with self.assertRaisesRegex(OSError, "disk error"):
                collector.collect_once(["BTCUSDT"], limit=100)
        self.assertIsNotNone(collector.pending)
        self.assertTrue(collector.collect_once(["BTCUSDT"], limit=100)[0].healthy)
        self.assertIsNone(collector.pending)
        with self.store._connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM candle_observations").fetchone()[0], 1)

    def test_forming_event_cannot_enter_pipeline_even_if_enqueued(self):
        self.warmup()
        stream = self.ready_stream()
        stream.events.put(KlineEvent("BTCUSDT", self.history[-1], False))
        collector = WebSocketCandleCollector(
            self.store, stream, self.rest, clock=self.clock, wait_seconds=0
        )
        result = collector.collect_once(["BTCUSDT"], limit=100)[0]
        self.assertFalse(result.healthy)
        self.assertIn("Forming candle", result.message)
        self.assertEqual(self.store.load("BTCUSDT", "1m"), tuple(self.history))

    def test_rest_warmup_and_forming_messages_cannot_create_decisions(self):
        spec = InstrumentSpec("BTCUSDT", 1.0, .01, .001, .001, 10.0)
        engine = PaperTradingEngine(PaperBroker(), TradeStore(self.db),
                                    instrument_specs={"BTCUSDT": spec})
        warmup = LiveCandleCollector(self.store, self.rest, clock=self.clock)
        self.assertTrue(warmup.collect_once(["BTCUSDT"], "1m", 100)[0].healthy)
        stream = self.ready_stream()
        collector = WebSocketCandleCollector(
            self.store, stream, self.rest, clock=self.clock, wait_seconds=0
        )
        runtime = PaperMarketRuntime(collector, self.store, engine, ["BTCUSDT"])
        with patch("autonomous_trading.paper_runtime.make_decision") as decide:
            result = runtime.run_once()
        decide.assert_not_called()
        self.assertFalse(result.feed[0].healthy)
        self.assertIsNone(self.store.get_runtime_cursor("BTCUSDT", "1m"))
        self.assertEqual(runtime.trade_store.list_decisions(), [])

    def test_rest_warmup_cannot_advance_a_restart_cursor_without_stream_event(self):
        spec = InstrumentSpec("BTCUSDT", 1.0, .01, .001, .001, 10.0)
        engine = PaperTradingEngine(PaperBroker(), TradeStore(self.db),
                                    instrument_specs={"BTCUSDT": spec})
        warmup = LiveCandleCollector(self.store, self.rest, clock=self.clock)
        self.assertTrue(warmup.collect_once(["BTCUSDT"], "1m", 100)[0].healthy)
        cursor = self.history[-2].timestamp.isoformat()
        engine.persist_runtime_state(cursor=("BTCUSDT", "1m", cursor))
        collector = WebSocketCandleCollector(
            self.store, self.ready_stream(), self.rest, clock=self.clock, wait_seconds=0
        )
        runtime = PaperMarketRuntime(collector, self.store, engine, ["BTCUSDT"])
        with patch("autonomous_trading.paper_runtime.make_decision") as decide:
            result = runtime.run_once()
        decide.assert_not_called()
        self.assertFalse(result.feed[0].healthy)
        self.assertEqual(self.store.get_runtime_cursor("BTCUSDT", "1m").isoformat(), cursor)

    def test_synthetic_stream_event_reaches_paper_risk_and_execution(self):
        from autonomous_trading.decision import Decision
        from autonomous_trading.models import Side, TradeIdea

        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        minute = now
        history = [
            Candle(minute - timedelta(minutes=101-i), 100, 101, 99, 100, 10)
            for i in range(100)
        ]
        rest = FakeRest(history)
        spec = InstrumentSpec("BTCUSDT", 1.0, .01, .001, .001, 10.0)
        engine = PaperTradingEngine(PaperBroker(), TradeStore(self.db),
                                    instrument_specs={"BTCUSDT": spec})
        warmup = LiveCandleCollector(self.store, rest, clock=lambda: now)
        self.assertTrue(warmup.collect_once(["BTCUSDT"], "1m", 100)[0].healthy)
        engine.persist_runtime_state(cursor=("BTCUSDT", "1m", history[-1].timestamp.isoformat()))
        stream = BinanceKlineStream(("BTCUSDT",), monotonic=lambda: 10.0)
        stream.connected = True
        stream.last_seen["BTCUSDT"] = 10.0
        collector = WebSocketCandleCollector(
            self.store, stream, rest, clock=lambda: now, wait_seconds=0
        )
        runtime = PaperMarketRuntime(collector, self.store, engine, ["BTCUSDT"])
        payload = event(start=minute - timedelta(minutes=1))
        payload["E"] = int(now.timestamp() * 1000)
        stream.events.put(parse_kline(payload, ("BTCUSDT",), now))
        idea = TradeIdea("BTCUSDT", Side.LONG, 100, 98, 104, .9)
        with patch("autonomous_trading.paper_runtime.make_decision",
                   return_value=Decision(idea, "trending_up", "synthetic")):
            result = runtime.run_once()
        self.assertTrue(result.symbols[0].event.accepted)
        self.assertEqual(len(runtime.engine.broker.open_orders), 1)
        self.assertEqual(runtime.trade_store.list_decisions()[0]["outcome"], "accepted")

    def test_restart_does_not_repeat_a_completed_candle_decision(self):
        from autonomous_trading.decision import Decision

        spec = InstrumentSpec("BTCUSDT", 1.0, .01, .001, .001, 10.0)
        engine = PaperTradingEngine(PaperBroker(), TradeStore(self.db),
                                    instrument_specs={"BTCUSDT": spec})
        self.warmup()
        engine.persist_runtime_state()
        stream = self.ready_stream()
        collector = WebSocketCandleCollector(
            self.store, stream, self.rest, clock=self.clock, wait_seconds=0
        )
        runtime = PaperMarketRuntime(collector, self.store, engine, ["BTCUSDT"])
        stream.events.put(parse_kline(event(), ("BTCUSDT",), NOW))
        with patch("autonomous_trading.paper_runtime.make_decision",
                   return_value=Decision(None, "neutral", "synthetic")):
            runtime.run_once()
        self.assertEqual(len(runtime.trade_store.list_decisions()), 1)
        restarted = PaperTradingEngine(PaperBroker(), TradeStore(self.db),
                                       instrument_specs={"BTCUSDT": spec})
        runtime2 = PaperMarketRuntime(collector, self.store, restarted, ["BTCUSDT"])
        stream.events.put(parse_kline(event(), ("BTCUSDT",), NOW))
        with patch("autonomous_trading.paper_runtime.make_decision") as decide:
            result = runtime2.run_once()
        decide.assert_not_called()
        self.assertEqual(result.symbols[0].decision, "no_new_completed_candle")
        self.assertEqual(len(runtime2.trade_store.list_decisions()), 1)


if __name__ == "__main__":
    unittest.main()
