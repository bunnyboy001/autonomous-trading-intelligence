import unittest
from datetime import datetime, timedelta, timezone

from autonomous_trading.market_data import Candle
from autonomous_trading.features import build_features
from autonomous_trading.backtest import BacktestConfig, run_backtest


def sample_candles(n=120):
    out = []
    price = 100.0
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i in range(n):
        # Deterministic trend plus bounded oscillation, only for code-path testing.
        price += 0.25 + (0.35 if i % 9 == 0 else -0.08)
        out.append(Candle(start + timedelta(hours=i), price - 0.1,
                          price + 0.8, price - 0.8, price, 100 + i))
    return out


class FeatureBacktestTests(unittest.TestCase):
    def test_features_are_causal_and_warm_up(self):
        candles = sample_candles()
        rows = build_features(candles)
        self.assertIsNone(rows[0].ema_slow)
        self.assertIsNotNone(rows[-1].ema_slow)
        self.assertIsNotNone(rows[-1].atr)
        # Prior breakout high excludes current candle.
        self.assertLess(rows[-1].prior_high, candles[-1].high)

    def test_backtest_returns_valid_metrics(self):
        result = run_backtest(sample_candles(), "trend_breakout")
        self.assertGreaterEqual(result.trade_count, 0)
        self.assertTrue(0 <= result.win_rate_pct <= 100)
        self.assertGreaterEqual(result.max_drawdown_pct, 0)
        self.assertTrue(math_is_finite(result.final_equity))

    def test_backtest_charges_costs(self):
        candles = sample_candles()
        low_cost = run_backtest(candles, config=BacktestConfig(fee_rate=0, slippage_rate=0))
        high_cost = run_backtest(candles, config=BacktestConfig(fee_rate=0.002, slippage_rate=0.001))
        self.assertLessEqual(high_cost.final_equity, low_cost.final_equity + 1e-8)

    def test_rejects_short_history(self):
        with self.assertRaises(ValueError):
            run_backtest(sample_candles(30))


def math_is_finite(value):
    return value == value and value not in (float("inf"), float("-inf"))


if __name__ == "__main__":
    unittest.main()
