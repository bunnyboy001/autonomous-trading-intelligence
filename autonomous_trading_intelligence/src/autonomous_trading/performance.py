"""Per-strategy trade performance and health monitoring.

This module summarizes closed trades only. Labels are research triage, not
statistical proof, predictions, or permission to trade live.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import Iterable, Mapping, Any


@dataclass(frozen=True)
class StrategyHealth:
    strategy: str
    trade_count: int
    wins: int
    losses: int
    breakeven: int
    win_rate_pct: float
    net_pnl: float
    expectancy_per_trade: float
    profit_factor: float
    average_win: float
    average_loss: float
    max_consecutive_losses: int
    max_realized_drawdown_pct: float
    positive_month_pct: float
    status: str
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class PerformanceReport:
    initial_equity: float
    total_trades: int
    total_net_pnl: float
    strategies: tuple[StrategyHealth, ...]
    limitations: tuple[str, ...]


def _value(trade: Any, key: str):
    if isinstance(trade, Mapping):
        return trade.get(key)
    return getattr(trade, key, None)


def _month_key(value: Any) -> str:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        raise ValueError("exit_time must be an ISO timestamp or datetime")
    return f"{dt.year:04d}-{dt.month:02d}"


def _health(strategy: str, trades: list[Any], initial_equity: float,
            minimum_trades: int, research_pf_threshold: float,
            positive_month_threshold: float) -> StrategyHealth:
    pnls = []
    monthly = defaultdict(float)
    for trade in trades:
        pnl = _value(trade, "net_pnl")
        if not isinstance(pnl, (int, float)) or not isfinite(pnl):
            raise ValueError("Every trade must have a finite numeric net_pnl")
        pnls.append(float(pnl))
        monthly[_month_key(_value(trade, "exit_time"))] += float(pnl)

    wins = [x for x in pnls if x > 0]
    losses = [-x for x in pnls if x < 0]
    breakeven = sum(x == 0 for x in pnls)
    gross_wins, gross_losses = sum(wins), sum(losses)
    pf = gross_wins / gross_losses if gross_losses else (float("inf") if gross_wins else 0.0)

    equity = peak = initial_equity
    max_dd = 0.0
    losing_streak = max_losing_streak = 0
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        if peak > 0:
            max_dd = max(max_dd, (peak - equity) / peak)
        if pnl < 0:
            losing_streak += 1
            max_losing_streak = max(max_losing_streak, losing_streak)
        else:
            losing_streak = 0

    positive_months = sum(value > 0 for value in monthly.values())
    positive_month_pct = positive_months / len(monthly) * 100 if monthly else 0.0
    expectancy = sum(pnls) / len(pnls) if pnls else 0.0
    win_rate = len(wins) / len(pnls) * 100 if pnls else 0.0
    average_win = sum(wins) / len(wins) if wins else 0.0
    average_loss = sum(losses) / len(losses) if losses else 0.0

    reasons = []
    if len(pnls) < minimum_trades:
        status = "insufficient_sample"
        reasons.append(f"Requires at least {minimum_trades} closed trades.")
    elif expectancy <= 0 or pf < 1.0:
        status = "degraded"
        reasons.append("Non-positive expectancy or profit factor below 1.0.")
    elif pf < research_pf_threshold or positive_month_pct < positive_month_threshold:
        status = "watch"
        if pf < research_pf_threshold:
            reasons.append(f"Profit factor below research threshold {research_pf_threshold:.2f}.")
        if positive_month_pct < positive_month_threshold:
            reasons.append(f"Positive-month share below {positive_month_threshold:.1f}%.")
    else:
        status = "research_candidate"
        reasons.append("Passed provisional historical research thresholds; not live approval.")

    return StrategyHealth(
        strategy, len(pnls), len(wins), len(losses), breakeven, win_rate,
        sum(pnls), expectancy, pf, average_win, average_loss,
        max_losing_streak, max_dd * 100, positive_month_pct, status, tuple(reasons)
    )


def analyze_strategy_performance(
    trades: Iterable[Any],
    *,
    initial_equity: float = 10_000.0,
    minimum_trades: int = 30,
    research_pf_threshold: float = 1.20,
    positive_month_threshold: float = 60.0,
) -> PerformanceReport:
    """Group closed trades by strategy and calculate auditable health metrics.

    Input trades require `strategy`, `net_pnl`, and `exit_time`. The order given
    is treated as chronological within each strategy; callers should sort by
    exit_time before analysis. No automatic strategy disabling is performed.
    """
    if not isfinite(initial_equity) or initial_equity <= 0:
        raise ValueError("initial_equity must be positive and finite")
    if minimum_trades < 1:
        raise ValueError("minimum_trades must be at least 1")
    if research_pf_threshold <= 1:
        raise ValueError("research_pf_threshold must exceed 1")
    if not 0 <= positive_month_threshold <= 100:
        raise ValueError("positive_month_threshold must be between 0 and 100")

    grouped: dict[str, list[Any]] = defaultdict(list)
    all_trades = list(trades)
    for trade in all_trades:
        strategy = _value(trade, "strategy")
        if not isinstance(strategy, str) or not strategy.strip():
            raise ValueError("Every trade must have a non-empty strategy")
        grouped[strategy].append(trade)

    health = tuple(
        _health(name, sorted(rows, key=lambda t: _month_key(_value(t, "exit_time"))),
                initial_equity, minimum_trades, research_pf_threshold,
                positive_month_threshold)
        for name, rows in sorted(grouped.items())
    )
    return PerformanceReport(
        initial_equity, len(all_trades),
        sum(float(_value(t, "net_pnl")) for t in all_trades),
        health,
        (
            "Closed-trade analysis only; open-position mark-to-market risk is excluded.",
            "Monthly consistency uses months represented in the supplied trade history only.",
            "Small samples are explicitly marked insufficient; thresholds are provisional.",
            "Research-candidate status is not statistical proof and never enables live execution.",
            "Results depend on data quality, costs, fill assumptions and instrument specifications.",
        )
    )
