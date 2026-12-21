import unittest

from autonomous_trading.config import RiskConfig
from autonomous_trading.models import Side, TradeIdea
from autonomous_trading.risk import PortfolioSnapshot, assess_trade


class RiskTests(unittest.TestCase):
    def setUp(self):
        self.cfg = RiskConfig()
        self.portfolio = PortfolioSnapshot(
            equity=10_000, start_of_day_equity=10_000,
            realized_pnl_today=0, open_risk_amount=0, open_positions=0
        )

    def test_sizes_trade_at_25_dollars_risk(self):
        idea = TradeIdea("BTC", Side.LONG, 100, 95, 110, 0.8)
        result = assess_trade(idea, self.portfolio, self.cfg, point_value=1)
        self.assertTrue(result.approved)
        self.assertAlmostEqual(result.risk_amount, 25.0)
        self.assertAlmostEqual(result.quantity, 5.0)

    def test_rejects_bad_long_stop(self):
        idea = TradeIdea("BTC", Side.LONG, 100, 105, 115, 0.9)
        result = assess_trade(idea, self.portfolio, self.cfg)
        self.assertFalse(result.approved)

    def test_rejects_reward_risk_below_two(self):
        idea = TradeIdea("BTC", Side.LONG, 100, 95, 108, 0.9)
        result = assess_trade(idea, self.portfolio, self.cfg)
        self.assertFalse(result.approved)

    def test_daily_loss_lockout(self):
        portfolio = PortfolioSnapshot(10_000, 10_000, -100, 0, 0)
        idea = TradeIdea("BTC", Side.LONG, 100, 95, 110, 0.9)
        result = assess_trade(idea, portfolio, self.cfg)
        self.assertFalse(result.approved)
        self.assertIn("Daily loss", result.reason)

    def test_portfolio_risk_budget_caps_new_trade(self):
        portfolio = PortfolioSnapshot(10_000, 10_000, 0, 40, 0)
        idea = TradeIdea("BTC", Side.LONG, 100, 95, 110, 0.9)
        result = assess_trade(idea, portfolio, self.cfg)
        self.assertTrue(result.approved)
        self.assertAlmostEqual(result.risk_amount, 10.0)


if __name__ == "__main__":
    unittest.main()
