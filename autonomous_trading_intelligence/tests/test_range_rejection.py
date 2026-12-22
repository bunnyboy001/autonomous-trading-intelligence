import unittest
from datetime import datetime, timezone

from autonomous_trading.features import FeatureRow
from autonomous_trading.market_data import Candle
from autonomous_trading.models import Side
from autonomous_trading.strategies import range_rejection
from autonomous_trading.strategy_policy import eligible_strategies_for_regime


def row(open_, high, low, close):
    candle = Candle(datetime(2026, 1, 1, tzinfo=timezone.utc),
                    open_, high, low, close, 100)
    return FeatureRow(candle, 100.0, 100.0, 50.0, 2.0, 110.0, 90.0, 0.01)


class RangeRejectionTests(unittest.TestCase):
    def test_upper_sweep_and_reclaim_generates_short(self):
        signal = range_rejection(row(109, 114, 106, 108))
        self.assertIsNotNone(signal)
        self.assertEqual(signal.side, Side.SHORT)
        self.assertEqual(signal.strategy, "range_rejection")

    def test_lower_sweep_and_reclaim_generates_long(self):
        signal = range_rejection(row(91, 94, 86, 92))
        self.assertIsNotNone(signal)
        self.assertEqual(signal.side, Side.LONG)

    def test_no_reclaim_means_no_signal(self):
        self.assertIsNone(range_rejection(row(111, 115, 109, 113)))
        self.assertIsNone(range_rejection(row(87, 91, 85, 88)))

    def test_no_sweep_means_no_signal(self):
        self.assertIsNone(range_rejection(row(100, 109, 91, 101)))

    def test_small_rejection_wick_is_rejected(self):
        self.assertIsNone(range_rejection(row(109, 114, 106, 113)))

    def test_missing_inputs_and_invalid_parameters(self):
        base = row(109, 114, 106, 108)
        missing = FeatureRow(base.candle, base.ema_fast, base.ema_slow, base.rsi,
                             None, base.prior_high, base.prior_low, base.volatility)
        self.assertIsNone(range_rejection(missing))
        with self.assertRaises(ValueError):
            range_rejection(base, minimum_wick_fraction=1.0)

    def test_range_regime_eligibility(self):
        self.assertEqual(eligible_strategies_for_regime("range_or_neutral"),
                         ("range_rejection",))
        self.assertEqual(eligible_strategies_for_regime("high_volatility_range_or_neutral"), ())


if __name__ == "__main__":
    unittest.main()
