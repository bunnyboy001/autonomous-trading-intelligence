import json
import tempfile
import unittest
from pathlib import Path

from autonomous_trading.backtest import BacktestResult
from autonomous_trading.reporting import build_report, write_json_report, write_trade_csv


class ReportingTests(unittest.TestCase):
    def setUp(self):
        self.result = BacktestResult(
            initial_equity=10_000.0,
            final_equity=10_125.0,
            net_profit=125.0,
            return_pct=1.25,
            max_drawdown_pct=0.8,
            trade_count=2,
            win_rate_pct=50.0,
            profit_factor=1.5,
            trades=(),
        )

    def test_report_has_simulation_disclosures_and_metadata(self):
        report = build_report(
            self.result, symbol="BTCUSDT", interval="1h",
            strategy="trend_breakout", source_csv="data.csv",
            data_quality={"candles_accepted": 200},
        )
        self.assertEqual(report["execution_mode"], "simulation_only")
        self.assertEqual(report["instrument"], "BTCUSDT")
        self.assertEqual(report["performance"]["trade_count"], 2)
        self.assertTrue(report["limitations"])

    def test_json_report_is_written_and_infinity_is_safe(self):
        report = build_report(
            self.result, symbol="BTCUSDT", interval="1h",
            strategy="trend_breakout", source_csv="data.csv",
            data_quality={},
        )
        report["performance"]["profit_factor"] = float("inf")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "nested" / "report.json"
            write_json_report(report, target)
            loaded = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(loaded["performance"]["profit_factor"], "Infinity")

    def test_trade_csv_header_is_written_for_zero_trades(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "trades.csv"
            write_trade_csv(self.result, target)
            self.assertIn("net_pnl", target.read_text(encoding="utf-8").splitlines()[0])


if __name__ == "__main__":
    unittest.main()
