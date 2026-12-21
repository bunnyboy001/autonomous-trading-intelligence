import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path

from autonomous_trading.live_feed import CandleStore, LiveCandleCollector
from autonomous_trading.market_data import Candle


class FakeProvider:
    def __init__(self, candles=None, error=None):
        self.candles = candles or []
        self.error = error
    def fetch_klines(self, symbol, interval, limit):
        if self.error:
            raise self.error
        return tuple(self.candles[:limit])


class LiveFeedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "feed.sqlite"
        self.now = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        self.candles = [Candle(self.now - timedelta(minutes=i+1), 100+i, 102+i, 99+i, 101+i, 10)
                        for i in reversed(range(3))]

    def test_persists_and_deduplicates_completed_candles(self):
        store = CandleStore(self.db)
        collector = LiveCandleCollector(store, FakeProvider(self.candles), clock=lambda: self.now)
        first = collector.collect_once(["btcusdt"], "1m")
        second = collector.collect_once(["BTCUSDT"], "1m")
        self.assertEqual(first[0].inserted, 3)
        self.assertEqual(second[0].inserted, 0)
        self.assertEqual(len(store.load("BTCUSDT", "1m")), 3)
        self.assertTrue(first[0].healthy)

    def test_stale_data_is_marked_unhealthy(self):
        old = [Candle(self.now - timedelta(minutes=20), 100, 102, 99, 101, 10)]
        cycle = LiveCandleCollector(CandleStore(self.db), FakeProvider(old),
                                    clock=lambda: self.now).collect_once(["BTCUSDT"])[0]
        self.assertFalse(cycle.healthy)
        self.assertIn("stale", cycle.message)

    def test_provider_failure_is_recorded_and_not_raised(self):
        store = CandleStore(self.db)
        cycle = LiveCandleCollector(store, FakeProvider(error=RuntimeError("offline")),
                                    clock=lambda: self.now).collect_once(["BTCUSDT"])[0]
        self.assertFalse(cycle.healthy)
        self.assertIn("offline", cycle.message)

    def test_run_supports_bounded_cycles(self):
        store = CandleStore(self.db)
        collector = LiveCandleCollector(store, FakeProvider(self.candles), clock=lambda: self.now)
        cycles = collector.run(["BTCUSDT"], max_cycles=2, sleep=lambda _: None)
        self.assertEqual(len(cycles), 2)

    def test_invalid_or_incomplete_candles_do_not_reach_store(self):
        examples = (
            self.candles[:1] + self.candles[2:],
            self.candles + [Candle(self.now, 100, 101, 99, 100, 10)],
            [Candle(self.now - timedelta(minutes=1), 100, 101, 99, float("nan"), 10)],
            [Candle((self.now - timedelta(minutes=1)).replace(tzinfo=None), 100, 101, 99, 100, 10)],
            [Candle(self.now - timedelta(seconds=90), 100, 101, 99, 100, 10)],
        )
        for rows in examples:
            with self.subTest(rows=rows):
                store = CandleStore(self.db)
                result = LiveCandleCollector(store, FakeProvider(rows), clock=lambda: self.now).collect_once(
                    ["BTCUSDT"], limit=10
                )[0]
                self.assertFalse(result.healthy)
                self.assertEqual(store.load("BTCUSDT", "1m"), ())

    def test_gap_between_batches_is_unhealthy(self):
        store = CandleStore(self.db)
        collector = LiveCandleCollector(store, FakeProvider(self.candles), clock=lambda: self.now)
        self.assertTrue(collector.collect_once(["BTCUSDT"])[0].healthy)
        later = self.now + timedelta(minutes=3)
        collector.clock = lambda: later
        collector.provider = FakeProvider([Candle(later - timedelta(minutes=1), 100, 101, 99, 100, 10)])
        result = collector.collect_once(["BTCUSDT"])[0]
        self.assertFalse(result.healthy)
        self.assertIn("gap", result.message)
        self.assertEqual(len(store.load("BTCUSDT", "1m")), 3)

    def test_revised_completed_candle_is_rejected(self):
        store = CandleStore(self.db)
        provider = FakeProvider(self.candles)
        collector = LiveCandleCollector(store, provider, clock=lambda: self.now)
        self.assertTrue(collector.collect_once(["BTCUSDT"])[0].healthy)
        last = self.candles[-1]
        provider.candles = self.candles[:-1] + [Candle(last.timestamp, 100, 102, 99, 100, 10)]
        result = collector.collect_once(["BTCUSDT"])[0]
        self.assertFalse(result.healthy)
        self.assertIn("revised", result.message)


if __name__ == "__main__":
    unittest.main()
