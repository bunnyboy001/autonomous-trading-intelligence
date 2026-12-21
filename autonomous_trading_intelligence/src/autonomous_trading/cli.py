"""Command-line interface for historical research backtests."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from dataclasses import asdict
import time

from .backtest import BacktestConfig, run_backtest
from .market_data import ingest_csv
from .reporting import build_report, build_validation_report, write_json_report, write_trade_csv
from .reporting import build_chronological_report, build_sensitivity_report
from .research import ParameterScenario, run_parameter_sensitivity
from .validation import evaluate_chronological_splits, validate_strategy_set
from .live_feed import CandleStore, LiveCandleCollector
from .data_pipeline import download_binance_csv
from .paper_runtime import build_binance_paper_runtime
from .dataset_quality import sha256_file


INTERVAL_SECONDS = {
    "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "2h": 7200, "4h": 14400, "6h": 21600,
    "8h": 28800, "12h": 43200, "1d": 86400, "3d": 259200,
    "1w": 604800,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ati",
        description="Paper-only historical OHLCV research backtester.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    backtest = sub.add_parser("backtest", help="run a historical strategy backtest")
    backtest.add_argument("--csv", required=True, help="OHLCV CSV input")
    backtest.add_argument("--symbol", required=True, help="instrument label, e.g. BTCUSDT")
    backtest.add_argument("--interval", required=True, choices=tuple(INTERVAL_SECONDS),
                          help="bar interval, e.g. 1h")
    backtest.add_argument(
        "--strategy", choices=("trend_breakout", "mean_reversion"),
        default="trend_breakout",
    )
    backtest.add_argument("--initial-equity", type=float, default=10_000.0)
    backtest.add_argument("--risk-fraction", type=float, default=0.0025)
    backtest.add_argument("--fee-rate", type=float, default=0.0005)
    backtest.add_argument("--slippage-rate", type=float, default=0.0002)
    backtest.add_argument("--report", default="reports/backtest.json")
    backtest.add_argument("--trades", default="reports/trades.csv")
    backtest.add_argument(
        "--allow-gaps", action="store_true",
        help="allow detected missing intervals (they remain disclosed in report)",
    )

    validate = sub.add_parser("validate", help="compare strategies across chronological test folds")
    validate.add_argument("--csv", required=True, help="OHLCV CSV input")
    validate.add_argument("--symbol", required=True, help="instrument label, e.g. BTCUSDT")
    validate.add_argument("--interval", required=True, choices=tuple(INTERVAL_SECONDS),
                          help="bar interval, e.g. 1h")
    validate.add_argument("--strategies", nargs="+",
                          choices=("trend_breakout", "mean_reversion"),
                          default=("trend_breakout", "mean_reversion"))
    validate.add_argument("--folds", type=int, default=3)
    validate.add_argument("--initial-equity", type=float, default=10_000.0)
    validate.add_argument("--risk-fraction", type=float, default=0.0025)
    validate.add_argument("--fee-rate", type=float, default=0.0005)
    validate.add_argument("--slippage-rate", type=float, default=0.0002)
    validate.add_argument("--report", default="reports/strategy_validation.json")
    validate.add_argument("--allow-gaps", action="store_true",
                          help="allow detected missing intervals (disclosed in report)")

    split_test = sub.add_parser(
        "split-test", help="evaluate fixed strategy rules on chronological train/validation/test windows"
    )
    split_test.add_argument("--csv", required=True, help="OHLCV CSV input")
    split_test.add_argument("--symbol", required=True, help="instrument label, e.g. BTCUSDT")
    split_test.add_argument("--interval", required=True, choices=tuple(INTERVAL_SECONDS),
                            help="bar interval, e.g. 1h")
    split_test.add_argument("--strategy", choices=("trend_breakout", "mean_reversion"),
                            default="trend_breakout")
    split_test.add_argument("--train-fraction", type=float, default=0.60)
    split_test.add_argument("--validation-fraction", type=float, default=0.20)
    split_test.add_argument("--initial-equity", type=float, default=10_000.0)
    split_test.add_argument("--risk-fraction", type=float, default=0.0025)
    split_test.add_argument("--fee-rate", type=float, default=0.0005)
    split_test.add_argument("--slippage-rate", type=float, default=0.0002)
    split_test.add_argument("--report", default="reports/chronological_split.json")
    split_test.add_argument("--allow-gaps", action="store_true",
                            help="allow detected missing intervals (disclosed in report)")

    sensitivity = sub.add_parser(
        "sensitivity", help="test fixed strategy parameters with an untouched test holdout"
    )
    sensitivity.add_argument("--csv", required=True)
    sensitivity.add_argument("--symbol", required=True)
    sensitivity.add_argument("--interval", required=True, choices=tuple(INTERVAL_SECONDS))
    sensitivity.add_argument("--strategy", choices=("trend_breakout", "mean_reversion"),
                             default="trend_breakout")
    sensitivity.add_argument("--train-fraction", type=float, default=0.60)
    sensitivity.add_argument("--validation-fraction", type=float, default=0.20)
    sensitivity.add_argument("--minimum-trades", type=int, default=30)
    sensitivity.add_argument("--bootstrap-simulations", type=int, default=1000)
    sensitivity.add_argument("--initial-equity", type=float, default=10_000.0)
    sensitivity.add_argument("--risk-fraction", type=float, default=0.0025)
    sensitivity.add_argument("--fee-rate", type=float, default=0.0005)
    sensitivity.add_argument("--slippage-rate", type=float, default=0.0002)
    sensitivity.add_argument("--report", default="reports/parameter_sensitivity.json")
    sensitivity.add_argument("--allow-gaps", action="store_true",
                             help="allow detected missing intervals (disclosed in report)")

    download = sub.add_parser("download", help="download and strictly validate historical Binance spot candles")
    download.add_argument("--symbol", required=True)
    download.add_argument("--interval", required=True, choices=tuple(INTERVAL_SECONDS))
    download.add_argument("--candles", type=int, default=5000)
    download.add_argument("--output", required=True, help="destination OHLCV CSV")

    collect = sub.add_parser("collect", help="collect completed public Binance spot candles")
    collect.add_argument("--symbols", nargs="+", default=("BTCUSDT", "ETHUSDT", "SOLUSDT"))
    collect.add_argument("--interval", default="1m", choices=tuple(INTERVAL_SECONDS))
    collect.add_argument("--poll-seconds", type=float, default=15)
    collect.add_argument("--cycles", type=int, default=1, help="0 means run continuously")
    collect.add_argument("--db", default="data/live_market.sqlite")

    paper = sub.add_parser("paper-run", help="run live-data forward testing with simulated spot orders only")
    paper.add_argument("--symbols", nargs="+", default=("BTCUSDT", "ETHUSDT", "SOLUSDT"))
    paper.add_argument("--interval", default="1m", choices=tuple(INTERVAL_SECONDS))
    paper.add_argument("--poll-seconds", type=float, default=15)
    paper.add_argument("--cycles", type=int, default=1, help="0 means run continuously")
    paper.add_argument("--db", default="data/forward_paper.sqlite")
    paper.add_argument("--starting-equity", type=float, default=10_000.0)
    paper.add_argument("--fee-rate", type=float, default=0.001,
                       help="assumed fee per side; not an account-specific quote")
    paper.add_argument("--slippage-rate", type=float, default=0.0005,
                       help="assumed slippage per side")
    return parser


def run_cli(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "download":
        result = download_binance_csv(args.symbol, args.interval, args.candles, args.output)
        print(json.dumps({
            "symbol": result["symbol"], "interval": result["interval"],
            "candles_downloaded": result["candles_downloaded"],
            "output_path": result["output_path"], "manifest_path": result["manifest_path"],
            "quality_report": result["quality_report"].__dict__,
        }, indent=2, default=str))
        return 0

    if args.command == "paper-run":
        if args.poll_seconds < 1 or args.cycles < 0:
            raise SystemExit("poll-seconds must be >= 1 and cycles must be >= 0")
        runtime = build_binance_paper_runtime(
            args.db, args.symbols, args.starting_equity, args.interval,
            args.fee_rate, args.slippage_rate,
        )
        try:
            cycle_count = 0
            while args.cycles == 0 or cycle_count < args.cycles:
                result = runtime.run_once()
                print(json.dumps(asdict(result), indent=2, default=str), flush=True)
                cycle_count += 1
                if args.cycles == 0 or cycle_count < args.cycles:
                    time.sleep(args.poll_seconds)
            print(f"Paper-only SQLite store: {args.db}", flush=True)
        finally:
            runtime.close()
        return 0

    if args.command == "collect":
        store = CandleStore(args.db)
        collector = LiveCandleCollector(store)
        max_cycles = None if args.cycles == 0 else args.cycles
        results = collector.run(args.symbols, args.interval, args.poll_seconds, max_cycles)
        print(json.dumps([item.__dict__ for item in results], indent=2))
        print(f"SQLite feed store: {args.db}")
        return 0 if all(item.healthy for item in results) else 2

    expected = INTERVAL_SECONDS.get(args.interval)
    ingestion = ingest_csv(args.csv, expected_interval_seconds=expected)
    quality = ingestion.report
    if quality.rejected_rows:
        raise SystemExit(
            f"Refusing research run: {quality.rejected_rows} invalid/duplicate/out-of-order rows. "
            "Fix the source CSV first."
        )
    if quality.gaps_detected and not args.allow_gaps:
        raise SystemExit(
            f"Refusing research run: {quality.gaps_detected} missing intervals detected. "
            "Inspect the data or rerun with --allow-gaps to explicitly accept and disclose gaps."
        )

    config = BacktestConfig(
        initial_equity=args.initial_equity,
        risk_fraction=args.risk_fraction,
        fee_rate=args.fee_rate,
        slippage_rate=args.slippage_rate,
    )
    quality_payload = {
        "rows_read": quality.rows_read,
        "candles_accepted": quality.candles_accepted,
        "rejected_rows": quality.rejected_rows,
        "gaps_detected": quality.gaps_detected,
        "gap_override_used": bool(args.allow_gaps and quality.gaps_detected),
        "errors": list(quality.errors),
    }

    if args.command == "split-test":
        evaluation = evaluate_chronological_splits(
            ingestion.candles, args.strategy,
            train_fraction=args.train_fraction,
            validation_fraction=args.validation_fraction,
            config=config,
        )
        report = build_chronological_report(
            evaluation, instrument=args.symbol, interval=args.interval,
            source_csv=str(Path(args.csv)), source_sha256=sha256_file(args.csv),
            data_quality=quality_payload,
        )
        write_json_report(report, args.report)
        print(json.dumps({
            "classification": report["classification"],
            "partitions": [partition["performance"] for partition in report["partitions"]],
            "source_sha256": report["source_sha256"],
        }, indent=2))
        print(f"JSON report: {args.report}")
        return 0

    if args.command == "sensitivity":
        baseline_score = 0.70 if args.strategy == "trend_breakout" else 0.72
        baseline_stop = 1.50 if args.strategy == "trend_breakout" else 1.25
        scenarios = (
            ParameterScenario("conservative", baseline_score + 0.05, baseline_stop + 0.25, 2.5),
            ParameterScenario("baseline", baseline_score, baseline_stop, 2.0),
            ParameterScenario("wider_stop", baseline_score, baseline_stop + 0.25, 2.0),
            ParameterScenario("higher_reward", baseline_score, baseline_stop, 2.5),
            ParameterScenario("lower_threshold", max(0.0, baseline_score - 0.05),
                              baseline_stop, 2.0),
        )
        result = run_parameter_sensitivity(
            ingestion.candles, args.strategy, scenarios,
            train_fraction=args.train_fraction,
            validation_fraction=args.validation_fraction,
            minimum_trades=args.minimum_trades,
            bootstrap_simulations=args.bootstrap_simulations,
            config=config,
        )
        report = build_sensitivity_report(
            result, instrument=args.symbol, interval=args.interval,
            source_csv=str(Path(args.csv)), source_sha256=sha256_file(args.csv),
            data_quality=quality_payload,
        )
        write_json_report(report, args.report)
        print(json.dumps({
            "selected_scenario": report["selected_scenario"],
            "selection_basis": report["selection_basis"],
            "ranked_scenarios": [
                (row["rank"], row["name"], row["selection_eligible"],
                 row["robustness_score"])
                for row in report["scenarios"]
            ],
            "source_sha256": report["source_sha256"],
        }, indent=2))
        print(f"JSON report: {args.report}")
        return 0

    if args.command == "backtest":
        result = run_backtest(ingestion.candles, args.strategy, config)
        report = build_report(
            result, symbol=args.symbol, interval=args.interval,
            strategy=args.strategy, source_csv=str(Path(args.csv)),
            data_quality=quality_payload,
        )
        write_json_report(report, args.report)
        write_trade_csv(result, args.trades)
        print(json.dumps(report["performance"], indent=2))
        print(f"JSON report: {args.report}")
        print(f"Trade ledger: {args.trades}")
        return 0

    results = validate_strategy_set(
        ingestion.candles, strategy_names=tuple(args.strategies),
        folds=args.folds, config=config,
    )
    report = build_validation_report(
        results, instrument=args.symbol, interval=args.interval,
        source_csv=str(Path(args.csv)),
    )
    report["data_quality"] = quality_payload
    write_json_report(report, args.report)
    print(json.dumps(report["strategies"], indent=2))
    print(f"Validation report: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli())
