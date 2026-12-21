"""Research-only cross-market, parameter sensitivity, and cost stress tests."""
from __future__ import annotations

from dataclasses import dataclass
from statistics import median
from math import isfinite
from typing import Mapping, Sequence

from .backtest import BacktestConfig, BacktestResult, run_backtest
from .market_data import Candle
from .robustness import RobustnessResult, analyze_trade_robustness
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


@dataclass(frozen=True)
class ParameterScenario:
    name: str
    minimum_score: float
    stop_atr_multiplier: float
    reward_risk: float

    def __post_init__(self):
        values = (self.minimum_score, self.stop_atr_multiplier, self.reward_risk)
        if (not self.name or not all(isfinite(value) for value in values)
                or not 0 <= self.minimum_score <= 1
                or self.stop_atr_multiplier <= 0 or self.reward_risk <= 0):
            raise ValueError("Parameter scenario values are invalid")

    def as_strategy_parameters(self) -> dict[str, float]:
        return {
            "minimum_score": self.minimum_score,
            "stop_atr_multiplier": self.stop_atr_multiplier,
            "reward_risk": self.reward_risk,
        }


@dataclass(frozen=True)
class ParameterSensitivityRow:
    scenario: ParameterScenario
    train: BacktestResult
    validation: BacktestResult
    test: BacktestResult | None
    statistical_robustness: RobustnessResult
    robustness_score: float
    train_validation_trades: int
    selection_eligible: bool
    rank: int


@dataclass(frozen=True)
class ParameterSensitivityResult:
    strategy: str
    selected_scenario: str | None
    rows: tuple[ParameterSensitivityRow, ...]
    train_end: int
    validation_end: int
    total_candles: int
    minimum_trades: int
    bootstrap_simulations: int
    config: BacktestConfig
    warnings: tuple[str, ...]


def run_parameter_sensitivity(
    candles: Sequence[Candle],
    strategy_name: str,
    scenarios: Sequence[ParameterScenario],
    *,
    train_fraction: float = 0.60,
    validation_fraction: float = 0.20,
    minimum_trades: int = 30,
    bootstrap_simulations: int = 1000,
    config: BacktestConfig = BacktestConfig(),
) -> ParameterSensitivityResult:
    """Evaluate parameter fragility using train/validation selection and a final holdout.

    The final test partition is evaluated for reporting after scenario ranking.
    It never contributes to the robustness score or selection.
    """
    if not scenarios or len({item.name for item in scenarios}) != len(scenarios):
        raise ValueError("Unique parameter scenarios are required")
    if minimum_trades < 1:
        raise ValueError("minimum_trades must be positive")
    if bootstrap_simulations < 200:
        raise ValueError("bootstrap_simulations must be at least 200")
    if (not isfinite(train_fraction) or not isfinite(validation_fraction)
            or train_fraction <= 0 or validation_fraction <= 0
            or train_fraction + validation_fraction >= 1):
        raise ValueError("Train and validation fractions must be positive and sum below one")
    if len(candles) < 180:
        raise ValueError("At least 180 candles are required for sensitivity testing")
    if any(a.timestamp >= b.timestamp for a, b in zip(candles, candles[1:])):
        raise ValueError("Candles must be strictly chronological and unique")

    train_end = int(len(candles) * train_fraction)
    validation_end = int(len(candles) * (train_fraction + validation_fraction))
    boundaries = (0, train_end, validation_end, len(candles))
    if train_end <= 60 or any(b - a < 60 for a, b in zip(boundaries, boundaries[1:])):
        raise ValueError("Training must contain at least 61 candles; other partitions need 60")

    evaluated = []
    for scenario in scenarios:
        parameters = scenario.as_strategy_parameters()
        train = run_backtest(
            candles[:train_end], strategy_name, config,
            start_index=60, strategy_parameters=parameters,
        )
        validation = run_backtest(
            candles[:validation_end], strategy_name, config,
            start_index=train_end, strategy_parameters=parameters,
        )
        trades = train.trade_count + validation.trade_count
        worst_return = min(train.return_pct, validation.return_pct)
        return_instability = abs(train.return_pct - validation.return_pct)
        worst_drawdown = max(train.max_drawdown_pct, validation.max_drawdown_pct)
        robustness = worst_return - 0.25 * return_instability - 0.10 * worst_drawdown
        statistical = analyze_trade_robustness(
            tuple(trade.net_pnl for trade in train.trades + validation.trades),
            simulations=bootstrap_simulations,
        )
        if trades < minimum_trades:
            robustness -= 100.0 + (minimum_trades - trades)
        elif statistical.classification == "robust_negative_historical_expectancy":
            robustness -= 25.0
        evaluated.append((
            scenario, train, validation, statistical, robustness, trades
        ))

    ranked = sorted(
        evaluated,
        key=lambda item: (item[4], item[1].return_pct + item[2].return_pct),
        reverse=True,
    )
    ranks = {item[0].name: rank for rank, item in enumerate(ranked, start=1)}
    eligible_names = {
        scenario.name for scenario, train, validation, statistical, score, trades in evaluated
        if (trades >= minimum_trades and train.trade_count > 0
            and validation.trade_count > 0 and train.return_pct > 0
            and validation.return_pct > 0 and score > 0
            and statistical.classification != "robust_negative_historical_expectancy")
    }
    selected = next(
        (scenario.name for scenario, _, _, _, _, _ in ranked
         if scenario.name in eligible_names),
        None,
    )
    rows = []
    for scenario, train, validation, statistical, robustness, trades in evaluated:
        test = None
        if scenario.name == selected:
            test = run_backtest(
                candles, strategy_name, config,
                start_index=validation_end,
                strategy_parameters=scenario.as_strategy_parameters(),
            )
        rows.append(ParameterSensitivityRow(
            scenario, train, validation, test, statistical, robustness, trades,
            scenario.name in eligible_names, ranks[scenario.name],
        ))
    rows.sort(key=lambda row: row.rank)
    return ParameterSensitivityResult(
        strategy_name, selected, tuple(rows), train_end, validation_end,
        len(candles), minimum_trades, bootstrap_simulations, config,
        (
            "Selection uses train and validation partitions only; the final test is evaluated for the selected scenario only.",
            "Robustness penalizes weak worst-period returns, instability, drawdown, insufficient trades and robustly negative train/validation expectancy.",
            "Selection requires trades and positive returns in both development partitions, enough total trades, and a positive robustness score.",
            "A moving-block bootstrap reports uncertainty conditional on the supplied trade sequence; it cannot repair biased data.",
            "Parameter sensitivity does not correct for all multiple-testing, regime or survivorship biases.",
            "Repeatedly inspecting the holdout while changing the research process invalidates its independence.",
            "A selected synthetic-data scenario is a software check, not evidence of a tradable edge.",
        ),
    )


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
