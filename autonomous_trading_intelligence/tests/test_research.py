import unittest
from datetime import datetime, timedelta, timezone

from autonomous_trading.market_data import Candle
from autonomous_trading.research import CostScenario, run_cost_stress, run_research_matrix


def candles(n=260, offset=0.0):
    rows = []
    price = 100 + offset
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    for i in range(n):
        price += 0.2 + (0.3 if i % 8 == 0 else -0.06)
        rows.append(Candle(start + timedelta(hours=i), price - 0.1, price + 0.7,
                           price - 0.7, price, 100 + i))
    return rows


class ResearchTests(unittest.TestCase):
    def test_research_matrix_compares_multiple_markets_without_pooling_returns(self):
        result = run_research_matrix({"BTC": candles(), "ETH": candles(offset=20)})
        self.assertEqual(len(result.markets), 2)
        self.assertEqual(len(result.aggregates), 2)
        self.assertTrue(any("independently" in warning for warning in result.warnings))

    def test_cost_stress_runs_each_strategy_and_scenario(self):
        scenarios = (CostScenario("base", 0.0005, 0.0002),
                     CostScenario("high_cost", 0.002, 0.001))
        result = run_cost_stress({"BTC": candles(120)}, scenarios)
        self.assertEqual(len(result), 4)
        self.assertEqual({row.scenario for row in result}, {"base", "high_cost"})

    def test_invalid_cost_scenario_is_rejected(self):
        with self.assertRaises(ValueError):
            CostScenario("bad", -0.1, 0.0)


if __name__ == "__main__":
    unittest.main()
