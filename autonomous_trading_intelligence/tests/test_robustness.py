import unittest

from autonomous_trading.robustness import analyze_trade_robustness


class RobustnessTests(unittest.TestCase):
    def test_positive_sample_is_deterministic(self):
        pnls = [12.0, -4.0, 8.0, 10.0, -3.0] * 12
        a = analyze_trade_robustness(pnls, simulations=500, block_size=3, seed=7)
        b = analyze_trade_robustness(pnls, simulations=500, block_size=3, seed=7)
        self.assertEqual(a, b)
        self.assertEqual(a.trade_count, 60)
        self.assertGreater(a.observed_expectancy, 0)
        self.assertGreater(a.probability_positive_expectancy, 0.5)

    def test_small_sample_never_claims_robust(self):
        result = analyze_trade_robustness([10, -2, 5, -1], simulations=250)
        self.assertEqual(result.classification, "insufficient_sample")

    def test_empty_sample_is_explicit(self):
        result = analyze_trade_robustness([], simulations=250)
        self.assertEqual(result.classification, "insufficient_data")

    def test_invalid_inputs_are_rejected(self):
        with self.assertRaises(ValueError):
            analyze_trade_robustness([1, float("nan")], simulations=250)
        with self.assertRaises(ValueError):
            analyze_trade_robustness([1], simulations=10)
        with self.assertRaises(ValueError):
            analyze_trade_robustness([1], simulations=250, block_size=0)


if __name__ == "__main__":
    unittest.main()
