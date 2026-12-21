import unittest
from datetime import datetime, timezone, timedelta

from autonomous_trading.performance import analyze_strategy_performance


def trade(strategy, pnl, month, day=1):
    return {
        "strategy": strategy,
        "net_pnl": pnl,
        "exit_time": datetime(2025, month, day, tzinfo=timezone.utc).isoformat(),
    }


class PerformanceTests(unittest.TestCase):
    def test_empty_history_returns_empty_report(self):
        report = analyze_strategy_performance([])
        self.assertEqual(report.total_trades, 0)
        self.assertEqual(report.strategies, ())

    def test_small_sample_is_not_labelled_successful(self):
        rows = [trade("trend", 20, 1), trade("trend", 10, 2)]
        result = analyze_strategy_performance(rows)
        self.assertEqual(result.strategies[0].status, "insufficient_sample")

    def test_degraded_strategy_detected(self):
        rows = [trade("mean_reversion", -10, 1) for _ in range(30)]
        result = analyze_strategy_performance(rows)
        self.assertEqual(result.strategies[0].status, "degraded")
        self.assertEqual(result.strategies[0].profit_factor, 0.0)

    def test_research_candidate_requires_sample_and_consistency(self):
        rows = []
        for month in range(1, 7):
            rows.extend([trade("breakout", 30, month), trade("breakout", 20, month),
                         trade("breakout", -10, month), trade("breakout", 25, month),
                         trade("breakout", 15, month)])
        result = analyze_strategy_performance(rows)
        self.assertEqual(result.strategies[0].trade_count, 30)
        self.assertEqual(result.strategies[0].status, "research_candidate")
        self.assertGreater(result.strategies[0].profit_factor, 1.2)
        self.assertEqual(result.strategies[0].positive_month_pct, 100.0)

    def test_drawdown_and_losing_streak_are_reported(self):
        rows = [trade("s", 100, 1), trade("s", -40, 1, 2),
                trade("s", -60, 1, 3), trade("s", -20, 1, 4)]
        item = analyze_strategy_performance(rows).strategies[0]
        self.assertEqual(item.max_consecutive_losses, 3)
        self.assertGreater(item.max_realized_drawdown_pct, 0)

    def test_groups_strategies_separately(self):
        rows = [trade("a", 10, 1), trade("b", -5, 1)]
        report = analyze_strategy_performance(rows)
        self.assertEqual([x.strategy for x in report.strategies], ["a", "b"])

    def test_invalid_trade_data_is_rejected(self):
        with self.assertRaises(ValueError):
            analyze_strategy_performance([{"strategy": "x", "net_pnl": float("nan"),
                                           "exit_time": "2025-01-01T00:00:00+00:00"}])

    def test_invalid_configuration_is_rejected(self):
        with self.assertRaises(ValueError):
            analyze_strategy_performance([], minimum_trades=0)


if __name__ == "__main__":
    unittest.main()
