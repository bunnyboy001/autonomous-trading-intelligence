import tempfile
import unittest
from pathlib import Path

from autonomous_trading.models import Side, TradeIdea
from autonomous_trading.paper_execution import PaperBroker, OrderStatus
from autonomous_trading.trade_store import TradeStore


class PaperExecutionStoreTests(unittest.TestCase):
    def test_long_position_hits_target_and_closes(self):
        broker = PaperBroker(fee_rate=0, slippage_rate=0)
        idea = TradeIdea("BTC", Side.LONG, 100, 95, 110, .9)
        order = broker.open_position(idea, 2)
        self.assertEqual(order.status, OrderStatus.OPEN)
        closed = broker.process_bar("BTC", high=111, low=99, close=108)
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0].exit_reason, "target")
        self.assertAlmostEqual(closed[0].net_pnl, 20)
        self.assertEqual(broker.equity, 10_020)

    def test_stop_wins_when_both_stop_and_target_touch(self):
        broker = PaperBroker(fee_rate=0, slippage_rate=0)
        broker.open_position(TradeIdea("BTC", Side.LONG, 100, 95, 110, .9), 1)
        closed = broker.process_bar("BTC", high=111, low=94, close=100)
        self.assertEqual(closed[0].exit_reason, "stop")
        self.assertAlmostEqual(closed[0].net_pnl, -5)

    def test_short_position_stop(self):
        broker = PaperBroker(fee_rate=0, slippage_rate=0)
        broker.open_position(TradeIdea("ETH", Side.SHORT, 100, 105, 90, .9), 1)
        closed = broker.process_bar("ETH", high=106, low=97, close=100)
        self.assertEqual(closed[0].exit_reason, "stop")
        self.assertAlmostEqual(closed[0].net_pnl, -5)

    def test_store_upserts_order_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TradeStore(Path(tmp) / "trades.sqlite3")
            broker = PaperBroker(fee_rate=0, slippage_rate=0)
            order = broker.open_position(TradeIdea("BTC", Side.LONG, 100, 95, 110, .9), 1)
            store.save(order)
            closed = broker.process_bar("BTC", high=111, low=99, close=108)[0]
            store.save(closed)
            rows = store.list_orders()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["status"], "closed")
            self.assertEqual(rows[0]["exit_reason"], "target")

    def test_rejects_invalid_order_geometry(self):
        broker = PaperBroker()
        with self.assertRaises(ValueError):
            broker.open_position(TradeIdea("BTC", Side.LONG, 100, 105, 110, .9), 1)


    def test_long_stop_gap_fills_at_worse_open(self):
        broker = PaperBroker(fee_rate=0, slippage_rate=0)
        broker.open_position(TradeIdea("BTC", Side.LONG, 100, 95, 110, .9), 1)
        closed = broker.process_bar("BTC", high=92, low=89, close=91, open_price=90)
        self.assertEqual(closed[0].exit_reason, "stop")
        self.assertAlmostEqual(closed[0].exit_price, 90)
        self.assertAlmostEqual(closed[0].net_pnl, -10)

    def test_entry_bar_is_skipped_when_order_was_opened_mid_bar(self):
        from datetime import datetime, timedelta, timezone
        broker = PaperBroker(fee_rate=0, slippage_rate=0)
        order = broker.open_position(TradeIdea("BTC", Side.LONG, 100, 95, 110, .9), 1)
        opened = datetime.fromisoformat(order.opened_at)
        same_bar = opened.replace(second=0, microsecond=0)
        if same_bar > opened:
            same_bar -= timedelta(minutes=1)
        skipped = broker.process_bar("BTC", high=111, low=94, close=100,
                                     bar_timestamp=same_bar)
        self.assertEqual(skipped, ())
        later = broker.process_bar("BTC", high=111, low=99, close=108,
                                   bar_timestamp=same_bar + timedelta(minutes=2))
        self.assertEqual(len(later), 1)
        self.assertEqual(later[0].exit_reason, "target")

    def test_short_stop_gap_fills_at_worse_open(self):
        broker = PaperBroker(fee_rate=0, slippage_rate=0)
        broker.open_position(TradeIdea("ETH", Side.SHORT, 100, 105, 90, .9), 1)
        closed = broker.process_bar("ETH", high=112, low=108, close=110, open_price=110)
        self.assertEqual(closed[0].exit_reason, "stop")
        self.assertAlmostEqual(closed[0].exit_price, 110)
        self.assertAlmostEqual(closed[0].net_pnl, -10)

    def test_store_persists_instrument_cost_assumptions(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TradeStore(Path(tmp) / "cost-audit.sqlite3")
            broker = PaperBroker(fee_rate=0, slippage_rate=0)
            order = broker.open_position(
                TradeIdea("BTC", Side.LONG, 100, 95, 110, .9), 1,
                point_value=10, fee_rate=0.001, slippage_rate=0.002
            )
            store.save(order)
            row = store.list_orders()[0]
            self.assertEqual(row["point_value"], 10)
            self.assertEqual(row["fee_rate"], 0.001)
            self.assertEqual(row["slippage_rate"], 0.002)


if __name__ == "__main__":
    unittest.main()
