import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from autonomous_trading.backtest import BacktestResult
from autonomous_trading.market_data import Candle
from autonomous_trading.reporting import (
    build_chronological_report, build_report, write_json_report, write_trade_csv,
)
from autonomous_trading.validation import evaluate_chronological_splits
from autonomous_trading.research import ParameterScenario, run_parameter_sensitivity


def _candles(n):
    rows = []
    price = 100.0
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    for index in range(n):
        price += 0.12 + (0.25 if index % 13 == 0 else -0.04)
        rows.append(Candle(
            start + timedelta(hours=index), price - .1, price + .7,
            price - .7, price, 50 + index,
        ))
    return rows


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

    def test_chronological_report_records_disjoint_ranges_and_source_hash(self):
        evaluation = evaluate_chronological_splits(_candles(360))
        report = build_chronological_report(
            evaluation, instrument="BTCUSDT", interval="1h",
            source_csv="data.csv", source_sha256="abc123",
            data_quality={"candles_accepted": 360},
        )
        self.assertEqual(report["run_type"], "chronological_train_validation_test")
        self.assertEqual(report["source_sha256"], "abc123")
        self.assertEqual([p["name"] for p in report["partitions"]],
                         ["train", "validation", "test"])
        self.assertEqual(report["partitions"][1]["start_index"],
                         report["partitions"][0]["end_index_exclusive"])
        self.assertTrue(report["limitations"])

    def test_sensitivity_report_marks_holdout_separate_from_selection(self):
        result = run_parameter_sensitivity(
            _candles(360), "trend_breakout",
            (ParameterScenario("baseline", .70, 1.5, 2.0),),
            minimum_trades=1,
        )
        from autonomous_trading.reporting import build_sensitivity_report
        report = build_sensitivity_report(
            result, instrument="BTCUSDT", interval="1h",
            source_csv="data.csv", source_sha256="abc123",
            data_quality={"candles_accepted": 360},
        )
        self.assertEqual(report["selection_basis"], "train_validation_only")
        self.assertEqual(report["run_type"], "parameter_sensitivity_with_holdout")
        self.assertIn("test", report["scenarios"][0])
        self.assertTrue(report["limitations"])


if __name__ == "__main__":
    unittest.main()
