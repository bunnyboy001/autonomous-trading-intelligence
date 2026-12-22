import unittest

from autonomous_trading.strategy_policy import eligible_strategies_for_regime


class RegimeStrategyPolicyTests(unittest.TestCase):
    def test_directional_regimes_allow_only_trend_breakout(self):
        for label in ("trending_up", "trending_down"):
            with self.subTest(label=label):
                self.assertEqual(
                    eligible_strategies_for_regime(label), ("trend_breakout",)
                )

    def test_transition_allows_mean_reversion_candidate_only(self):
        self.assertEqual(
            eligible_strategies_for_regime("transition"), ("mean_reversion",)
        )

    def test_range_regime_allows_only_range_rejection(self):
        self.assertEqual(
            eligible_strategies_for_regime("range_or_neutral"), ("range_rejection",)
        )

    def test_unknown_regimes_fail_closed(self):
        for label in ("warming_up", "unknown", ""):
            with self.subTest(label=label):
                self.assertEqual(eligible_strategies_for_regime(label), ())

    def test_elevated_volatility_regimes_fail_closed(self):
        for label in (
            "high_volatility_trending_up",
            "high_volatility_trending_down",
            "high_volatility_transition",
            "high_volatility_range_or_neutral",
        ):
            with self.subTest(label=label):
                self.assertEqual(eligible_strategies_for_regime(label), ())


if __name__ == "__main__":
    unittest.main()
