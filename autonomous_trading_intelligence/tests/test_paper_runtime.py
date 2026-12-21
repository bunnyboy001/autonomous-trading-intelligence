import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from autonomous_trading.live_feed import CandleStore, LiveCandleCollector
from autonomous_trading.market_data import Candle
from autonomous_trading.paper_execution import PaperBroker
from autonomous_trading.trade_store import TradeStore
from autonomous_trading.engine import PaperTradingEngine
from autonomous_trading.portfolio_risk import InstrumentSpec
from autonomous_trading.paper_runtime import PaperMarketRuntime, build_paper_runtime


class FakeProvider:
    def __init__(self, candles, last_price=100.0):
        self.candles = tuple(candles)
        self.last_price = last_price
    def fetch_klines(self, symbol, interval, limit):
        return self.candles[-limit:]
    def fetch_last_price(self, symbol):
        return self.last_price


class PaperRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "runtime.sqlite"
        self.now = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        self.candles = []
        price = 100.0
        for i in range(100):
            ts = self.now - timedelta(minutes=100-i)
            close = price + (0.08 if i % 3 else -0.02)
            self.candles.append(Candle(ts, price, max(price, close)+0.1,
                                       min(price, close)-0.1, close, 10.0))
            price = close
        self.spec = InstrumentSpec("BTCUSDT", 1.0, 0.01, 0.001, 0.001, 10.0,
                                   fee_rate=0.0005, slippage_rate=0.0002)

    def make_runtime(self, provider=None):
        candles = CandleStore(self.db)
        trades = TradeStore(self.db)
        broker = PaperBroker()
        engine = PaperTradingEngine(broker, trades, instrument_specs={"BTCUSDT": self.spec})
        collector = LiveCandleCollector(candles, provider or FakeProvider(self.candles),
                                        clock=lambda: self.now)
        return PaperMarketRuntime(collector, candles, engine, ["BTCUSDT"],
                                  interval="1m", history_limit=500, minimum_history=80)

    def test_runtime_warms_up_and_records_feed_without_forcing_trade(self):
        runtime = self.make_runtime()
        cycle = runtime.run_once()
        self.assertTrue(cycle.paper_only)
        self.assertEqual(cycle.open_positions, 0)
        self.assertEqual(cycle.paper_equity, 10_000.0)
        self.assertEqual(len(cycle.feed), 1)
        self.assertTrue(cycle.feed[0].healthy)

    def test_duplicate_completed_candle_is_not_processed_twice(self):
        runtime = self.make_runtime()
        runtime.run_once()
        cycle = runtime.run_once()
        self.assertEqual(cycle.symbols[0].decision, "no_new_completed_candle")

    def test_forward_fill_uses_subsequent_ticker_and_skips_partial_entry_bar(self):
        from unittest.mock import patch
        from autonomous_trading.decision import Decision
        from autonomous_trading.models import Side, TradeIdea

        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        history = []
        price = 100.0
        for i in range(100):
            ts = now - timedelta(minutes=100-i)
            close = price + (0.03 if i % 2 else -0.01)
            history.append(Candle(ts, price, max(price, close)+0.1,
                                  min(price, close)-0.1, close, 20.0))
            price = close
        provider = FakeProvider(history, last_price=105.0)
        candle_store = CandleStore(self.db)
        trade_store = TradeStore(self.db)
        broker = PaperBroker()
        engine = PaperTradingEngine(broker, trade_store, instrument_specs={"BTCUSDT": self.spec})
        collector = LiveCandleCollector(candle_store, provider,
                                        clock=lambda: now + timedelta(seconds=30))
        runtime = PaperMarketRuntime(collector, candle_store, engine, ["BTCUSDT"],
                                     interval="1m", history_limit=500, minimum_history=80)
        idea = TradeIdea("BTCUSDT", Side.LONG, 100, 98, 104, .9)
        with patch("autonomous_trading.paper_runtime.make_decision",
                   return_value=Decision(idea, "trending_up", "test signal")):
            initial = runtime.run_once()
            self.assertEqual(initial.open_positions, 0)
            self.assertIn("awaiting", initial.symbols[0].decision)
            provider.candles = tuple(history + [Candle(now, 105, 106, 104, 105, 50)])
            collector.clock = lambda: now + timedelta(minutes=1, seconds=30)
            with patch("autonomous_trading.paper_execution.datetime", wraps=datetime) as broker_clock:
                broker_clock.now.return_value = now + timedelta(minutes=1, seconds=30)
                first = runtime.run_once()
        self.assertEqual(first.open_positions, 1)
        order = broker.open_orders[0]
        self.assertGreater(order.entry_price, 105.0)  # entry slippage applied to live ticker snapshot

        # A candle that began before the fill cannot be used to manage it.
        entry_bar = Candle(now + timedelta(minutes=1), 105, 120, 90, 110, 50)
        provider.candles = provider.candles + (entry_bar,)
        collector.clock = lambda: now + timedelta(minutes=2, seconds=30)
        with patch("autonomous_trading.paper_runtime.make_decision",
                   return_value=Decision(None, "range_or_neutral", "no setup")):
            runtime.run_once()
        self.assertEqual(len(broker.open_orders), 1)

        # A later completed candle is eligible to manage the existing order.
        next_bar = Candle(now + timedelta(minutes=2), 110, 115, 109, 112, 40)
        provider.candles = provider.candles + (next_bar,)
        collector.clock = lambda: now + timedelta(minutes=3, seconds=30)
        with patch("autonomous_trading.paper_runtime.make_decision",
                   return_value=Decision(None, "range_or_neutral", "no setup")):
            runtime.run_once()
        self.assertEqual(len(broker.open_orders), 0)
        self.assertEqual(trade_store.list_orders()[0]["exit_reason"], "target")

    def test_runtime_cursor_survives_reconstruction(self):
        first = self.make_runtime()
        first.run_once()
        second = self.make_runtime()
        cycle = second.run_once()
        self.assertEqual(cycle.symbols[0].decision, "no_new_completed_candle")

    def test_runtime_refuses_restart_with_unrestored_open_paper_order(self):
        from autonomous_trading.models import Side, TradeIdea
        store = TradeStore(self.db)
        broker = PaperBroker(fee_rate=0, slippage_rate=0)
        store.save(broker.open_position(TradeIdea("BTCUSDT", Side.LONG, 100, 98, 104, .9), 1))
        with self.assertRaisesRegex(RuntimeError, "Paper order history exists"):
            build_paper_runtime(str(self.db), ["BTCUSDT"], {"BTCUSDT": self.spec})

    def test_runtime_refuses_restart_with_closed_paper_order(self):
        from autonomous_trading.models import Side, TradeIdea
        store = TradeStore(self.db)
        broker = PaperBroker(fee_rate=0, slippage_rate=0)
        broker.open_position(TradeIdea("BTCUSDT", Side.LONG, 100, 98, 104, .9), 1)
        store.save(broker.process_bar("BTCUSDT", 105, 99, 104)[0])
        with self.assertRaisesRegex(RuntimeError, "Paper order history exists"):
            build_paper_runtime(str(self.db), ["BTCUSDT"], {"BTCUSDT": self.spec})

    def test_missing_ticker_cannot_open_from_candle_close(self):
        from unittest.mock import patch
        from autonomous_trading.decision import Decision
        from autonomous_trading.models import Side, TradeIdea

        provider = FakeProvider(self.candles)
        provider.fetch_last_price = None
        runtime = self.make_runtime(provider)
        runtime.run_once()
        self.now += timedelta(minutes=1)
        provider.candles += (Candle(self.now - timedelta(minutes=1), 100, 101, 99, 100, 10),)
        idea = TradeIdea("BTCUSDT", Side.LONG, 100, 98, 104, .9)
        with patch("autonomous_trading.paper_runtime.make_decision",
                   return_value=Decision(idea, "trending_up", "test signal")):
            result = runtime.run_once()
        self.assertIn("ticker_unavailable", result.symbols[0].decision)
        self.assertEqual(result.open_positions, 0)

    def test_missed_candles_halt_without_advancing_cursor(self):
        from unittest.mock import patch
        provider = FakeProvider(self.candles)
        runtime = self.make_runtime(provider)
        runtime.run_once()
        cursor = runtime.candle_store.get_runtime_cursor("BTCUSDT", "1m")
        self.now += timedelta(minutes=3)
        provider.candles += tuple(
            Candle(self.now - timedelta(minutes=i), 100, 101, 99, 100, 10)
            for i in (3, 2, 1)
        )
        with patch("autonomous_trading.paper_runtime.make_decision") as decide:
            result = runtime.run_once()
        decide.assert_not_called()
        self.assertIn("missed_candles", result.symbols[0].decision)
        self.assertEqual(runtime.candle_store.get_runtime_cursor("BTCUSDT", "1m"), cursor)

    def test_missing_instrument_metadata_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "specifications required"):
            build_paper_runtime(str(self.db), ["BTCUSDT"], {})

    def test_unhealthy_feed_never_reaches_strategy_execution(self):
        old = [Candle(self.now - timedelta(hours=1), 100, 101, 99, 100, 10)]
        runtime = self.make_runtime(FakeProvider(old))
        cycle = runtime.run_once()
        self.assertFalse(cycle.feed[0].healthy)
        self.assertIn("feed_unhealthy", cycle.symbols[0].decision)
        self.assertEqual(cycle.open_positions, 0)


if __name__ == "__main__":
    unittest.main()
