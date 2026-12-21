import unittest
from datetime import datetime, timedelta, timezone

from autonomous_trading.market_data import Candle
from autonomous_trading.features import build_features
from autonomous_trading.regime import classify_regime
from autonomous_trading.decision import make_decision
from autonomous_trading.validation import (
    evaluate_chronological_splits, walk_forward, validate_strategy_set,
)


def candles(n=360):
    out = []
    p = 100.0
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    for i in range(n):
        p += 0.12 + (0.25 if i % 13 == 0 else -0.04)
        out.append(Candle(start + timedelta(hours=i), p - .1, p + .7, p - .7, p, 50 + i))
    return out


class DecisionValidationTests(unittest.TestCase):
    def test_regime_classifier_warms_up_then_classifies(self):
        rows = build_features(candles())
        self.assertEqual(classify_regime(rows[0]).label, "warming_up")
        self.assertIn(classify_regime(rows[-1]).label,
                      {"trending_up", "trending_down", "range_or_neutral", "transition",
                       "high_volatility_trending_up", "high_volatility_trending_down",
                       "high_volatility_range_or_neutral", "high_volatility_transition"})

    def test_decision_is_well_formed(self):
        row = build_features(candles())[-1]
        result = make_decision("TEST", row)
        self.assertTrue(result.regime)
        if result.idea is not None:
            self.assertEqual(result.idea.symbol, "TEST")
            self.assertGreaterEqual(result.idea.score, 0.72)

    def test_walk_forward_is_chronological(self):
        result = walk_forward(candles(), folds=3)
        self.assertEqual(len(result), 3)
        self.assertLess(result[0].test_start, result[1].test_start)
        self.assertLess(result[1].test_start, result[2].test_start)

    def test_walk_forward_does_not_trade_during_indicator_warmup(self):
        rows = candles()
        folds = walk_forward(rows, folds=3)
        for fold in folds:
            boundary = rows[fold.test_start].timestamp.isoformat()
            for trade in fold.result.trades:
                self.assertGreaterEqual(trade.entry_time, boundary)

    def test_walk_forward_rejects_invalid_start_order(self):
        rows = candles()
        rows[80], rows[81] = rows[81], rows[80]
        with self.assertRaises(ValueError):
            walk_forward(rows, folds=3)

    def test_strategy_set_reports_consistency_metrics(self):
        results = validate_strategy_set(
            candles(), strategy_names=("trend_breakout", "mean_reversion"), folds=3
        )
        self.assertEqual(len(results), 2)
        for item in results:
            self.assertEqual(len(item.folds), 3)
            self.assertGreaterEqual(item.positive_fold_pct, 0)
            self.assertLessEqual(item.positive_fold_pct, 100)
            self.assertIn(item.classification, {
                "insufficient_trades", "promising_research_candidate",
                "mixed_research_candidate", "weak_or_inconsistent",
            })

    def test_walk_forward_rejects_too_little_data(self):
        with self.assertRaises(ValueError):
            walk_forward(candles(100), folds=3)

    def test_train_validation_test_partitions_are_disjoint_and_causal(self):
        rows = candles(360)
        result = evaluate_chronological_splits(rows, "trend_breakout")
        train, validation, test = result.partitions
        self.assertEqual((train.start_index, train.end_index), (0, validation.start_index))
        self.assertEqual(validation.end_index, test.start_index)
        self.assertEqual(test.end_index, len(rows))
        for partition, start, end in (
            (train, 0, validation.start_index),
            (validation, validation.start_index, test.start_index),
            (test, test.start_index, len(rows)),
        ):
            for trade in partition.result.trades:
                timestamp_indices = {
                    candle.timestamp.isoformat(): index
                    for index, candle in enumerate(rows)
                }
                self.assertGreaterEqual(timestamp_indices[trade.entry_time], start)
                self.assertLess(timestamp_indices[trade.entry_time], end)
        self.assertIn(result.classification, {
            "insufficient_test_trades", "out_of_sample_screen_only"
        })

    def test_chronological_split_rejects_short_or_invalid_fraction_data(self):
        with self.assertRaisesRegex(ValueError, "180 candles"):
            evaluate_chronological_splits(candles(179))
        with self.assertRaisesRegex(ValueError, "fractions"):
            evaluate_chronological_splits(candles(360), train_fraction=.8,
                                          validation_fraction=.3)


    def test_decision_exposes_candidate_assessments(self):
        row = build_features(candles())[-1]
        result = make_decision("TEST", row, minimum_score=0.0)
        self.assertTrue(result.regime)
        for assessment in result.assessments:
            self.assertGreaterEqual(assessment.context_score, 0.0)
            self.assertLessEqual(assessment.context_score, 1.0)
            self.assertGreaterEqual(assessment.combined_score, 0.0)
            self.assertLessEqual(assessment.combined_score, 1.0)

    def test_decision_rejects_invalid_threshold(self):
        row = build_features(candles())[-1]
        with self.assertRaises(ValueError):
            make_decision("TEST", row, minimum_score=1.2)

    def test_decision_has_auditable_rejection_reason(self):
        row = build_features(candles())[-1]
        result = make_decision("TEST", row, minimum_score=1.0)
        if result.idea is None and result.assessments:
            self.assertTrue(all(a.reason for a in result.assessments))


if __name__ == "__main__":
    unittest.main()
