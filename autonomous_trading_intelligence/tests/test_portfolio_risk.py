import unittest
from autonomous_trading.portfolio_risk import (
    InstrumentSpec, size_position, correlation_matrix,
    assess_correlated_exposure, DrawdownGuard,
)


class PortfolioRiskTests(unittest.TestCase):
    def setUp(self):
        self.spec = InstrumentSpec(
            "BTCUSDT", point_value=1, tick_size=0.01,
            quantity_step=0.001, minimum_quantity=0.001,
            maximum_quantity=100, fee_rate=0.0005, slippage_rate=0.0002
        )

    def test_size_includes_costs_and_rounds_down(self):
        result = size_position(equity=10_000, risk_fraction=0.0025,
                               entry=100, stop=95, spec=self.spec)
        self.assertTrue(result.approved)
        self.assertLessEqual(result.estimated_total_loss_at_stop, 25)
        self.assertAlmostEqual(result.quantity * 1000, round(result.quantity * 1000))

    def test_rejects_below_minimum_quantity(self):
        spec = InstrumentSpec("X", 1, 0.01, 1, 1, 10)
        result = size_position(equity=100, risk_fraction=0.001,
                               entry=100, stop=99, spec=spec)
        self.assertFalse(result.approved)

    def test_rejects_below_minimum_notional_without_increasing_risk(self):
        spec = InstrumentSpec("X", 1, 0.01, 0.01, 0.01, 100, minimum_notional=50)
        result = size_position(
            equity=1000, risk_fraction=0.0025, entry=100, stop=90, spec=spec,
        )
        self.assertFalse(result.approved)
        self.assertIn("minimum notional", result.reason)

    def test_invalid_instrument_spec_rejected(self):
        with self.assertRaises(ValueError):
            InstrumentSpec("X", 0, 0.01, 0.1, 0.1, 10)

    def test_correlation_detects_identical_return_series(self):
        prices = [100, 101, 100, 102, 101, 103, 102, 104, 103, 105,
                  104, 106, 105, 107, 106, 108, 107, 109, 108, 110,
                  109, 111]
        result = correlation_matrix({"BTC": prices, "ETH": prices})
        self.assertAlmostEqual(result.matrix["BTC"]["ETH"], 1.0)

    def test_correlation_rejects_unequal_series(self):
        with self.assertRaises(ValueError):
            correlation_matrix({"A": [1, 2, 3, 4], "B": [1, 2, 3]})

    def test_correlated_cluster_caps_combined_risk(self):
        prices = [100, 101, 100, 102, 101, 103, 102, 104, 103, 105,
                  104, 106, 105, 107, 106, 108, 107, 109, 108, 110,
                  109, 111]
        corr = correlation_matrix({"BTC": prices, "ETH": prices})
        result = assess_correlated_exposure(
            {"BTC": 30, "ETH": 25}, corr,
            maximum_total_risk=100, maximum_correlated_cluster_risk=40
        )
        self.assertFalse(result.approved)
        self.assertEqual(result.correlated_cluster_risk, 55)
        self.assertEqual(result.largest_cluster, ("BTC", "ETH"))

    def test_total_risk_limit_rejects(self):
        prices = [100 + i for i in range(22)]
        corr = correlation_matrix({"BTC": prices})
        result = assess_correlated_exposure(
            {"BTC": 55}, corr, maximum_total_risk=50,
            maximum_correlated_cluster_risk=40
        )
        self.assertFalse(result.approved)
        self.assertIn("Total", result.reason)

    def test_drawdown_guard_locks_at_limit_and_stays_locked(self):
        guard = DrawdownGuard(0.10)
        self.assertFalse(guard.update(10_000))
        self.assertFalse(guard.update(9_500))
        self.assertTrue(guard.update(9_000))
        self.assertTrue(guard.update(9_800))

    def test_drawdown_guard_rejects_bad_equity(self):
        guard = DrawdownGuard()
        self.assertTrue(guard.update(float("nan")))


if __name__ == "__main__":
    unittest.main()
