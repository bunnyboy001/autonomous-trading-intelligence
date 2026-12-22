"""Independent same-data comparison of XAUUSD strategy variants."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Mapping, Sequence

from .exness_account_constraints import ExnessAccountConstraints
from .exness_execution_costs import ExnessExecutionSpec
from .exness_quote_backtest import (
    ExnessQuoteBacktestConfig,
    ExnessQuoteBacktestResult,
    run_exness_quote_backtest,
)
from .exness_quote_candles import ExnessQuoteCandle


@dataclass(frozen=True)
class StrategyComparison:
    results: Mapping[str, ExnessQuoteBacktestResult]
    common_input_candles: int
    note: str


def compare_exness_strategies(
    candles: Sequence[ExnessQuoteCandle],
    *,
    spec: ExnessExecutionSpec,
    account_constraints: ExnessAccountConstraints,
    base_config: ExnessQuoteBacktestConfig = ExnessQuoteBacktestConfig(),
) -> StrategyComparison:
    """Run each supported strategy independently on identical quote history.

    Each strategy receives its own isolated equity path and one-position
    simulator. This is a comparison, not a combined portfolio simulation.
    """
    strategies = ("trend_breakout", "mean_reversion", "range_rejection")
    results = {}
    for name in strategies:
        minimum_rr = min(base_config.minimum_reward_risk, 1.5) if name == "range_rejection" else base_config.minimum_reward_risk
        config = replace(base_config, strategy=name, minimum_reward_risk=minimum_rr)
        results[name] = run_exness_quote_backtest(
            candles, spec=spec, account_constraints=account_constraints, config=config
        )
    return StrategyComparison(
        results=results,
        common_input_candles=len(candles),
        note=(
            "Strategies were tested independently with identical quote history and "
            "cost/account assumptions; results are not a combined portfolio. "
            "Historical indicative quotes do not guarantee executable fills."
        ),
    )
