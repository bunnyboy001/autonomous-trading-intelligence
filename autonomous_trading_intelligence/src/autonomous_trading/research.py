"""Cross-market research matrix and transaction-cost stress testing.

This module compares fixed strategies and explicit cost scenarios. It does not
search parameter combinations or select a live strategy automatically.
"""
from __future__ import annotations

from dataclasses import dataclass
from statistics import median
from math import isfinite
from typing import Mapping, Sequence

from .backtest import BacktestConfig, BacktestResult, run_backtest
from .market_data import Candle
from .validation import StrategyValidation, validate_strategy_set


@dataclass(frozen=True)
class MarketResearchResult:
    market: str
    validations: tuple[StrategyValidation, ...]


@dataclass(frozen=True)
class StrategyAggregate:
    strategy: str
    markets_tested: int
    markets_with_trades: int
    mean_market_return_pct: float
    median_market_return_pct: float
    positive_market_pct: float
    worst_market_return_pct: float
    mean_worst_fold_drawdown_pct: float
    classification: str


@dataclass(frozen=True)
class ResearchMatrix:
    markets: tuple[MarketResearchResult, ...]
    aggregates: tuple[StrategyAggregate, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class CostScenario:
    name: str
    fee_rate: float
    slippage_rate: float

    def __post_init__(self):
        if (not self.name or not isfinite(self.fee_rate) or not isfinite(self.slippage_rate)
                or not 0 <= self.fee_rate < 1 or not 0 <= self.slippage_rate < 1):
            raise ValueError("Cost scenario name and non-negative costs are required")


@dataclass(frozen=True)
class CostStressResult:
    strategy: str
    market: str
    scenario: str
    fee_rate: float
    slippage_rate: float
    result: BacktestResult


def run_research_matrix(
    datasets: Mapping[str, Sequence[Candle]],
    *,
    strategy_names: tuple[str, ...] = ("trend_breakout", "mean_reversion"),
    folds: int = 3,
    config: BacktestConfig = BacktestConfig(),
) -> ResearchMatrix:
    """Run fixed-strategy walk-forward checks independently on each market."""
    if not datasets:
        raise ValueError("At least one market dataset is required")
    if len(set(datasets)) != len(datasets):
        raise ValueError("Market names must be unique")
    market_results = []
    by_strategy: dict[str, list[StrategyValidation]] = {
        name: [] for name in strategy_names
    }
    warnings = [
        "Markets are evaluated independently; aggregate returns are descriptive, not a pooled portfolio return.",
        "No parameter search is performed, reducing but not eliminating selection bias.",
        "Synthetic or unverified data must not be treated as evidence of a tradable edge.",
    ]
    for market, candles in datasets.items():
        validations = validate_strategy_set(
            candles, strategy_names=strategy_names, folds=folds, config=config
        )
        market_results.append(MarketResearchResult(market, validations))
        for item in validations:
            by_strategy[item.strategy].append(item)

    aggregates = []
    for strategy, rows in by_strategy.items():
        returns = [row.median_return_pct for row in rows]
        traded = sum(row.total_trades > 0 for row in rows)
        positive = sum(value > 0 for value in returns)
        mean_return = sum(returns) / len(returns)
        positive_pct = positive / len(returns) * 100
        worst_return = min(returns)
        mean_worst_dd = sum(row.worst_fold_drawdown_pct for row in rows) / len(rows)
        if traded < max(1, len(rows) // 2) or all(row.total_trades < 10 for row in rows):
            classification = "insufficient_evidence"
        elif positive_pct >= 70 and mean_return > 0 and worst_return > -5:
            classification = "cross_market_research_candidate"
        elif positive_pct >= 50 and mean_return > 0:
            classification = "mixed_cross_market_evidence"
        else:
            classification = "weak_or_inconsistent"
        aggregates.append(StrategyAggregate(
            strategy, len(rows), traded, mean_return, median(returns),
            positive_pct, worst_return, mean_worst_dd, classification
        ))
    aggregates.sort(key=lambda row: (
        row.positive_market_pct, row.median_market_return_pct,
        -row.mean_worst_fold_drawdown_pct
    ), reverse=True)
    return ResearchMatrix(tuple(market_results), tuple(aggregates), tuple(warnings))


def run_cost_stress(
    datasets: Mapping[str, Sequence[Candle]],
    scenarios: Sequence[CostScenario],
    *,
    strategy_names: tuple[str, ...] = ("trend_breakout", "mean_reversion"),
    base_config: BacktestConfig = BacktestConfig(),
) -> tuple[CostStressResult, ...]:
    """Re-run fixed strategies under each explicit fee/slippage assumption."""
    if not datasets or not scenarios:
        raise ValueError("Datasets and cost scenarios are required")
    if len({scenario.name for scenario in scenarios}) != len(scenarios):
        raise ValueError("Cost scenario names must be unique")
    output = []
    for market, candles in datasets.items():
        for strategy in strategy_names:
            for scenario in scenarios:
                config = BacktestConfig(
                    initial_equity=base_config.initial_equity,
                    risk_fraction=base_config.risk_fraction,
                    fee_rate=scenario.fee_rate,
                    slippage_rate=scenario.slippage_rate,
                    minimum_reward_risk=base_config.minimum_reward_risk,
                )
                result = run_backtest(candles, strategy, config)
                output.append(CostStressResult(
                    strategy, market, scenario.name, scenario.fee_rate,
                    scenario.slippage_rate, result
                ))
    return tuple(output)
