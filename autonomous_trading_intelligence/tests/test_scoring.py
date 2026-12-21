import unittest

from autonomous_trading.scoring import Evidence, score_evidence


class ScoringTests(unittest.TestCase):
    def test_weighted_score(self):
        evidence = Evidence(1, 1, 1, 1, 1, 1)
        self.assertAlmostEqual(score_evidence(evidence), 1.0)

    def test_rejects_out_of_range_evidence(self):
        evidence = Evidence(1.1, 0, 0, 0, 0, 0)
        with self.assertRaises(ValueError):
            score_evidence(evidence)


if __name__ == "__main__":
    unittest.main()
