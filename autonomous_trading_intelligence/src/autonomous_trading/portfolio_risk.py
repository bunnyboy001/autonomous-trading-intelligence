"""Instrument-aware sizing and portfolio concentration controls.

All calculations are estimates. Contract metadata must come from a verified
instrument specification; this module does not fetch broker specifications.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import floor, isfinite, sqrt
from typing import Mapping, Sequence


@dataclass(frozen=True)
class InstrumentSpec:
    symbol: str
    point_value: float
    tick_size: float
    quantity_step: float
    minimum_quantity: float
    maximum_quantity: float
    fee_rate: float = 0.0
    slippage_rate: float = 0.0
    minimum_notional: float = 0.0

    def __post_init__(self):
        vals = (self.point_value, self.tick_size, self.quantity_step,
                self.minimum_quantity, self.maximum_quantity)
        if not self.symbol.strip() or not all(isfinite(x) and x > 0 for x in vals):
            raise ValueError("Instrument spec values must be positive and finite")
        if self.minimum_quantity > self.maximum_quantity:
            raise ValueError("minimum_quantity cannot exceed maximum_quantity")
        if not 0 <= self.fee_rate < 1 or not 0 <= self.slippage_rate < 1:
            raise ValueError("fee and slippage rates must be in [0, 1)")
        if not isfinite(self.minimum_notional) or self.minimum_notional < 0:
            raise ValueError("minimum_notional must be finite and non-negative")


@dataclass(frozen=True)
class SizedPosition:
    approved: bool
    quantity: float
    estimated_stop_risk: float
    estimated_round_trip_cost: float
    estimated_total_loss_at_stop: float
    reason: str


@dataclass(frozen=True)
class CorrelationResult:
    symbols: tuple[str, ...]
    matrix: dict[str, dict[str, float | None]]
    observations: int


@dataclass(frozen=True)
class ExposureAssessment:
    approved: bool
    total_open_risk: float
    correlated_cluster_risk: float
    largest_cluster: tuple[str, ...]
    reason: str


@dataclass
class DrawdownGuard:
    """Peak-equity circuit breaker; caller updates it with realized or marked equity."""
    maximum_drawdown_fraction: float = 0.10
    peak_equity: float | None = None
    locked: bool = False

    def __post_init__(self):
        if not 0 < self.maximum_drawdown_fraction <= 0.50:
            raise ValueError("maximum drawdown fraction must be in (0, 0.50]")

    def update(self, equity: float) -> bool:
        if not isfinite(equity) or equity <= 0:
            self.locked = True
            return True
        if self.peak_equity is None:
            self.peak_equity = equity
        self.peak_equity = max(self.peak_equity, equity)
        drawdown = (self.peak_equity - equity) / self.peak_equity
        if drawdown >= self.maximum_drawdown_fraction:
            self.locked = True
        return self.locked


def size_position(
    *,
    equity: float,
    risk_fraction: float,
    entry: float,
    stop: float,
    spec: InstrumentSpec,
) -> SizedPosition:
    """Floor quantity to venue step, including estimated fees and slippage.

    Stop risk uses absolute price distance * point value. Round-trip cost is
    estimated on entry and stop exit notionals. This is conservative sizing,
    not a fill guarantee.
    """
    values = (equity, risk_fraction, entry, stop)
    if not all(isfinite(x) for x in values) or equity <= 0 or not 0 < risk_fraction <= 0.02:
        return SizedPosition(False, 0, 0, 0, 0, "Invalid equity, risk fraction or prices.")
    if entry <= 0 or stop <= 0 or entry == stop:
        return SizedPosition(False, 0, 0, 0, 0, "Entry and stop must be positive and distinct.")
    stop_distance = abs(entry - stop)
    per_unit_stop = stop_distance * spec.point_value
    entry_notional = entry * spec.point_value
    exit_notional = stop * spec.point_value
    per_unit_cost = (entry_notional + exit_notional) * (spec.fee_rate + spec.slippage_rate)
    per_unit_total = per_unit_stop + per_unit_cost
    budget = equity * risk_fraction
    raw_qty = budget / per_unit_total
    qty = floor(raw_qty / spec.quantity_step + 1e-12) * spec.quantity_step
    qty = min(qty, spec.maximum_quantity)
    if qty + 1e-12 < spec.minimum_quantity:
        return SizedPosition(False, 0, 0, 0, 0,
                             "Risk budget is below the instrument minimum quantity.")
    if qty * entry * (1 - spec.slippage_rate) * spec.point_value < spec.minimum_notional:
        return SizedPosition(False, 0, 0, 0, 0,
                             "Risk budget is below the instrument minimum notional.")
    stop_risk = qty * per_unit_stop
    costs = qty * per_unit_cost
    total = stop_risk + costs
    if total > budget + 1e-8:
        return SizedPosition(False, 0, 0, 0, 0, "Rounded quantity exceeds risk budget.")
    return SizedPosition(True, qty, stop_risk, costs, total,
                         "Quantity rounded down to instrument step; estimated costs included.")


def correlation_matrix(
    closes: Mapping[str, Sequence[float]],
    *,
    minimum_observations: int = 20,
) -> CorrelationResult:
    """Pearson correlations from equally aligned close series.

    The caller must align timestamps and supply completed observations. The
    function rejects unequal lengths rather than silently misaligning markets.
    """
    if minimum_observations < 3:
        raise ValueError("minimum_observations must be at least 3")
    symbols = tuple(sorted(closes))
    if len(symbols) < 1:
        raise ValueError("At least one symbol is required")
    lengths = {len(closes[s]) for s in symbols}
    if len(lengths) != 1:
        raise ValueError("Close series must be timestamp-aligned and equal length")
    n = next(iter(lengths))
    if n < minimum_observations + 1:
        raise ValueError("Not enough observations for correlation estimate")

    returns = {}
    for symbol in symbols:
        prices = list(closes[symbol])
        if any(not isfinite(x) or x <= 0 for x in prices):
            raise ValueError(f"{symbol} prices must be positive and finite")
        returns[symbol] = [b / a - 1 for a, b in zip(prices, prices[1:])]

    matrix: dict[str, dict[str, float | None]] = {}
    for a in symbols:
        matrix[a] = {}
        for b in symbols:
            xa, xb = returns[a], returns[b]
            ma, mb = sum(xa) / len(xa), sum(xb) / len(xb)
            va = sum((x - ma) ** 2 for x in xa)
            vb = sum((x - mb) ** 2 for x in xb)
            if va <= 1e-24 or vb <= 1e-24:
                corr = None
            else:
                cov = sum((x - ma) * (y - mb) for x, y in zip(xa, xb))
                corr = max(-1.0, min(1.0, cov / sqrt(va * vb)))
            matrix[a][b] = corr
    return CorrelationResult(symbols, matrix, n - 1)


def assess_correlated_exposure(
    open_risk_by_symbol: Mapping[str, float],
    correlations: CorrelationResult,
    *,
    maximum_total_risk: float,
    maximum_correlated_cluster_risk: float,
    correlation_threshold: float = 0.80,
) -> ExposureAssessment:
    """Conservatively sum risks in positive-correlation connected components."""
    if maximum_total_risk <= 0 or maximum_correlated_cluster_risk <= 0:
        raise ValueError("Risk limits must be positive")
    if not 0 < correlation_threshold <= 1:
        raise ValueError("correlation_threshold must be in (0, 1]")
    risks = dict(open_risk_by_symbol)
    if any(not isfinite(v) or v < 0 for v in risks.values()):
        raise ValueError("Open risk amounts must be finite and non-negative")
    unknown = set(risks) - set(correlations.symbols)
    if unknown:
        raise ValueError(f"Missing correlations for: {', '.join(sorted(unknown))}")

    total = sum(risks.values())
    if total > maximum_total_risk + 1e-9:
        return ExposureAssessment(False, total, 0, (), "Total open-risk limit exceeded.")

    # Connected components intentionally err on the conservative side:
    # if A correlates with B and B with C, all three share one cluster.
    remaining = set(risks)
    clusters = []
    while remaining:
        seed = remaining.pop()
        cluster = {seed}
        frontier = [seed]
        while frontier:
            current = frontier.pop()
            connected = {
                other for other in remaining
                if (correlations.matrix[current].get(other) is not None
                    and correlations.matrix[current][other] >= correlation_threshold)
            }
            remaining -= connected
            cluster |= connected
            frontier.extend(connected)
        clusters.append(cluster)

    largest = max(clusters, key=lambda c: sum(risks[s] for s in c), default=set())
    cluster_risk = sum(risks[s] for s in largest)
    names = tuple(sorted(largest))
    if cluster_risk > maximum_correlated_cluster_risk + 1e-9:
        return ExposureAssessment(False, total, cluster_risk, names,
                                  "Correlated-cluster open-risk limit exceeded.")
    return ExposureAssessment(True, total, cluster_risk, names,
                              "Total and correlated-cluster risk limits passed.")
