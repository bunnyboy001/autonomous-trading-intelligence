import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from autonomous_trading.market_data import Candle
from autonomous_trading.features import build_features
from autonomous_trading.backtest import BacktestConfig, run_backtest
from autonomous_trading.models import Side
from autonomous_trading.strategies import StrategySignal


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

    def test_future_candle_mutation_cannot_change_prior_features(self):
        original = sample_candles()
        changed = list(original)
        last = changed[-1]
        changed[-1] = Candle(
            last.timestamp, last.open, last.high * 1.5, last.low * 0.5,
            last.close * 1.25, last.volume * 2,
        )
        original_features = build_features(original)
        changed_features = build_features(changed)
        self.assertEqual(original_features[:-1], changed_features[:-1])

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

    def test_backtest_accepts_explicit_strategy_parameters(self):
        default = run_backtest(sample_candles(180), "trend_breakout")
        strict = run_backtest(
            sample_candles(180), "trend_breakout",
            strategy_parameters={"minimum_score": 1.0},
        )
        self.assertLessEqual(strict.trade_count, default.trade_count)
        with self.assertRaisesRegex(ValueError, "Unknown strategy parameter"):
            run_backtest(
                sample_candles(180), "trend_breakout",
                strategy_parameters={"unknown_parameter": 1.0},
            )
        with self.assertRaisesRegex(ValueError, "finite"):
            run_backtest(
                sample_candles(180), "trend_breakout",
                strategy_parameters={"minimum_score": float("nan")},
            )

    def test_rejects_short_history(self):
        with self.assertRaises(ValueError):
            run_backtest(sample_candles(30))

    def test_entry_bar_stop_and_cost_inclusive_risk_for_both_sides(self):
        for side in (Side.LONG, Side.SHORT):
            with self.subTest(side=side):
                rows = sample_candles(60)
                rows[1] = Candle(rows[1].timestamp, 100, 104, 96, 100, 100)
                signal = StrategySignal(side, 2, 2, .9, "trend_breakout", "fixture")
                def decide(row):
                    return signal if row.candle.timestamp == rows[0].timestamp else None
                with patch("autonomous_trading.backtest.trend_breakout", side_effect=decide):
                    result = run_backtest(rows, config=BacktestConfig(fee_rate=.001, slippage_rate=.001))
                self.assertEqual(len(result.trades), 1)
                trade = result.trades[0]
                self.assertEqual(trade.exit_reason, "stop")
                self.assertEqual(trade.entry_time, trade.exit_time)
                self.assertAlmostEqual(trade.net_pnl, -25.0)

    def test_intrabar_exit_does_not_allow_same_bar_open_entry(self):
        rows = [Candle(c.timestamp, 100, 101, 99, 100, 100) for c in sample_candles(60)]
        rows[2] = Candle(rows[2].timestamp, 100, 101, 97, 100, 100)
        signal = StrategySignal(Side.LONG, 2, 2, .9, "trend_breakout", "fixture")
        with patch("autonomous_trading.backtest.trend_breakout", return_value=signal):
            result = run_backtest(rows, config=BacktestConfig(fee_rate=0, slippage_rate=0))
        self.assertEqual(result.trades[0].exit_time, rows[2].timestamp.isoformat())
        self.assertEqual(result.trades[1].entry_time, rows[3].timestamp.isoformat())

    def test_rejects_nonfinite_configuration_and_unordered_data(self):
        for kwargs in ({"fee_rate": float("nan")}, {"slippage_rate": 1}, {"initial_equity": float("inf")}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                BacktestConfig(**kwargs)
        rows = sample_candles(60)
        rows[2], rows[3] = rows[3], rows[2]
        with self.assertRaises(ValueError):
            run_backtest(rows)

    def test_drawdown_includes_open_position_at_bar_close(self):
        rows = [Candle(c.timestamp, 100, 101, 99, 100, 100) for c in sample_candles(60)]
        rows[2] = Candle(rows[2].timestamp, 100, 101, 96, 97, 100)
        signal = StrategySignal(Side.LONG, 5, 2, .9, "trend_breakout", "fixture")
        def decide(row):
            return signal if row.candle.timestamp == rows[0].timestamp else None
        with patch("autonomous_trading.backtest.trend_breakout", side_effect=decide):
            result = run_backtest(rows, config=BacktestConfig(fee_rate=0, slippage_rate=0))
        self.assertAlmostEqual(result.final_equity, 10_000)
        self.assertAlmostEqual(result.max_drawdown_pct, .15)


def math_is_finite(value):
    return value == value and value not in (float("inf"), float("-inf"))


if __name__ == "__main__":
    unittest.main()
