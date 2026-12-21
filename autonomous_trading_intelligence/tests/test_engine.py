import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from autonomous_trading.config import RiskConfig
from autonomous_trading.engine import PaperTradingEngine
from autonomous_trading.models import Side, TradeIdea
from autonomous_trading.paper_execution import PaperBroker
from autonomous_trading.trade_store import TradeStore
from autonomous_trading.portfolio_risk import InstrumentSpec


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.broker = PaperBroker(fee_rate=0, slippage_rate=0)
        self.store = TradeStore(Path(self.tmp.name) / "engine.sqlite3")
        self.cfg = RiskConfig(max_positions=2)
        spec = InstrumentSpec("TEST", 1, 0.01, 0.001, 0.001, 1_000_000)
        self.specs = {symbol: InstrumentSpec(symbol, 1, 0.01, 0.001, 0.001, 1_000_000)
                      for symbol in ("BTC", "ETH", "SOL", "A", "B", "C", "D", "E", "NEXT")}
        self.engine = PaperTradingEngine(self.broker, self.store, self.cfg, self.specs)

    def test_risk_gated_open_and_persist(self):
        idea = TradeIdea("BTC", Side.LONG, 100, 95, 110, .9)
        event = self.engine.consider(idea)
        self.assertTrue(event.accepted)
        self.assertEqual(self.engine.snapshot().open_positions, 1)
        self.assertEqual(len(self.store.list_orders()), 1)

    def test_daily_loss_lockout_after_stop(self):
        # With $25 risk, a stop is designed to lose approximately $25.
        # Use four separate losses to reach the $100 daily loss threshold.
        for symbol in ("A", "B", "C", "D", "E"):
            idea = TradeIdea(symbol, Side.LONG, 100, 95, 110, .9)
            event = self.engine.consider(idea)
            self.assertTrue(event.accepted)
            self.engine.on_bar(symbol, high=101, low=94, close=96)
        self.assertTrue(self.engine.snapshot().daily_loss_limit_reached)
        blocked = self.engine.consider(TradeIdea("NEXT", Side.LONG, 100, 95, 110, .9))
        self.assertFalse(blocked.accepted)
        self.assertIn("Daily loss", blocked.message)

    def test_max_positions_enforced(self):
        self.assertTrue(self.engine.consider(TradeIdea("BTC", Side.LONG, 100, 95, 110, .9)).accepted)
        self.assertTrue(self.engine.consider(TradeIdea("ETH", Side.LONG, 100, 95, 110, .9)).accepted)
        third = self.engine.consider(TradeIdea("SOL", Side.LONG, 100, 95, 110, .9))
        self.assertFalse(third.accepted)
        self.assertIn("Maximum open positions", third.message)

    def test_close_updates_database_and_daily_pnl(self):
        event = self.engine.consider(TradeIdea("BTC", Side.LONG, 100, 95, 110, .9))
        self.engine.on_bar("BTC", high=111, low=99, close=108)
        snapshot = self.engine.snapshot()
        self.assertEqual(snapshot.open_positions, 0)
        self.assertGreater(snapshot.realized_pnl_today, 0)
        self.assertEqual(self.store.list_orders()[0]["status"], "closed")

    def test_unknown_instrument_is_rejected(self):
        event = self.engine.consider(TradeIdea("UNKNOWN", Side.LONG, 100, 95, 110, .9))
        self.assertFalse(event.accepted)
        self.assertIn("specification", event.message)

    def test_drawdown_guard_blocks_new_positions(self):
        # Realized stop losses take the account beyond the 10% peak drawdown guard.
        self.engine.drawdown_guard.update(10_000)
        self.broker.equity = 8_900
        event = self.engine.consider(TradeIdea("BTC", Side.LONG, 100, 95, 110, .9))
        self.assertFalse(event.accepted)
        self.assertIn("drawdown", event.message.lower())

    def test_quantity_respects_instrument_step(self):
        event = self.engine.consider(TradeIdea("BTC", Side.LONG, 100, 95, 110, .9))
        self.assertTrue(event.accepted)
        self.assertAlmostEqual(event.order.quantity * 1000, round(event.order.quantity * 1000))


    def test_instrument_costs_override_broker_defaults_and_enter_open_risk(self):
        broker = PaperBroker(fee_rate=0, slippage_rate=0)
        store = TradeStore(Path(self.tmp.name) / "costs.sqlite3")
        spec = InstrumentSpec("COST", 1, 0.01, 0.001, 0.001, 1_000_000,
                              fee_rate=0.001, slippage_rate=0.002)
        engine = PaperTradingEngine(broker, store, self.cfg, {"COST": spec})
        event = engine.consider(TradeIdea("COST", Side.LONG, 100, 95, 110, .9))
        self.assertTrue(event.accepted)
        self.assertGreater(event.order.fees, 0)
        self.assertEqual(event.order.fee_rate, spec.fee_rate)
        self.assertEqual(event.order.slippage_rate, spec.slippage_rate)
        raw_stop_risk = abs(event.order.entry_price - event.order.stop_price) * event.order.quantity
        self.assertGreater(engine.snapshot().open_risk_amount, raw_stop_risk)

    def test_mark_to_market_drawdown_locks_while_position_is_open(self):
        broker = PaperBroker(fee_rate=0, slippage_rate=0)
        store = TradeStore(Path(self.tmp.name) / "marked.sqlite3")
        engine = PaperTradingEngine(broker, store, self.cfg, self.specs,
                                    maximum_drawdown_fraction=0.001)
        self.assertTrue(engine.consider(TradeIdea("BTC", Side.LONG, 100, 90, 120, .9)).accepted)
        engine.on_bar("BTC", high=98, low=96, close=96)
        snap = engine.snapshot()
        self.assertLess(snap.marked_equity, snap.equity)
        self.assertGreaterEqual(snap.drawdown_fraction, 0.001)
        self.assertTrue(snap.drawdown_locked)
        blocked = engine.consider(TradeIdea("ETH", Side.LONG, 100, 90, 120, .9))
        self.assertFalse(blocked.accepted)
        self.assertIn("drawdown", blocked.message.lower())

    def test_stale_open_position_marks_block_new_trades(self):
        broker = PaperBroker(fee_rate=0, slippage_rate=0)
        store = TradeStore(Path(self.tmp.name) / "stale.sqlite3")
        engine = PaperTradingEngine(broker, store, self.cfg, self.specs,
                                    maximum_mark_age_seconds=5)
        self.assertTrue(engine.consider(TradeIdea("BTC", Side.LONG, 100, 90, 120, .9)).accepted)
        old = datetime.now(timezone.utc) - timedelta(seconds=30)
        engine.on_bar("BTC", high=101, low=99, close=100, timestamp=old)
        self.assertTrue(engine.snapshot().mark_data_stale)
        blocked = engine.consider(TradeIdea("ETH", Side.LONG, 100, 90, 120, .9))
        self.assertFalse(blocked.accepted)
        self.assertIn("stale", blocked.message.lower())

    def test_unrealized_daily_loss_latches_until_next_day(self):
        store = TradeStore(Path(self.tmp.name) / "unrealized.sqlite")
        cfg = RiskConfig(max_positions=2, max_daily_loss=0.001)
        engine = PaperTradingEngine(self.broker, store, cfg, self.specs)
        self.assertTrue(engine.consider(TradeIdea("BTC", Side.LONG, 100, 90, 120, .9)).accepted)
        engine.update_mark("BTC", 95)
        self.assertTrue(engine.snapshot().daily_loss_limit_reached)
        engine.update_mark("BTC", 100)
        self.assertTrue(engine.snapshot().daily_loss_limit_reached)
        blocked = engine.consider(TradeIdea("ETH", Side.LONG, 100, 90, 120, .9))
        self.assertFalse(blocked.accepted)
        self.assertIn("Daily loss", blocked.message)

    def test_open_position_at_day_roll_blocks_new_risk_for_day(self):
        engine = self.engine
        self.assertTrue(engine.consider(TradeIdea("BTC", Side.LONG, 100, 90, 120, .9)).accepted)
        tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
        engine._roll_day_if_needed(tomorrow)
        self.assertTrue(engine.snapshot().daily_loss_limit_reached)
        blocked = engine.consider(TradeIdea("ETH", Side.LONG, 100, 90, 120, .9))
        self.assertFalse(blocked.accepted)
        engine.on_bar("BTC", high=121, low=100, close=120)
        self.assertTrue(engine.snapshot().daily_loss_limit_reached)
        engine._roll_day_if_needed(tomorrow + timedelta(days=1))
        self.assertFalse(engine.snapshot().daily_loss_limit_reached)


if __name__ == "__main__":
    unittest.main()
