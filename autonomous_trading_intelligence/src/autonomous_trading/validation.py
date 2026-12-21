"""Chronological out-of-sample strategy evaluation."""

from __future__ import annotations

from dataclasses import dataclass
from statistics import median

from .backtest import BacktestConfig, BacktestResult, run_backtest
from .market_data import Candle


@dataclass(frozen=True)
class WalkForwardFold:
    fold_number: int
    train_start: int
    train_end: int
    test_start: int
    test_end: int
    result: BacktestResult


@dataclass(frozen=True)
class StrategyValidation:
    strategy: str
    folds: tuple[WalkForwardFold, ...]
    average_return_pct: float
    median_return_pct: float
    positive_fold_pct: float
    worst_fold_return_pct: float
    worst_fold_drawdown_pct: float
    total_trades: int
    aggregate_profit_factor: float
    classification: str


def walk_forward(
    candles: tuple[Candle, ...] | list[Candle],
    strategy_name: str = "trend_breakout",
    folds: int = 3,
    config: BacktestConfig = BacktestConfig(),
) -> tuple[WalkForwardFold, ...]:
    """Evaluate non-overlapping test windows with causal indicator warm-up.

    Parameters remain fixed across folds: this is out-of-sample consistency
    checking, not parameter fitting. Each test fold starts with fresh simulated
    equity. The pre-test bars are used only to warm indicators; no positions
    are opened before test_start.
    """
    if folds < 2:
        raise ValueError("At least two folds are required")
    if len(candles) < folds * 80:
        raise ValueError("Not enough candles for requested walk-forward folds")
    if any(a.timestamp >= b.timestamp for a, b in zip(candles, candles[1:])):
        raise ValueError("Candles must be strictly chronological and unique")

    warmup = max(60, len(candles) // (folds + 2))
    remaining = len(candles) - warmup
    block = remaining // folds
    output = []
    for i in range(folds):
        start = warmup + i * block
        end = warmup + (i + 1) * block if i < folds - 1 else len(candles)
        # Include all prior bars for indicator context; start_index prevents
        # warm-up bars from generating entries or affecting fold P/L.
        segment = candles[:end]
        result = run_backtest(
            segment, strategy_name, config, start_index=start
        )
        output.append(WalkForwardFold(
            i + 1, 0, start, start, end, result
        ))
    return tuple(output)


def validate_strategy_set(
    candles: tuple[Candle, ...] | list[Candle],
    strategy_names: tuple[str, ...] = ("trend_breakout", "mean_reversion"),
    folds: int = 3,
    config: BacktestConfig = BacktestConfig(),
) -> tuple[StrategyValidation, ...]:
    """Compare fixed candidate strategies over identical chronological folds."""
    if not strategy_names or len(set(strategy_names)) != len(strategy_names):
        raise ValueError("Provide unique strategy names")
    results = []
    for strategy in strategy_names:
        fold_results = walk_forward(candles, strategy, folds, config)
        returns = [fold.result.return_pct for fold in fold_results]
        total_wins = sum(
            trade.net_pnl for fold in fold_results
            for trade in fold.result.trades if trade.net_pnl > 0
        )
        total_losses = -sum(
            trade.net_pnl for fold in fold_results
            for trade in fold.result.trades if trade.net_pnl < 0
        )
        profit_factor = (
            total_wins / total_losses if total_losses
            else (float("inf") if total_wins else 0.0)
        )
        positive_pct = sum(value > 0 for value in returns) / len(returns) * 100
        worst_return = min(returns)
        worst_dd = max(fold.result.max_drawdown_pct for fold in fold_results)
        trades = sum(fold.result.trade_count for fold in fold_results)

        # Conservative screening labels; these are research triage, not a live enable switch.
        if trades < 10:
            classification = "insufficient_trades"
        elif positive_pct >= 67 and median(returns) > 0 and worst_dd <= 10:
            classification = "promising_research_candidate"
        elif positive_pct >= 50 and median(returns) > 0:
            classification = "mixed_research_candidate"
        else:
            classification = "weak_or_inconsistent"

        results.append(StrategyValidation(
            strategy, fold_results,
            sum(returns) / len(returns),
            median(returns),
            positive_pct,
            worst_return,
            worst_dd,
            trades,
            profit_factor,
            classification,
        ))
    return tuple(sorted(
        results,
        key=lambda item: (
            item.positive_fold_pct,
            item.median_return_pct,
            -item.worst_fold_drawdown_pct,
        ),
        reverse=True,
    ))
