import unittest
from datetime import datetime, timedelta, timezone

from autonomous_trading.market_data import Candle
from autonomous_trading.intelligence import analyze_structure, align_timeframes


def candles_from_closes(closes):
    rows = []
    t = datetime(2025, 1, 1, tzinfo=timezone.utc)
    for i, close in enumerate(closes):
        rows.append(Candle(t + timedelta(hours=i), close, close + 0.5,
                           close - 0.5, close, 10.0))
    return rows


class IntelligenceTests(unittest.TestCase):
    def test_insufficient_history_is_explicit(self):
        rows = candles_from_closes([100, 101, 102])
        result = analyze_structure(rows, lookback=4)
        self.assertTrue(all(x.trend == "insufficient_data" for x in result))
        self.assertIsNone(result[-1].swing_high)

    def test_breakout_uses_only_prior_bars(self):
        rows = candles_from_closes([100] * 20 + [105])
        result = analyze_structure(rows, lookback=20)
        self.assertEqual(result[-1].breakout, "bullish")
        self.assertEqual(result[-1].swing_high, 100.5)

    def test_liquidity_sweep_proxy(self):
        rows = candles_from_closes([100] * 20)
        last = rows[-1]
        rows[-1] = Candle(last.timestamp, 100, 103, 98, 100, 15)
        result = analyze_structure(rows, lookback=19)
        self.assertEqual(result[-1].liquidity_sweep, "bullish")
        self.assertIsNone(result[-1].breakout)

    def test_timeframe_alignment_detects_conflict(self):
        up = candles_from_closes([100 + i for i in range(25)])
        down = candles_from_closes([150 - i for i in range(25)])
        result = align_timeframes({"fast": up, "slow": down}, lookback=10)
        self.assertEqual(result[-1].alignment, "conflicted")
        self.assertEqual(result[-1].directional_bias, "neutral")

    def test_timeframe_alignment_does_not_use_future_rows(self):
        fast = candles_from_closes([100 + i for i in range(25)])
        slow = candles_from_closes([100 + i for i in range(10)])
        # At the final slow timestamp, fast rows after that point must not be used.
        result = align_timeframes({"fast": fast, "slow": slow}, lookback=5)
        snap = next(x for x in result if x.timestamp == slow[-1].timestamp)
        self.assertEqual(snap.trend_by_timeframe["fast"], "up")

    def test_non_chronological_data_is_rejected(self):
        rows = candles_from_closes([100, 101, 102])
        with self.assertRaises(ValueError):
            align_timeframes({"x": [rows[1], rows[0]]})


if __name__ == "__main__":
    unittest.main()
