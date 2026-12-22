"""Command-line interface for historical research backtests."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from dataclasses import asdict
from datetime import datetime, timezone
import time

from .backtest import BacktestConfig, run_backtest
from .market_data import ingest_csv
from .reporting import build_report, build_validation_report, write_json_report, write_trade_csv
from .reporting import build_chronological_report, build_portfolio_report, build_sensitivity_report
from .portfolio_backtest import PortfolioConfig, run_portfolio_backtest
from .research import ParameterScenario, run_development_diagnostics, run_parameter_sensitivity
from .validation import evaluate_chronological_splits, validate_strategy_set
from .live_feed import CandleStore, LiveCandleCollector
from .data_pipeline import download_binance_csv, download_bybit_csv
from .paper_runtime import build_binance_paper_runtime
from .paper_runtime import build_bybit_paper_runtime
from .providers import BinancePublicData, BybitPublicData
from .trade_store import TradeStore
from .dataset_quality import sha256_file
from .network_diagnostics import run_diagnostics
from .websocket_diagnostics import diagnose_websocket
from .binance_stream import BinanceKlineStream, WebSocketCandleCollector, SYMBOLS
from .provider_registry import ProviderCapabilityRegistry, ValidatedFailoverProvider
from .provider_diagnostics import diagnose_public_providers
from .providers import CoinbasePublicData, KrakenPublicData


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

    portfolio = sub.add_parser(
        "portfolio-backtest", help="backtest synchronized market CSVs with shared capital"
    )
    portfolio.add_argument("--market", action="append", required=True, metavar="SYMBOL=CSV",
                           help="market label and CSV path; specify at least twice")
    portfolio.add_argument("--interval", required=True, choices=tuple(INTERVAL_SECONDS))
    portfolio.add_argument("--strategies", nargs="+",
                           choices=("trend_breakout", "mean_reversion"),
                           default=("trend_breakout", "mean_reversion"))
    portfolio.add_argument("--initial-equity", type=float, default=10_000.0)
    portfolio.add_argument("--risk-fraction", type=float, default=0.0025)
    portfolio.add_argument("--fee-rate", type=float, default=0.0005)
    portfolio.add_argument("--slippage-rate", type=float, default=0.0002)
    portfolio.add_argument("--max-positions", type=int, default=3)
    portfolio.add_argument("--max-open-risk", type=float, default=0.005)
    portfolio.add_argument("--max-daily-loss", type=float, default=0.01)
    portfolio.add_argument("--report", default="reports/portfolio_backtest.json")

    download = sub.add_parser("download", help="download and strictly validate public spot candles")
    download.add_argument("--provider", choices=("binance", "bybit"), default="binance")
    download.add_argument("--symbol", required=True)
    download.add_argument("--interval", required=True, choices=tuple(INTERVAL_SECONDS))
    download.add_argument("--candles", type=int, default=5000)
    download.add_argument("--output", required=True, help="destination OHLCV CSV")

    collect = sub.add_parser("collect", help="collect completed public spot candles")
    collect.add_argument("--provider", choices=("binance", "bybit", "auto-usdt", "auto-usd"), default="binance")
    collect.add_argument("--symbols", nargs="+")
    collect.add_argument("--interval", default="1m", choices=tuple(INTERVAL_SECONDS))
    collect.add_argument("--poll-seconds", type=float, default=15)
    collect.add_argument("--cycles", type=int, default=1, help="0 means run continuously")
    collect.add_argument("--db", default="data/live_market.sqlite")

    paper = sub.add_parser("paper-run", help="run public-data forward testing with simulated spot orders only")
    paper.add_argument("--provider", choices=("binance", "bybit"), default="binance")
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

    paper_report = sub.add_parser(
        "paper-report", help="read a persisted UTC-day paper performance report"
    )
    paper_report.add_argument("--db", default="data/forward_paper.sqlite")
    paper_report.add_argument("--date", help="UTC date YYYY-MM-DD; defaults to latest report")

    diagnose = sub.add_parser(
        "diagnose-network", help="probe public market DNS, TCP, TLS, HTTP and candle validity"
    )
    diagnose.add_argument("--timeout", type=float, default=5.0, help="per-stage timeout in seconds")
    diagnose.add_argument(
        "--sample-dir", type=Path, default=Path("data/real_market_samples"),
        help="directory for validated public market samples (never synthetic fixtures)",
    )
    ws_diagnose = sub.add_parser(
        "diagnose-websocket", help="probe the direct Binance WebSocket and subscription"
    )
    ws_diagnose.add_argument("--timeout", type=float, default=5.0)
    provider_diagnose = sub.add_parser(
        "diagnose-providers", help="independently probe Binance, Bybit, Kraken and Coinbase"
    )
    provider_diagnose.add_argument("--timeout", type=float, default=4.0)
    provider_diagnose.add_argument("--db", default="data/provider_registry.sqlite")
    ws_paper = sub.add_parser(
        "paper-websocket", help="run buffered Binance 1m WebSocket paper trading"
    )
    ws_paper.add_argument("--symbols", nargs="+", choices=SYMBOLS, default=SYMBOLS)
    ws_paper.add_argument("--db", default="data/forward_paper.sqlite")
    ws_paper.add_argument("--cycles", type=int, default=1, help="0 means run continuously")
    ws_paper.add_argument("--max-attempts", type=int, default=5)
    ws_paper.add_argument("--market-data-endpoint", action="store_true",
                          help="use Binance's public market-data-only WebSocket host on port 443")
    ws_paper.add_argument("--starting-equity", type=float, default=10_000.0)
    ws_paper.add_argument("--fee-rate", type=float, default=0.001)
    ws_paper.add_argument("--slippage-rate", type=float, default=0.0005)
    development = sub.add_parser(
        "research-development", help="compare fixed regimes and stress cases without evaluating the holdout"
    )
    development.add_argument("--csv", required=True)
    development.add_argument("--symbol", required=True)
    development.add_argument("--interval", required=True, choices=tuple(INTERVAL_SECONDS))
    development.add_argument("--source-kind", required=True, choices=("synthetic", "historical_unverified"))
    development.add_argument("--holdout-fraction", type=float, default=0.20)
    development.add_argument("--report", required=True)
    return parser


def _provider_diagnostics_verified(report: dict) -> bool:
    return all(
        asset["market_data"]["status"] == "validated"
        for venue in report["provider_reports"]
        for asset in venue["rest_by_asset"].values()
    ) and all(
        result["websocket"]["status"] == "connected"
        and result["subscription"]["status"] in (
            "acknowledged", "implicit_path_subscription",
        )
        and result["market_data"]["status"] == "validated"
        for venue in report["provider_reports"]
        for result in venue["websocket_by_asset"].values()
    )


def run_cli(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "diagnose-websocket":
        result = diagnose_websocket(args.timeout)
        print(json.dumps(result, indent=2))
        return 0 if (result["subscription"]["status"] == "acknowledged"
                     and result["market_data"]["status"].startswith("validated_")) else 2
    if args.command == "diagnose-providers":
        registry = ProviderCapabilityRegistry(args.db)
        report = diagnose_public_providers(args.timeout, registry)
        report["persisted_provider_health"] = [
            {
                "provider": item.provider, "transport": item.transport, "symbol": item.symbol,
                "state": item.state.value, "checked_at_utc": item.checked_at_utc,
                "reason": item.reason, "data_sha256": item.data_sha256,
            } for item in registry.list_health()
        ]
        print(json.dumps(report, indent=2))
        return 0 if _provider_diagnostics_verified(report) else 2
    if args.command == "paper-websocket":
        if args.cycles < 0 or not 1 <= args.max_attempts <= 10:
            raise SystemExit("cycles must be >= 0 and max-attempts must be in [1, 10]")
        runtime = build_binance_paper_runtime(
            args.db, args.symbols, args.starting_equity, "1m",
            args.fee_rate, args.slippage_rate,
        )
        stream = None
        try:
            new_symbols = [
                symbol for symbol in args.symbols
                if runtime.candle_store.get_runtime_cursor(symbol, "1m") is None
                and not runtime.candle_store.pending_stream_events((symbol,))
            ]
            warmup = runtime.collector.collect_once(new_symbols, "1m", runtime.history_limit)
            if any(not item.healthy for item in warmup) or any(
                len(runtime.candle_store.load(symbol, "1m", runtime.history_limit))
                < runtime.minimum_history for symbol in args.symbols
            ):
                print(json.dumps([asdict(item) for item in warmup], indent=2))
                raise SystemExit("Validated, reachable REST warm-up with sufficient history is required.")
            rest = runtime.collector.provider
            stream = BinanceKlineStream(
                args.symbols, max_attempts=args.max_attempts, store=runtime.candle_store,
                market_data_endpoint=args.market_data_endpoint,
            )
            runtime.collector = WebSocketCandleCollector(runtime.candle_store, stream, rest)
            stream.start()
            cycle_count = 0
            while args.cycles == 0 or cycle_count < args.cycles:
                result = runtime.run_once()
                print(json.dumps(asdict(result), indent=2, default=str), flush=True)
                cycle_count += 1
                if stream.thread is not None and not stream.thread.is_alive():
                    raise SystemExit(f"WebSocket stopped: {stream.error}")
            return 0 if all(item.healthy for item in result.feed) else 2
        finally:
            try:
                if stream is not None:
                    stream.close()
            finally:
                runtime.close()
    if args.command == "diagnose-network":
        report = run_diagnostics(args.timeout, args.sample_dir)
        print(json.dumps(report, indent=2))
        return 0 if all(
            item["market_data"]["status"] == "validated" for item in report["providers"]
        ) else 2
    if args.command == "research-development":
        source = Path(args.csv)
        destination = Path(args.report).resolve()
        if destination in {source.resolve(), source.resolve().with_suffix(source.suffix + ".manifest.json")}:
            raise SystemExit("Report cannot overwrite the input CSV or its manifest.")
        digest = sha256_file(source)
        ingestion = ingest_csv(source, expected_interval_seconds=INTERVAL_SECONDS[args.interval])
        if digest != sha256_file(source):
            raise SystemExit("CSV changed while being read.")
        if not ingestion.report.passed:
            raise SystemExit("Refusing invalid or gapped input.")
        if not ingestion.candles or (
            datetime.now(timezone.utc) - ingestion.candles[-1].timestamp
        ).total_seconds() < INTERVAL_SECONDS[args.interval]:
            raise SystemExit("Latest candle is incomplete or in the future.")
        report = run_development_diagnostics(
            ingestion.candles, holdout_fraction=args.holdout_fraction
        )
        report.update({
            "instrument": args.symbol, "interval": args.interval,
            "source_csv": str(source), "source_sha256": digest,
            "source_kind": args.source_kind, "source_kind_verified": False,
            "data_quality": asdict(ingestion.report),
        })
        write_json_report(report, args.report)
        print(json.dumps({
            "source_kind": args.source_kind,
            "development_candles": report["development_candles"],
            "holdout_evaluated": report["holdout_evaluated"],
            "report": args.report,
        }, indent=2))
        return 0
    if args.command == "download":
        downloader = download_binance_csv if args.provider == "binance" else download_bybit_csv
        result = downloader(args.symbol, args.interval, args.candles, args.output)
        print(json.dumps({
            "symbol": result["symbol"], "interval": result["interval"],
            "candles_downloaded": result["candles_downloaded"],
            "output_path": result["output_path"], "manifest_path": result["manifest_path"],
            "quality_report": result["quality_report"].__dict__,
        }, indent=2, default=str))
        return 0

    if args.command == "paper-report":
        store = TradeStore(args.db)
        if args.date:
            report = store.get_daily_report(args.date)
        else:
            report = store.get_latest_daily_report()
        if report is None:
            raise SystemExit("No persisted daily paper report is available.")
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0

    if args.command == "paper-run":
        if args.poll_seconds < 1 or args.cycles < 0:
            raise SystemExit("poll-seconds must be >= 1 and cycles must be >= 0")
        runtime_builder = (
            build_binance_paper_runtime if args.provider == "binance"
            else build_bybit_paper_runtime
        )
        runtime = runtime_builder(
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
        if args.provider in ("auto-usdt", "auto-usd"):
            symbols = args.symbols or (
                ("BTCUSDT", "ETHUSDT", "SOLUSDT") if args.provider == "auto-usdt"
                else ("BTCUSD", "ETHUSD", "SOLUSD")
            )
            quote = "USDT" if args.provider == "auto-usdt" else "USD"
            providers = (
                (BinancePublicData(), BybitPublicData()) if quote == "USDT"
                else (KrakenPublicData(), CoinbasePublicData())
            )
            registry = ProviderCapabilityRegistry(store)
            provider = ValidatedFailoverProvider(
                providers, store, registry, quote_currency=quote,
            )
            if args.interval != "1m":
                raise SystemExit("Validated multi-provider failover currently supports 1m only.")
        else:
            symbols = args.symbols or ("BTCUSDT", "ETHUSDT", "SOLUSDT")
            provider = BinancePublicData() if args.provider == "binance" else BybitPublicData()
        collector = LiveCandleCollector(store, provider=provider)
        max_cycles = None if args.cycles == 0 else args.cycles
        results = collector.run(symbols, args.interval, args.poll_seconds, max_cycles)
        print(json.dumps([item.__dict__ for item in results], indent=2))
        print(f"SQLite feed store: {args.db}")
        return 0 if all(item.healthy for item in results) else 2

    if args.command == "portfolio-backtest":
        markets, source_files, hashes, quality_by_symbol = {}, {}, {}, {}
        input_paths = set()
        timestamps = None
        now = datetime.now(timezone.utc)
        seconds = INTERVAL_SECONDS[args.interval]
        for item in args.market:
            symbol, separator, path_text = item.partition("=")
            symbol, path_text = symbol.strip().upper(), path_text.strip()
            if not separator or not symbol.isalnum() or not path_text or symbol in markets:
                raise SystemExit("Each market must be a unique SYMBOL=CSV pair.")
            path = Path(path_text)
            resolved_path = path.resolve()
            if resolved_path in input_paths:
                raise SystemExit("Each portfolio market must use a distinct input CSV.")
            input_paths.add(resolved_path)
            before_hash = sha256_file(path)
            ingestion = ingest_csv(path, expected_interval_seconds=seconds)
            after_hash = sha256_file(path)
            if before_hash != after_hash:
                raise SystemExit(f"{symbol}: CSV changed while being read.")
            if not ingestion.report.passed or len(ingestion.candles) < 60:
                raise SystemExit(f"{symbol}: invalid, gapped or insufficient candle history.")
            if (now - ingestion.candles[-1].timestamp).total_seconds() < seconds:
                raise SystemExit(f"{symbol}: latest candle is incomplete or in the future.")
            current_timestamps = tuple(c.timestamp for c in ingestion.candles)
            if timestamps is not None and current_timestamps != timestamps:
                raise SystemExit("Portfolio markets must have identical candle timestamps.")
            timestamps = current_timestamps
            markets[symbol] = ingestion.candles
            source_files[symbol] = str(path)
            hashes[symbol] = before_hash
            quality_by_symbol[symbol] = asdict(ingestion.report)
        if len(markets) < 2:
            raise SystemExit("Portfolio backtest requires at least two markets.")
        protected_paths = input_paths | {
            path.with_suffix(path.suffix + ".manifest.json") for path in input_paths
        }
        if Path(args.report).resolve() in protected_paths:
            raise SystemExit("Portfolio report cannot overwrite an input CSV or its manifest.")
        config = PortfolioConfig(
            backtest=BacktestConfig(
                initial_equity=args.initial_equity, risk_fraction=args.risk_fraction,
                fee_rate=args.fee_rate, slippage_rate=args.slippage_rate,
            ),
            max_positions=args.max_positions,
            max_open_risk_fraction=args.max_open_risk,
            max_daily_loss_fraction=args.max_daily_loss,
        )
        result = run_portfolio_backtest(markets, tuple(args.strategies), config)
        report = build_portfolio_report(
            result, instruments=list(markets), strategies=list(args.strategies),
            source_files=source_files, data_quality=quality_by_symbol,
        )
        report["interval"] = args.interval
        report["source_sha256"] = hashes
        report["configuration"] = asdict(config)
        report["synchronized_timestamps"] = True
        report["limitations"] = [
            item for item in report["limitations"] if not item.startswith("Asynchronous markets")
        ]
        report["limitations"].append(
            "The caller must verify all instruments share the same quote currency and valid point values; "
            "labels and checksums do not verify market provenance."
        )
        write_json_report(report, args.report)
        print(json.dumps(report["performance"], indent=2))
        print(f"JSON report: {args.report}")
        return 0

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
