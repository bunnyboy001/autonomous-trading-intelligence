import tempfile
import unittest
import sqlite3
from datetime import datetime, timezone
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

    def test_runtime_state_order_cursor_and_decision_commit_atomically(self):
        from autonomous_trading.paper_execution import PaperOrder

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "atomic.sqlite3"
            store = TradeStore(path)
            initial = {"version": 1, "equity": 10_000.0}
            store.persist_runtime((), initial, cursor=("BTC", "1m", "2026-01-01T00:00:00+00:00"))
            before = store.load_runtime_state()
            broker = PaperBroker(fee_rate=0, slippage_rate=0)
            order = broker.open_position(
                TradeIdea("BTC", Side.LONG, 100, 95, 110, .9), 1,
                signal_key="BTC|1m|next",
            )
            decision = {
                "signal_key": "BTC|1m|next", "symbol": "BTC", "interval": "1m",
                "candle_timestamp": "2026-01-01T00:01:00+00:00", "regime": "trending_up",
                "strategy": "trend_breakout", "side": "long", "score": .9,
                "outcome": "accepted", "reason": "test", "order_id": order.order_id,
                "recorded_at": datetime.now(timezone.utc).isoformat(),
            }
            with sqlite3.connect(path) as db:
                db.execute("""
                    CREATE TRIGGER interrupt_decision BEFORE INSERT ON paper_decisions
                    BEGIN SELECT RAISE(ABORT, 'simulated interrupted write'); END
                """)
            with self.assertRaisesRegex(sqlite3.IntegrityError, "simulated interrupted write"):
                store.persist_runtime(
                    (order,), {"version": 1, "equity": 9_999.0},
                    cursor=("BTC", "1m", "2026-01-01T00:01:00+00:00"),
                    decision=decision,
                )
            self.assertEqual(store.list_orders(), [])
            self.assertEqual(store.load_runtime_state(), before)
            with sqlite3.connect(path) as db:
                cursor = db.execute(
                    "SELECT last_processed_timestamp FROM runtime_state WHERE symbol='BTC'"
                ).fetchone()[0]
            self.assertEqual(cursor, "2026-01-01T00:00:00+00:00")
            self.assertEqual(store.list_decisions(), [])

    def test_corrupt_state_checksum_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TradeStore(Path(tmp) / "corrupt.sqlite3")
            store.persist_runtime((), {"version": 1, "equity": 10_000})
            with sqlite3.connect(store.path) as db:
                db.execute("UPDATE engine_runtime_state SET payload='{}'")
            with self.assertRaisesRegex(RuntimeError, "checksum"):
                store.load_runtime_state()

    def test_runtime_lock_releases_and_rejects_duplicate_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TradeStore(Path(tmp) / "lock.sqlite3")
            now = datetime.now(timezone.utc).isoformat()
            store.acquire_runtime_lock(now)
            with self.assertRaisesRegex(RuntimeError, "active owner"):
                store.acquire_runtime_lock(now)
            store.release_runtime_lock()
            store.acquire_runtime_lock(now)
            store.release_runtime_lock()

    def test_runtime_lock_recovers_after_owner_process_is_gone(self):
        import socket
        with tempfile.TemporaryDirectory() as tmp:
            store = TradeStore(Path(tmp) / "crashed-lock.sqlite3")
            with sqlite3.connect(store.path) as db:
                db.execute(
                    "INSERT INTO runtime_lock(id, hostname, pid, acquired_at) VALUES (1, ?, ?, ?)",
                    (socket.gethostname(), 2_147_483_647, datetime.now(timezone.utc).isoformat()),
                )
            store.acquire_runtime_lock(datetime.now(timezone.utc).isoformat())
            store.release_runtime_lock()


if __name__ == "__main__":
    unittest.main()
