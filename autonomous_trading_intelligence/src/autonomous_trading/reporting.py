"""Machine-readable backtest reports and trade exports."""

from __future__ import annotations

import csv
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .backtest import BacktestResult


def _json_safe(value: Any) -> Any:
    if isinstance(value, float):
        if value == float("inf"):
            return "Infinity"
        if value == float("-inf"):
            return "-Infinity"
        if value != value:
            return None
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def build_report(
    result: BacktestResult,
    *,
    symbol: str,
    interval: str,
    strategy: str,
    source_csv: str,
    data_quality: dict[str, Any],
) -> dict[str, Any]:
    """Build a reproducible report; metadata is explicit, never inferred."""
    return {
        "report_version": 1,
        "run_type": "historical_backtest",
        "execution_mode": "simulation_only",
        "instrument": symbol,
        "interval": interval,
        "strategy": strategy,
        "source_csv": source_csv,
        "data_quality": data_quality,
        "performance": {
            "initial_equity": result.initial_equity,
            "final_equity": result.final_equity,
            "net_profit": result.net_profit,
            "return_pct": result.return_pct,
            "max_drawdown_pct": result.max_drawdown_pct,
            "trade_count": result.trade_count,
            "win_rate_pct": result.win_rate_pct,
            "profit_factor": result.profit_factor,
        },
        "trades": [asdict(trade) for trade in result.trades],
        "limitations": [
            "Historical simulation is not a prediction or guarantee of future results.",
            "OHLCV bars cannot reveal the exact intrabar path; stop-first is assumed when stop and target are both touched.",
            "Drawdown includes open-position marks at candle closes, but not intrabar equity extremes.",
            "Risk sizing includes estimated stop-fill slippage and fees, but a stop gap can exceed the risk budget.",
            "Results depend on the supplied data, fees, slippage, strategy rules and instrument specifications.",
            "This report does not establish live execution quality or profitability.",
        ],
    }


