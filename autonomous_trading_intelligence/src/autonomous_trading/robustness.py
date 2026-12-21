"""Trade-sequence robustness analysis using circular block bootstrap.

This is a diagnostic over historical simulated trades, not a forecast. Blocks
preserve some short-range clustering that an IID bootstrap would destroy.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
import random
from typing import Iterable


@dataclass(frozen=True)
class RobustnessResult:
    trade_count: int
    simulations: int
    block_size: int
    confidence_level: float
    observed_expectancy: float
    expectancy_ci_low: float
    expectancy_ci_high: float
    probability_positive_expectancy: float
    probability_positive_total_pnl: float
    simulated_total_pnl_p05: float
    simulated_total_pnl_median: float
    simulated_total_pnl_p95: float
    classification: str
    warnings: tuple[str, ...]


def _percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    if not ordered:
        raise ValueError("Cannot calculate percentile of empty data")
    position = (len(ordered) - 1) * p
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def analyze_trade_robustness(
    net_pnls: Iterable[float],
    *,
    simulations: int = 5000,
    block_size: int = 5,
    confidence_level: float = 0.95,
    seed: int = 42,
) -> RobustnessResult:
    """Estimate uncertainty in mean trade P/L and total P/L by block bootstrap.

    Input order must be chronological. A circular moving-block bootstrap samples
    contiguous blocks and truncates the final block to the original sample size.
    The method is descriptive and can still understate regime shifts and tail risk.
    """
    values = tuple(float(value) for value in net_pnls)
    if any(not isfinite(value) for value in values):
        raise ValueError("Trade P/L values must be finite")
    if simulations < 200:
        raise ValueError("At least 200 simulations are required")
    if block_size < 1:
        raise ValueError("block_size must be positive")
    if not 0.5 < confidence_level < 1:
        raise ValueError("confidence_level must be between 0.5 and 1")
    if not isinstance(seed, int):
        raise ValueError("seed must be an integer")
    if not values:
        return RobustnessResult(
            0, simulations, block_size, confidence_level, 0.0, 0.0, 0.0,
            0.0, 0.0, 0.0, 0.0, 0.0, "insufficient_data",
            ("No completed trades were supplied.",),
        )

    n = len(values)
    block = min(block_size, n)
    rng = random.Random(seed)
    means: list[float] = []
    totals: list[float] = []
    for _ in range(simulations):
        sample: list[float] = []
        while len(sample) < n:
            start = rng.randrange(n)
            sample.extend(values[(start + offset) % n] for offset in range(block))
        sample = sample[:n]
        total = sum(sample)
        totals.append(total)
        means.append(total / n)

    alpha = (1 - confidence_level) / 2
    observed = sum(values) / n
    positive_mean = sum(value > 0 for value in means) / simulations
    positive_total = sum(value > 0 for value in totals) / simulations
    lower = _percentile(means, alpha)
    upper = _percentile(means, 1 - alpha)

    if n < 30:
        classification = "insufficient_sample"
    elif lower > 0 and positive_mean >= 0.95:
        classification = "robust_positive_historical_expectancy"
    elif upper < 0 and positive_mean <= 0.05:
        classification = "robust_negative_historical_expectancy"
    else:
        classification = "uncertain_historical_expectancy"

    warnings = (
        "Bootstrap estimates uncertainty conditional on the supplied historical trades; it does not predict future returns.",
        "Chronological trade order and block size affect results; regime changes and rare tail events may remain underrepresented.",
        "The input must already include realistic fees, spread, slippage, funding and execution assumptions.",
        "A positive result is not sufficient for deployment; independent data, adequate sample size and operational risk controls remain necessary.",
    )
    return RobustnessResult(
        n, simulations, block, confidence_level, observed, lower, upper,
        positive_mean, positive_total, _percentile(totals, 0.05),
        _percentile(totals, 0.50), _percentile(totals, 0.95),
        classification, warnings,
    )
