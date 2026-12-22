import unittest
import csv
import io
import json
import tempfile
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from autonomous_trading.backtest import BacktestConfig
from autonomous_trading.market_data import Candle
from autonomous_trading.models import Side
from autonomous_trading.portfolio_backtest import (
    PortfolioConfig, run_portfolio_backtest,
)
from autonomous_trading.reporting import build_portfolio_report
from autonomous_trading.strategies import StrategySignal
from autonomous_trading.cli import run_cli
from autonomous_trading.dataset_quality import sha256_file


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
    @staticmethod
    def write_market(path, rows):
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(("timestamp", "open", "high", "low", "close", "volume"))
            for candle in rows:
                writer.writerow((candle.timestamp.isoformat(), candle.open, candle.high,
                                 candle.low, candle.close, candle.volume))

    def test_portfolio_cli_emits_reproducible_synchronized_report(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "btc.csv"
            second = Path(directory) / "eth.csv"
            output = Path(directory) / "report.json"
            self.write_market(first, candles())
            self.write_market(second, candles())
            arguments = [
                "portfolio-backtest", "--market", f"BTCUSDT={first}",
                "--market", f"ETHUSDT={second}", "--interval", "1h",
                "--strategies", "trend_breakout", "--report", str(output),
            ]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(run_cli(arguments), 0)
                report = json.loads(output.read_text(encoding="utf-8"))
                self.assertEqual(run_cli(arguments), 0)
                repeated = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(report, repeated)
            self.assertEqual(report["source_sha256"]["BTCUSDT"], sha256_file(first))
            self.assertEqual(report["source_sha256"]["ETHUSDT"], sha256_file(second))
            self.assertTrue(report["synchronized_timestamps"])
            self.assertEqual(report["configuration"]["max_positions"], 3)
            self.assertEqual(report["execution_mode"], "simulation_only")
            self.assertTrue(any("quote currency" in item for item in report["limitations"]))

    def test_portfolio_cli_rejects_unsynchronized_and_overwritten_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "btc.csv"
            second = Path(directory) / "eth.csv"
            self.write_market(first, candles())
            self.write_market(second, candles(offset=1))
            arguments = ["portfolio-backtest", "--market", f"BTC={first}",
                         "--market", f"ETH={second}", "--interval", "1h"]
            with self.assertRaisesRegex(SystemExit, "identical candle timestamps"):
                run_cli(arguments)
            self.write_market(second, candles())
            with self.assertRaisesRegex(SystemExit, "cannot overwrite"):
                run_cli(arguments + ["--report", str(first)])
            with self.assertRaisesRegex(SystemExit, "cannot overwrite"):
                run_cli(arguments + ["--report", str(first) + ".manifest.json"])
            with self.assertRaisesRegex(SystemExit, "distinct input CSV"):
                run_cli(["portfolio-backtest", "--market", f"BTC={first}",
                         "--market", f"ETH={first}", "--interval", "1h"])

    def test_portfolio_cli_rejects_gaps_and_unfinished_candles(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "btc.csv"
            second = Path(directory) / "eth.csv"
            rows = candles()
            self.write_market(first, rows)
            self.write_market(second, rows[:40] + rows[41:])
            arguments = ["portfolio-backtest", "--market", f"BTC={first}",
                         "--market", f"ETH={second}", "--interval", "1h"]
            with self.assertRaisesRegex(SystemExit, "invalid, gapped"):
                run_cli(arguments)
            latest = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
            recent = [
                Candle(latest - timedelta(hours=79 - i), 100, 101, 99, 100, 10)
                for i in range(80)
            ]
            self.write_market(first, recent)
            self.write_market(second, recent)
            with self.assertRaisesRegex(SystemExit, "incomplete or in the future"):
                run_cli(arguments)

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

    def test_marked_equity_captures_open_position_drawdown(self):
        rows = candles()
        rows[2] = Candle(rows[2].timestamp, 100.02, 101.0, 96.5, 97.0, 100)
        first_timestamp = rows[0].timestamp

        def signal(_, row):
            return fixed_signal() if row.candle.timestamp == first_timestamp else None

        with patch("autonomous_trading.portfolio_backtest._signal", side_effect=signal):
            result = run_portfolio_backtest(
                {"BTC": rows}, ("trend_breakout",),
                PortfolioConfig(backtest=BacktestConfig(fee_rate=0, slippage_rate=0)),
            )
        mark = next(
            item for item in result.equity_curve
            if item.timestamp == rows[2].timestamp.isoformat() and item.phase == "close"
        )
        self.assertLess(mark.unrealized_pnl, 0)
        self.assertAlmostEqual(mark.marked_equity, mark.realized_equity + mark.unrealized_pnl)
        self.assertGreater(result.max_drawdown_pct, result.max_realized_drawdown_pct)
        self.assertGreaterEqual(result.peak_equity, result.initial_equity)

    def test_marked_daily_loss_latches_and_rejects_later_entry(self):
        rows = candles()
        rows[2] = Candle(rows[2].timestamp, 100.02, 101.0, 96.5, 97.0, 100)
        rows[3] = Candle(rows[3].timestamp, 90.0, 91.0, 89.0, 90.0, 100)
        signal_timestamps = {rows[0].timestamp, rows[2].timestamp}

        def signal(_, row):
            return fixed_signal() if row.candle.timestamp in signal_timestamps else None

        config = PortfolioConfig(
            backtest=BacktestConfig(fee_rate=0, slippage_rate=0),
            max_daily_loss_fraction=0.001,
        )
        with patch("autonomous_trading.portfolio_backtest._signal", side_effect=signal):
            result = run_portfolio_backtest({"BTC": rows}, ("trend_breakout",), config)
        losing_mark = next(
            item for item in result.equity_curve
            if item.timestamp == rows[2].timestamp.isoformat() and item.phase == "close"
        )
        self.assertTrue(losing_mark.daily_loss_locked)
        self.assertGreater(result.rejected_entries, 0)

    def test_correlated_bar_losses_reduce_shared_marked_equity(self):
        markets = {"BTC": candles(), "ETH": candles()}
        for rows in markets.values():
            rows[2] = Candle(rows[2].timestamp, 100.02, 101.0, 96.5, 97.0, 100)
        first_timestamp = next(iter(markets.values()))[0].timestamp

        def signal(_, row):
            return fixed_signal() if row.candle.timestamp == first_timestamp else None

        config = PortfolioConfig(
            backtest=BacktestConfig(fee_rate=0, slippage_rate=0),
            max_open_risk_fraction=0.01,
            max_daily_loss_fraction=0.002,
        )
        with patch("autonomous_trading.portfolio_backtest._signal", side_effect=signal):
            result = run_portfolio_backtest(markets, ("trend_breakout",), config)
        mark = next(
            item for item in result.equity_curve
            if item.timestamp == markets["BTC"][2].timestamp.isoformat()
            and item.phase == "close"
        )
        self.assertLess(mark.unrealized_pnl, -25)
        self.assertTrue(mark.daily_loss_locked)

    def test_overnight_mark_becomes_next_utc_day_baseline(self):
        rows = candles()
        rows[24] = Candle(rows[24].timestamp, 97.0, 98.0, 96.0, 97.0, 100)
        first_timestamp = rows[0].timestamp

        def signal(_, row):
            return fixed_signal() if row.candle.timestamp == first_timestamp else None

        config = PortfolioConfig(
            backtest=BacktestConfig(fee_rate=0, slippage_rate=0),
            max_daily_loss_fraction=0.001,
        )
        with patch("autonomous_trading.portfolio_backtest._signal", side_effect=signal):
            result = run_portfolio_backtest({"BTC": rows}, ("trend_breakout",), config)
        previous_close = next(
            item for item in result.equity_curve
            if item.timestamp == rows[23].timestamp.isoformat() and item.phase == "close"
        )
        midnight_open = next(
            item for item in result.equity_curve
            if item.timestamp == rows[24].timestamp.isoformat() and item.phase == "open"
        )
        self.assertAlmostEqual(midnight_open.daily_baseline_equity, previous_close.marked_equity)
        self.assertTrue(midnight_open.daily_loss_locked)

    def test_missing_market_timestamps_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "missing or unsynchronized"):
            run_portfolio_backtest(
                {"BTC": candles(), "ETH": candles(offset=1)},
                strategy_names=("trend_breakout",),
            )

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