def write_json_report(report: dict[str, Any], path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(_json_safe(report), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def write_trade_csv(result: BacktestResult, path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fields = (
        "strategy", "side", "entry_time", "exit_time", "entry_price",
        "exit_price", "quantity", "gross_pnl", "fees", "net_pnl", "exit_reason",
    )
    with target.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for trade in result.trades:
            writer.writerow(asdict(trade))



def build_portfolio_report(
    result,
    *,
    instruments: list[str],
    strategies: list[str],
    source_files: dict[str, str],
    data_quality: dict[str, Any],
) -> dict[str, Any]:
    """Build a machine-readable shared-capital portfolio report."""
    return {
        "report_version": 1,
        "run_type": "multi_instrument_portfolio_backtest",
        "execution_mode": "simulation_only",
        "instruments": instruments,
        "strategies": strategies,
        "source_files": source_files,
        "data_quality": data_quality,
        "performance": {
            "initial_equity": result.initial_equity,
            "final_equity": result.final_equity,
            "net_profit": result.net_profit,
            "return_pct": result.return_pct,
            "max_realized_drawdown_pct": result.max_realized_drawdown_pct,
            "trade_count": result.trade_count,
            "win_rate_pct": result.win_rate_pct,
            "profit_factor": result.profit_factor,
            "rejected_entries": result.rejected_entries,
        },
        "trades": [asdict(trade) for trade in result.trades],
        "limitations": [
            "Simulation only; no broker or live execution connection.",
            "OHLCV-only fills use conservative stop-first handling when both levels are touched.",
            "Stop-risk sizing includes estimated fees and slippage; gaps may cause larger losses.",
            "Drawdown is based on realized equity changes and does not include intrabar mark-to-market drawdown.",
            "Each instrument permits at most one open position; contract point values are assumed to be 1.",
            "Asynchronous markets are processed on the union of timestamps; no synthetic candles are created.",
            "Results are historical simulations, not predictions or guarantees.",
        ],
    }



def build_validation_report(results, *, instrument: str, interval: str, source_csv: str) -> dict[str, Any]:
    """Serialize cross-fold strategy comparisons without implying live approval."""
    return {
        "report_version": 1,
        "run_type": "out_of_sample_strategy_validation",
        "execution_mode": "simulation_only",
        "instrument": instrument,
        "interval": interval,
        "source_csv": source_csv,
        "strategies": [
            {
                "strategy": item.strategy,
                "average_return_pct": item.average_return_pct,
                "median_return_pct": item.median_return_pct,
                "positive_fold_pct": item.positive_fold_pct,
                "worst_fold_return_pct": item.worst_fold_return_pct,
                "worst_fold_drawdown_pct": item.worst_fold_drawdown_pct,
                "total_trades": item.total_trades,
                "aggregate_profit_factor": item.aggregate_profit_factor,
                "classification": item.classification,
                "folds": [
                    {
                        "fold_number": fold.fold_number,
                        "test_start_index": fold.test_start,
                        "test_end_index": fold.test_end,
                        "return_pct": fold.result.return_pct,
                        "max_drawdown_pct": fold.result.max_drawdown_pct,
                        "trade_count": fold.result.trade_count,
                    }
                    for fold in item.folds
                ],
            }
            for item in results
        ],
        "limitations": [
            "Strategy parameters are fixed; this evaluates consistency, not parameter optimization.",
            "Each fold starts with fresh simulated capital; results are not one continuous compounded account.",
            "The underlying backtester is single-position per instrument and OHLCV-based.",
            "The screening labels are research triage only and never enable live trading.",
            "No performance conclusion is valid until real, clean historical data and realistic costs are supplied.",
        ],
    }


def build_chronological_report(
    evaluation,
    *,
    instrument: str,
    interval: str,
    source_csv: str,
    source_sha256: str,
    data_quality: dict[str, Any],
) -> dict[str, Any]:
    """Serialize fixed-rule train/validation/test evaluation and provenance."""
    return {
        "report_version": 1,
        "run_type": "chronological_train_validation_test",
        "execution_mode": "simulation_only",
        "instrument": instrument,
        "interval": interval,
        "strategy": evaluation.strategy,
        "source_csv": source_csv,
        "source_sha256": source_sha256,
        "data_quality": data_quality,
        "classification": evaluation.classification,
        "partitions": [
            {
                "name": partition.name,
                "start_index": partition.start_index,
                "end_index_exclusive": partition.end_index,
                "first_candle_timestamp": partition.first_candle_timestamp,
                "last_candle_timestamp": partition.last_candle_timestamp,
                "performance": {
                    "initial_equity": partition.result.initial_equity,
                    "final_equity": partition.result.final_equity,
                    "net_profit": partition.result.net_profit,
                    "return_pct": partition.result.return_pct,
                    "max_drawdown_pct": partition.result.max_drawdown_pct,
                    "trade_count": partition.result.trade_count,
                    "win_rate_pct": partition.result.win_rate_pct,
                    "profit_factor": partition.result.profit_factor,
                },
                "trades": [asdict(trade) for trade in partition.result.trades],
            }
            for partition in evaluation.partitions
        ],
        "limitations": list(evaluation.warnings),
    }


def build_sensitivity_report(
    result,
    *,
    instrument: str,
    interval: str,
    source_csv: str,
    source_sha256: str,
    data_quality: dict[str, Any],
) -> dict[str, Any]:
    """Serialize train/validation parameter selection and untouched test results."""
    def performance(item):
        return {
            "initial_equity": item.initial_equity,
            "final_equity": item.final_equity,
            "return_pct": item.return_pct,
            "max_drawdown_pct": item.max_drawdown_pct,
            "trade_count": item.trade_count,
            "win_rate_pct": item.win_rate_pct,
            "profit_factor": item.profit_factor,
        }

    return {
        "report_version": 1,
        "run_type": "parameter_sensitivity_with_holdout",
        "execution_mode": "simulation_only",
        "instrument": instrument,
        "interval": interval,
        "strategy": result.strategy,
        "source_csv": source_csv,
        "source_sha256": source_sha256,
        "data_quality": data_quality,
        "selected_scenario": result.selected_scenario,
        "selection_basis": "train_validation_only",
        "partitions": {
            "train": [0, result.train_end],
            "validation": [result.train_end, result.validation_end],
            "test": [result.validation_end, result.total_candles],
            "end_indices_are_exclusive": True,
        },
        "minimum_trades": result.minimum_trades,
        "bootstrap_simulations": result.bootstrap_simulations,
        "backtest_config": asdict(result.config),
        "scenarios": [
            {
                "name": row.scenario.name,
                "parameters": asdict(row.scenario),
                "rank": row.rank,
                "selection_eligible": row.selection_eligible,
                "robustness_score": row.robustness_score,
                "train_validation_trades": row.train_validation_trades,
                "train": performance(row.train),
                "validation": performance(row.validation),
                "test": performance(row.test) if row.test is not None else None,
                "train_validation_statistical_robustness": asdict(
                    row.statistical_robustness
                ),
            }
            for row in result.rows
        ],
        "limitations": list(result.warnings),
    }
