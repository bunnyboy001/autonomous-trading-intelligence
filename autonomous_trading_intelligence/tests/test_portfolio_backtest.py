import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from autonomous_trading.backtest import BacktestConfig
from autonomous_trading.market_data import Candle
from autonomous_trading.models import Side
from autonomous_trading.portfolio_backtest import (
    PortfolioConfig, run_portfolio_backtest,
)
from autonomous_trading.reporting import build_portfolio_report
from autonomous_trading.strategies import StrategySignal


def candles(count=80, offset=0):
    start = datetime(2025, 1, 1, tzinfo=timezone.utc) + timedelta(hours=offset)
    rows = []
    for i in range(count):
        price = 100 + i * 0.01
        rows.append(Candle(
            start + timedelta(hours=i), price, price + 1,
            price - 1, price + 0.1, 100.0,
        ))
    return rows


def fixed_signal(*args, **kwargs):
    return StrategySignal(
        Side.LONG, stop_distance=5.0, reward_risk=2.0,
        score=0.9, strategy="trend_breakout", reason="test fixture",
    )


class PortfolioBacktestTests(unittest.TestCase):
    def test_rejects_empty_market_collection(self):
        with self.assertRaises(ValueError):
            run_portfolio_backtest({})

    def test_rejects_non_chronological_data(self):
        rows = candles()
        rows[5], rows[6] = rows[6], rows[5]
        with patch("autonomous_trading.portfolio_backtest._signal", fixed_signal):
            with self.assertRaises(ValueError):
                run_portfolio_backtest({"BTC": rows})

    def test_shared_position_cap_is_enforced(self):
        config = PortfolioConfig(
            backtest=BacktestConfig(initial_equity=10_000, risk_fraction=0.0025),
            max_positions=1,
            max_open_risk_fraction=0.005,
        )
        with patch("autonomous_trading.portfolio_backtest._signal", fixed_signal):
            result = run_portfolio_backtest(
                {"BTC": candles(), "ETH": candles(offset=0)},
                strategy_names=("trend_breakout",), config=config,
            )
        self.assertEqual(result.trade_count, 1)
        self.assertGreater(result.rejected_entries, 0)
        self.assertLessEqual(result.trades[0].initial_risk, 25.0 + 1e-8)

    def test_aggregate_open_risk_caps_second_position(self):
        config = PortfolioConfig(
            backtest=BacktestConfig(initial_equity=10_000, risk_fraction=0.0025),
            max_positions=5,
            max_open_risk_fraction=0.0025,
        )
        with patch("autonomous_trading.portfolio_backtest._signal", fixed_signal):
            result = run_portfolio_backtest(
                {"BTC": candles(), "ETH": candles()},
                strategy_names=("trend_breakout",), config=config,
            )
        self.assertEqual(result.trade_count, 1)
        self.assertGreater(result.rejected_entries, 0)


    def test_portfolio_report_contains_shared_risk_metrics(self):
        config = PortfolioConfig(max_positions=1)
        with patch("autonomous_trading.portfolio_backtest._signal", fixed_signal):
            result = run_portfolio_backtest(
                {"BTC": candles()}, strategy_names=("trend_breakout",), config=config
            )
        report = build_portfolio_report(
            result, instruments=["BTC"], strategies=["trend_breakout"],
            source_files={"BTC": "BTC.csv"},
            data_quality={"BTC": {"gaps_detected": 0}},
        )
        self.assertEqual(report["execution_mode"], "simulation_only")
        self.assertIn("rejected_entries", report["performance"])
        self.assertTrue(any("Drawdown" in item for item in report["limitations"]))

    def test_invalid_strategy_rejected(self):
        with self.assertRaises(ValueError):
            run_portfolio_backtest(
                {"BTC": candles()}, strategy_names=("unknown_strategy",)
            )

    def test_entry_bar_stop_is_cost_inclusive(self):
        rows = candles()
        rows[1] = Candle(rows[1].timestamp, 100, 111, 94, 100, 100)
        first = rows[0].timestamp
        def signal(_, row):
            return fixed_signal() if row.candle.timestamp == first else None
        config = PortfolioConfig(backtest=BacktestConfig(fee_rate=.001, slippage_rate=.001))
        with patch("autonomous_trading.portfolio_backtest._signal", side_effect=signal):
            result = run_portfolio_backtest({"BTC": rows}, ("trend_breakout",), config)
        self.assertEqual(result.trade_count, 1)
        self.assertEqual(result.trades[0].exit_reason, "stop")
        self.assertEqual(result.trades[0].entry_time, result.trades[0].exit_time)
        self.assertAlmostEqual(result.trades[0].net_pnl, -25.0)

    def test_intrabar_exit_does_not_release_capital_at_bar_open(self):
        first = candles()
        second = candles()
        second[2] = Candle(second[2].timestamp, 100, 101, 94, 100, 100)
        def signal(_, row):
            if row.candle.timestamp == first[0].timestamp and row.candle.close == first[0].close:
                return fixed_signal()
            if row.candle.timestamp == first[1].timestamp:
                return fixed_signal()
            return None
        config = PortfolioConfig(
            backtest=BacktestConfig(fee_rate=0, slippage_rate=0), max_positions=1
        )
        with patch("autonomous_trading.portfolio_backtest._signal", side_effect=signal):
            result = run_portfolio_backtest({"BTC": first, "ETH": second}, ("trend_breakout",), config)
        self.assertEqual(result.trade_count, 1)
        self.assertEqual(result.trades[0].symbol, "ETH")
        self.assertGreater(result.rejected_entries, 0)

    def test_open_gap_stop_fills_at_worse_open(self):
        rows = candles()
        rows[2] = Candle(rows[2].timestamp, 90, 91, 89, 90, 100)
        first = rows[0].timestamp
        def signal(_, row):
            return fixed_signal() if row.candle.timestamp == first else None
        config = PortfolioConfig(backtest=BacktestConfig(fee_rate=0, slippage_rate=0))
        with patch("autonomous_trading.portfolio_backtest._signal", side_effect=signal):
            result = run_portfolio_backtest({"BTC": rows}, ("trend_breakout",), config)
        self.assertEqual(result.trades[0].exit_reason, "stop")
        self.assertEqual(result.trades[0].exit_price, 90)


if __name__ == "__main__":
    unittest.main()
