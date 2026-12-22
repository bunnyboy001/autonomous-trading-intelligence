import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from autonomous_trading.backtest import BacktestResult
from autonomous_trading.market_data import Candle
from autonomous_trading.research import (
    CostScenario, ParameterScenario, run_cost_stress,
    run_development_diagnostics, run_parameter_sensitivity, run_research_matrix,
)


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

    def test_development_regime_and_stress_do_not_evaluate_holdout(self):
        rows = candles(260)
        changed = list(rows)
        for index in range(208, len(changed)):
            row = changed[index]
            changed[index] = Candle(row.timestamp, 300, 400, 200, 350, 999)
        first = run_development_diagnostics(rows)
        second = run_development_diagnostics(changed)
        self.assertEqual(first, second)
        self.assertFalse(first["holdout_evaluated"])
        self.assertEqual(first["development_candles"], 208)
        self.assertEqual(len(first["comparisons"]), 12)
        self.assertEqual(len(first["marked_portfolio_cost_stress"]), 4)

    def test_parameter_sensitivity_selection_never_uses_holdout(self):
        rows = candles(360)
        scenarios = (
            ParameterScenario("baseline", .70, 1.5, 2.0),
            ParameterScenario("wider", .70, 2.0, 2.0),
        )
        selected = run_parameter_sensitivity(
            rows, "trend_breakout", scenarios, minimum_trades=1
        )
        changed = list(rows)
        last = changed[-1]
        changed[-1] = Candle(
            last.timestamp, last.open, last.high * 3, last.low * .2,
            last.close * 2, last.volume * 2,
        )
        reselected = run_parameter_sensitivity(
            changed, "trend_breakout", scenarios, minimum_trades=1
        )
        self.assertEqual(selected.selected_scenario, reselected.selected_scenario)
        self.assertEqual(
            [(row.train.return_pct, row.validation.return_pct, row.robustness_score)
             for row in selected.rows],
            [(row.train.return_pct, row.validation.return_pct, row.robustness_score)
             for row in reselected.rows],
        )
        self.assertTrue(all(
            row.train.trade_count + row.validation.trade_count
            == row.train_validation_trades
            for row in selected.rows
        ))
        self.assertEqual(
            [row.scenario.name for row in selected.rows if row.test is not None],
            [selected.selected_scenario] if selected.selected_scenario else [],
        )

    def test_parameter_sensitivity_marks_small_samples_ineligible(self):
        result = run_parameter_sensitivity(
            candles(300), "trend_breakout",
            (ParameterScenario("strict", .99, 3.0, 3.0),),
            minimum_trades=100,
        )
        self.assertIsNone(result.selected_scenario)
        self.assertFalse(result.rows[0].selection_eligible)
        self.assertIsNone(result.rows[0].test)

    def test_exactly_60_training_candles_rejected_before_backtest(self):
        with self.assertRaisesRegex(ValueError, "at least 61"):
            run_parameter_sensitivity(
                candles(180), "trend_breakout",
                (ParameterScenario("baseline", .70, 1.5, 2.0),),
                train_fraction=1 / 3, validation_fraction=1 / 3,
            )

    def test_parameter_scenario_rejects_invalid_values(self):
        with self.assertRaises(ValueError):
            ParameterScenario("invalid", 1.1, 1.5, 2.0)

    def test_sensitivity_does_not_select_losing_scenarios(self):
        losing = BacktestResult(10_000, 9_900, -100, -1, 2, 20, 0, 0, ())
        with patch("autonomous_trading.research.run_backtest", return_value=losing):
            result = run_parameter_sensitivity(
                candles(360), "trend_breakout",
                (ParameterScenario("losing", .70, 1.5, 2.0),),
                bootstrap_simulations=200,
            )
        self.assertIsNone(result.selected_scenario)
        self.assertFalse(result.rows[0].selection_eligible)
        self.assertIsNone(result.rows[0].test)


if __name__ == "__main__":
    unittest.main()
