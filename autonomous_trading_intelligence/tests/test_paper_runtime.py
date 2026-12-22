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
from autonomous_trading.paper_runtime import (
    PaperMarketRuntime, build_bybit_paper_runtime, build_paper_runtime,
)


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

    def test_runtime_persists_checksummed_daily_paper_report(self):
        runtime = self.make_runtime()
        cycle = runtime.run_once()
        report_date = self.now.date().isoformat()
        self.assertEqual(cycle.daily_report["execution_mode"], "paper_only")
        self.assertEqual(cycle.daily_report["feed"]["cycles"], 1)
        self.assertEqual(cycle.daily_report["feed"]["checksummed_responses"], 1)
        self.assertEqual(
            runtime.trade_store.get_daily_report(report_date), cycle.daily_report
        )
        self.assertEqual(
            runtime.trade_store.get_latest_daily_report(), cycle.daily_report
        )
        with runtime.trade_store._connect() as db:
            db.execute(
                "UPDATE paper_daily_reports SET payload='{}' WHERE report_date=?",
                (report_date,),
            )
        with self.assertRaisesRegex(RuntimeError, "checksum mismatch"):
            runtime.trade_store.get_daily_report(report_date)

    def test_bybit_builder_wires_public_provider_to_paper_runtime(self):
        from unittest.mock import patch
        from autonomous_trading.providers import BybitPublicData

        with patch.object(BybitPublicData, "fetch_instrument_spec", return_value=self.spec):
            runtime = build_bybit_paper_runtime(
                str(self.db), ["BTCUSDT"], interval="1m"
            )
        self.addCleanup(runtime.close)
        self.assertIsInstance(runtime.collector.provider, BybitPublicData)
        self.assertEqual(runtime.engine.instrument_specs["BTCUSDT"], self.spec)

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

    def test_synthetic_feed_to_order_survives_restart_without_duplicate_decision(self):
        from unittest.mock import patch
        from autonomous_trading.decision import Decision
        from autonomous_trading.models import Side, TradeIdea

        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        history = tuple(
            Candle(now - timedelta(minutes=100 - i), 100, 101, 99, 100, 10)
            for i in range(100)
        )
        provider = FakeProvider(history)
        runtime = build_paper_runtime(
            str(self.db), ["BTCUSDT"], {"BTCUSDT": self.spec}, provider=provider
        )
        runtime.collector.clock = lambda: now + timedelta(seconds=30)
        runtime.run_once()
        provider.candles += (Candle(now, 100, 101, 99, 100, 10),)
        runtime.collector.clock = lambda: now + timedelta(minutes=1, seconds=30)
        idea = TradeIdea("BTCUSDT", Side.LONG, 100, 98, 104, .9)
        with patch("autonomous_trading.paper_runtime.make_decision",
                   return_value=Decision(idea, "trending_up", "synthetic signal")):
            cycle = runtime.run_once()
        self.assertEqual(cycle.open_positions, 1)
        self.assertEqual(runtime.trade_store.list_decisions()[0]["outcome"], "accepted")
        runtime.close()

        restored = build_paper_runtime(
            str(self.db), ["BTCUSDT"], {"BTCUSDT": self.spec}, provider=provider
        )
        self.addCleanup(restored.close)
        self.assertEqual(len(restored.engine.broker.open_orders), 1)
        self.assertTrue(restored.engine.snapshot().mark_data_stale)
        restored.collector.clock = lambda: now + timedelta(minutes=1, seconds=30)
        repeated = restored.run_once()
        self.assertEqual(repeated.symbols[0].decision, "no_new_completed_candle")
        self.assertEqual(len(restored.trade_store.list_orders()), 1)
        self.assertEqual(len(restored.trade_store.list_decisions()), 1)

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
        with self.assertRaisesRegex(RuntimeError, "no recoverable engine snapshot"):
            build_paper_runtime(str(self.db), ["BTCUSDT"], {"BTCUSDT": self.spec})

    def test_runtime_refuses_restart_with_closed_paper_order(self):
        from autonomous_trading.models import Side, TradeIdea
        store = TradeStore(self.db)
        broker = PaperBroker(fee_rate=0, slippage_rate=0)
        broker.open_position(TradeIdea("BTCUSDT", Side.LONG, 100, 98, 104, .9), 1)
        store.save(broker.process_bar("BTCUSDT", 105, 99, 104)[0])
        with self.assertRaisesRegex(RuntimeError, "no recoverable engine snapshot"):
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

    def test_unhealthy_other_market_blocks_new_portfolio_risk(self):
        from unittest.mock import patch
        from autonomous_trading.decision import Decision
        from autonomous_trading.models import Side, TradeIdea

        class PartiallyOfflineProvider(FakeProvider):
            def fetch_klines(self, symbol, interval, limit):
                if symbol == "ETHUSDT":
                    raise RuntimeError("ETH feed unavailable")
                return super().fetch_klines(symbol, interval, limit)

        provider = PartiallyOfflineProvider(self.candles)
        store = CandleStore(self.db)
        engine = PaperTradingEngine(
            PaperBroker(), TradeStore(self.db), instrument_specs={"BTCUSDT": self.spec}
        )
        collector = LiveCandleCollector(store, provider, clock=lambda: self.now)
        runtime = PaperMarketRuntime(
            collector, store, engine, ["BTCUSDT", "ETHUSDT"], interval="1m"
        )
        runtime.run_once()
        self.now += timedelta(minutes=1)
        provider.candles += (Candle(self.now - timedelta(minutes=1), 100, 101, 99, 100, 10),)
        idea = TradeIdea("BTCUSDT", Side.LONG, 100, 98, 104, .9)
        with patch("autonomous_trading.paper_runtime.make_decision",
                   return_value=Decision(idea, "trending_up", "synthetic signal")):
            result = runtime.run_once()
        self.assertIn("portfolio_feed_unhealthy", result.symbols[0].decision)
        self.assertEqual(result.open_positions, 0)
        self.assertEqual(runtime.trade_store.list_decisions()[0]["outcome"], "skipped")

    def test_ticker_failure_immediately_invalidates_existing_mark(self):
        from autonomous_trading.models import Side, TradeIdea

        provider = FakeProvider(self.candles)
        runtime = self.make_runtime(provider)
        event = runtime.engine.consider(
            TradeIdea("BTCUSDT", Side.LONG, 100, 98, 104, .9), signal_key="synthetic"
        )
        self.assertTrue(event.accepted)
        self.assertFalse(runtime.engine.snapshot().mark_data_stale)
        provider.fetch_last_price = None
        runtime.run_once()
        self.assertTrue(runtime.engine.snapshot().mark_data_stale)
        report = runtime.trade_store.get_latest_daily_report()
        self.assertIsNone(report["equity"]["marked_equity"])
        self.assertIsNone(report["equity"]["daily_return_pct"])

    def test_missed_candles_in_other_market_block_new_risk(self):
        from unittest.mock import patch
        from autonomous_trading.decision import Decision
        from autonomous_trading.models import Side, TradeIdea

        class SplitProvider(FakeProvider):
            def __init__(self, history):
                super().__init__(history)
                self.by_symbol = {"BTCUSDT": tuple(history), "ETHUSDT": tuple(history)}

            def fetch_klines(self, symbol, interval, limit):
                return self.by_symbol[symbol][-limit:]

        provider = SplitProvider(self.candles)
        store = CandleStore(self.db)
        engine = PaperTradingEngine(
            PaperBroker(), TradeStore(self.db), instrument_specs={"BTCUSDT": self.spec}
        )
        collector = LiveCandleCollector(store, provider, clock=lambda: self.now)
        runtime = PaperMarketRuntime(
            collector, store, engine, ["BTCUSDT", "ETHUSDT"], interval="1m"
        )
        runtime.run_once()
        new_candle = Candle(self.now, 100, 101, 99, 100, 10)
        provider.by_symbol["BTCUSDT"] += (new_candle,)
        provider.by_symbol["ETHUSDT"] += (
            new_candle, Candle(self.now + timedelta(minutes=1), 100, 101, 99, 100, 10)
        )
        self.now += timedelta(minutes=2)
        idea = TradeIdea("BTCUSDT", Side.LONG, 100, 98, 104, .9)
        with patch("autonomous_trading.paper_runtime.make_decision",
                   return_value=Decision(idea, "trending_up", "synthetic signal")):
            result = runtime.run_once()
        self.assertIn("portfolio_data_not_ready", result.symbols[0].decision)
        self.assertIn("missed_candles", result.symbols[1].decision)
        self.assertEqual(result.open_positions, 0)

    def test_inconsistent_other_market_decision_blocks_new_risk(self):
        from unittest.mock import patch
        from autonomous_trading.decision import Decision
        from autonomous_trading.models import Side, TradeIdea

        provider = FakeProvider(self.candles)
        store = CandleStore(self.db)
        engine = PaperTradingEngine(
            PaperBroker(), TradeStore(self.db), instrument_specs={"BTCUSDT": self.spec}
        )
        collector = LiveCandleCollector(store, provider, clock=lambda: self.now)
        runtime = PaperMarketRuntime(
            collector, store, engine, ["BTCUSDT", "ETHUSDT"], interval="1m"
        )
        runtime.run_once()
        timestamp = self.now.isoformat()
        engine.persist_runtime_state(decision={
            "signal_key": f"ETHUSDT|1m|{timestamp}", "symbol": "ETHUSDT",
            "interval": "1m", "candle_timestamp": timestamp, "regime": "neutral",
            "outcome": "no_signal", "reason": "interrupted state",
            "recorded_at": timestamp,
        })
        provider.candles += (Candle(self.now, 100, 101, 99, 100, 10),)
        self.now += timedelta(minutes=1)
        idea = TradeIdea("BTCUSDT", Side.LONG, 100, 98, 104, .9)
        with patch("autonomous_trading.paper_runtime.make_decision",
                   return_value=Decision(idea, "trending_up", "synthetic signal")):
            result = runtime.run_once()
        self.assertIn("portfolio_data_not_ready", result.symbols[0].decision)
        self.assertIn("decision_already_persisted", result.symbols[1].decision)
        self.assertEqual(result.open_positions, 0)

    def test_post_bar_mark_persistence_failure_is_not_reported_as_ticker_failure(self):
        from unittest.mock import patch
        from autonomous_trading.decision import Decision
        from autonomous_trading.models import Side, TradeIdea

        provider = FakeProvider(self.candles)
        runtime = self.make_runtime(provider)
        runtime.run_once()
        self.assertTrue(runtime.engine.consider(
            TradeIdea("BTCUSDT", Side.LONG, 100, 98, 104, .9), signal_key="synthetic"
        ).accepted)
        provider.candles += (Candle(self.now, 100, 101, 99, 100, 10),)
        self.now += timedelta(minutes=1)
        with patch("autonomous_trading.paper_runtime.make_decision",
                   return_value=Decision(None, "neutral", "no signal")), \
             patch.object(runtime.engine, "update_mark",
                          side_effect=[None, RuntimeError("persistence failure")]):
            with self.assertRaisesRegex(RuntimeError, "persistence failure"):
                runtime.run_once()

    def test_restart_restores_open_order_equity_and_requires_fresh_mark(self):
        from autonomous_trading.models import Side, TradeIdea
        from autonomous_trading.paper_runtime import build_paper_runtime

        provider = FakeProvider(self.candles)
        first = build_paper_runtime(
            str(self.db), ["BTCUSDT"], {"BTCUSDT": self.spec},
            provider=provider,
        )
        event = first.engine.consider(
            TradeIdea("BTCUSDT", Side.LONG, 100, 98, 104, .9),
            strategy="trend_breakout", signal_key="BTCUSDT|1m|test-candle",
        )
        self.assertTrue(event.accepted)
        saved_equity = first.engine.broker.equity
        saved_risk = first.engine.snapshot().open_risk_amount
        saved_day_start = first.engine.snapshot().start_of_day_equity
        first.close()

        restored = build_paper_runtime(
            str(self.db), ["BTCUSDT"], {"BTCUSDT": self.spec},
            provider=provider,
        )
        self.addCleanup(restored.close)
        self.assertEqual(len(restored.engine.broker.open_orders), 1)
        self.assertAlmostEqual(restored.engine.broker.equity, saved_equity)
        self.assertAlmostEqual(restored.engine.snapshot().open_risk_amount, saved_risk)
        self.assertEqual(restored.engine.snapshot().start_of_day_equity, saved_day_start)
        self.assertTrue(restored.engine.snapshot().mark_data_stale)

    def test_runtime_single_runner_lock_rejects_second_owner(self):
        from autonomous_trading.paper_runtime import build_paper_runtime
        first = build_paper_runtime(
            str(self.db), ["BTCUSDT"], {"BTCUSDT": self.spec},
            provider=FakeProvider(self.candles),
        )
        self.addCleanup(first.close)
        with self.assertRaisesRegex(RuntimeError, "active owner"):
            build_paper_runtime(
                str(self.db), ["BTCUSDT"], {"BTCUSDT": self.spec},
                provider=FakeProvider(self.candles),
            )

    def test_restart_restores_closed_equity_daily_loss_and_decision_history(self):
        from autonomous_trading.models import Side, TradeIdea
        from autonomous_trading.paper_runtime import build_paper_runtime

        provider = FakeProvider(self.candles)
        runtime = build_paper_runtime(
            str(self.db), ["BTCUSDT"], {"BTCUSDT": self.spec}, provider=provider
        )
        for index in range(20):
            event = runtime.engine.consider(
                TradeIdea("BTCUSDT", Side.LONG, 100, 95, 110, .9),
                strategy="trend_breakout", signal_key=f"loss-{index}",
            )
            if not event.accepted:
                break
            runtime.engine.on_bar("BTCUSDT", 101, 94, 96)
        before = runtime.engine.snapshot()
        self.assertTrue(before.daily_loss_limit_reached)
        self.assertGreater(len(runtime.trade_store.list_orders()), 4)
        runtime.close()

        restored = build_paper_runtime(
            str(self.db), ["BTCUSDT"], {"BTCUSDT": self.spec}, provider=provider
        )
        self.addCleanup(restored.close)
        after = restored.engine.snapshot()
        self.assertAlmostEqual(after.equity, before.equity)
        self.assertAlmostEqual(after.realized_pnl_today, before.realized_pnl_today)
        self.assertEqual(after.start_of_day_equity, before.start_of_day_equity)
        self.assertTrue(after.daily_loss_limit_reached)

    def test_runtime_records_no_signal_decisions_with_processed_cursor(self):
        from unittest.mock import patch
        from autonomous_trading.decision import Decision
        runtime = self.make_runtime()
        runtime.run_once()
        self.now += timedelta(minutes=1)
        runtime.collector.provider.candles += (
            Candle(self.now - timedelta(minutes=1), 100, 101, 99, 100, 10),
        )
        with patch("autonomous_trading.paper_runtime.make_decision",
                   return_value=Decision(None, "range_or_neutral", "no eligible setup")):
            result = runtime.run_once()
        self.assertEqual(result.symbols[0].decision, "no eligible setup")
        decisions = runtime.trade_store.list_decisions()
        self.assertEqual(len(decisions), 1)
        self.assertEqual(decisions[0]["outcome"], "no_signal")
        self.assertEqual(
            runtime.candle_store.get_runtime_cursor("BTCUSDT", "1m").isoformat(),
            (self.now - timedelta(minutes=1)).isoformat(),
        )

    def test_configuration_change_fails_closed_on_restart(self):
        from autonomous_trading.paper_runtime import build_paper_runtime
        first = build_paper_runtime(
            str(self.db), ["BTCUSDT"], {"BTCUSDT": self.spec},
            provider=FakeProvider(self.candles),
        )
        first.close()
        with self.assertRaisesRegex(RuntimeError, "Starting equity differs"):
            build_paper_runtime(
                str(self.db), ["BTCUSDT"], {"BTCUSDT": self.spec},
                starting_equity=9_000, provider=FakeProvider(self.candles),
            )

    def test_midnight_baseline_lock_survives_restart_with_open_position(self):
        from autonomous_trading.models import Side, TradeIdea
        from autonomous_trading.paper_runtime import build_paper_runtime

        provider = FakeProvider(self.candles)
        first = build_paper_runtime(
            str(self.db), ["BTCUSDT"], {"BTCUSDT": self.spec}, provider=provider
        )
        event = first.engine.consider(
            TradeIdea("BTCUSDT", Side.LONG, 100, 95, 110, .9),
            strategy="trend_breakout", signal_key="midnight-position",
        )
        self.assertTrue(event.accepted)
        tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
        first.engine._roll_day_if_needed(tomorrow)
        baseline = first.engine.snapshot().start_of_day_equity
        self.assertTrue(first.engine.snapshot().daily_loss_limit_reached)
        first.close()

        restored = build_paper_runtime(
            str(self.db), ["BTCUSDT"], {"BTCUSDT": self.spec}, provider=provider
        )
        self.addCleanup(restored.close)
        snapshot = restored.engine.snapshot()
        self.assertAlmostEqual(snapshot.start_of_day_equity, baseline)
        self.assertTrue(snapshot.daily_loss_limit_reached)
        self.assertTrue(snapshot.mark_data_stale)

    def test_processing_crash_after_order_write_does_not_duplicate_order(self):
        import sqlite3
        from unittest.mock import patch
        from autonomous_trading.decision import Decision
        from autonomous_trading.models import Side, TradeIdea

        provider = FakeProvider(self.candles)
        first = self.make_runtime(provider)
        first.run_once()
        self.now += timedelta(minutes=1)
        provider.candles += (
            Candle(self.now - timedelta(minutes=1), 100, 101, 99, 100, 10),
        )
        idea = TradeIdea("BTCUSDT", Side.LONG, 100, 95, 110, .9)
        persist = first.trade_store.persist_runtime

        def interrupt_before_decision(*args, **kwargs):
            if kwargs.get("decision") is not None:
                raise sqlite3.OperationalError("simulated process interruption")
            return persist(*args, **kwargs)

        with patch("autonomous_trading.paper_runtime.make_decision",
                   return_value=Decision(idea, "trending_up", "test signal")), \
                patch.object(first.trade_store, "persist_runtime",
                             side_effect=interrupt_before_decision):
            with self.assertRaisesRegex(sqlite3.OperationalError, "interruption"):
                first.run_once()
        self.assertEqual(len(first.trade_store.list_orders()), 1)
        self.assertEqual(first.trade_store.list_decisions(), [])

        recovered = self.make_runtime(provider)
        with patch("autonomous_trading.paper_runtime.make_decision",
                   return_value=Decision(idea, "trending_up", "test signal")):
            result = recovered.run_once()
        self.assertEqual(len(recovered.trade_store.list_orders()), 1)
        self.assertEqual(result.open_positions, 1)
        self.assertEqual(recovered.trade_store.list_decisions()[0]["outcome"], "skipped")

    def test_cursor_without_engine_snapshot_fails_closed(self):
        self.candle_store = CandleStore(self.db)
        self.candle_store.set_runtime_cursor(
            "BTCUSDT", "1m", datetime.now(timezone.utc)
        )
        with self.assertRaisesRegex(RuntimeError, "execution history"):
            build_paper_runtime(
                str(self.db), ["BTCUSDT"], {"BTCUSDT": self.spec},
                provider=FakeProvider(self.candles),
            )

    def test_daily_realized_pnl_must_reconcile_to_closed_order_ledger(self):
        from autonomous_trading.paper_runtime import build_paper_runtime
        from autonomous_trading.models import Side, TradeIdea
        runtime = build_paper_runtime(
            str(self.db), ["BTCUSDT"], {"BTCUSDT": self.spec},
            provider=FakeProvider(self.candles),
        )
        for index in range(2):
            event = runtime.engine.consider(
                TradeIdea("BTCUSDT", Side.LONG, 100, 95, 110, .9),
                strategy="trend_breakout", signal_key=f"reconcile-{index}",
            )
            self.assertTrue(event.accepted)
            runtime.engine.on_bar("BTCUSDT", 101, 94, 96)
        invalid_state = runtime.engine._runtime_state()
        invalid_state["realized_pnl_today"] = 0.0
        runtime.trade_store.persist_runtime(runtime.engine.broker.orders, invalid_state)
        runtime.close()
        with self.assertRaisesRegex(RuntimeError, "does not reconcile"):
            build_paper_runtime(
                str(self.db), ["BTCUSDT"], {"BTCUSDT": self.spec},
                provider=FakeProvider(self.candles),
            )


if __name__ == "__main__":
    unittest.main()
