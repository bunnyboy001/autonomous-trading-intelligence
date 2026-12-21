"""Shared-capital, multi-instrument portfolio backtester (research baseline)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite

from .backtest import BacktestConfig, _exit_at_open, _exit_in_bar, _quantity_for_stop_risk
from .features import build_features
from .market_data import Candle
from .models import Side
from .strategies import mean_reversion, trend_breakout


@dataclass(frozen=True)
class PortfolioConfig:
    backtest: BacktestConfig = BacktestConfig()
    max_positions: int = 3
    max_open_risk_fraction: float = 0.005
    max_daily_loss_fraction: float = 0.01

    def __post_init__(self):
        if self.max_positions < 1:
            raise ValueError("max_positions must be at least 1")
        if not 0 < self.max_open_risk_fraction <= 0.05:
            raise ValueError("max_open_risk_fraction must be in (0, 0.05]")
        if not 0 < self.max_daily_loss_fraction <= 0.10:
            raise ValueError("max_daily_loss_fraction must be in (0, 0.10]")


@dataclass(frozen=True)
class PortfolioTrade:
    symbol: str
    strategy: str
    side: str
    entry_time: str
    exit_time: str
    entry_price: float
    exit_price: float
    quantity: float
    initial_risk: float
    gross_pnl: float
    fees: float
    net_pnl: float
    exit_reason: str


@dataclass(frozen=True)
class PortfolioResult:
    initial_equity: float
    final_equity: float
    net_profit: float
    return_pct: float
    max_realized_drawdown_pct: float
    trade_count: int
    win_rate_pct: float
    profit_factor: float
    rejected_entries: int
    trades: tuple[PortfolioTrade, ...]


def _signal(strategy: str, row):
    if strategy == "trend_breakout":
        return trend_breakout(row)
    if strategy == "mean_reversion":
        return mean_reversion(row)
    raise ValueError(f"Unsupported strategy: {strategy}")


def run_portfolio_backtest(
    markets: dict[str, tuple[Candle, ...] | list[Candle]],
    strategy_names: tuple[str, ...] = ("trend_breakout", "mean_reversion"),
    config: PortfolioConfig = PortfolioConfig(),
) -> PortfolioResult:
    """Run shared-capital simulation across instruments and strategy candidates.

    Each instrument can hold at most one position. Signals use the prior completed
    candle and fill at the next available candle open. Candidates at the same
    timestamp are ranked by score; entries are accepted only within aggregate
    open-risk, max-position and realized daily-loss limits.
    """
    if not markets:
        raise ValueError("At least one market is required")
    if not strategy_names or any(
        name not in {"trend_breakout", "mean_reversion"} for name in strategy_names
    ):
        raise ValueError("strategy_names must contain supported strategies")
    if len(set(strategy_names)) != len(strategy_names):
        raise ValueError("strategy_names must not contain duplicates")

    features = {}
    by_time = {}
    for symbol, candles in markets.items():
        if not symbol.strip():
            raise ValueError("Symbol labels cannot be empty")
        if len(candles) < 60:
            raise ValueError(f"{symbol}: at least 60 candles are required")
        ordered = list(candles)
        if any(a.timestamp >= b.timestamp for a, b in zip(ordered, ordered[1:])):
            raise ValueError(f"{symbol}: candles must be strictly chronological and unique")
        rows = build_features(ordered)
        features[symbol] = rows
        for index, row in enumerate(rows):
            by_time.setdefault(row.candle.timestamp, []).append((symbol, index, row))

    timeline = sorted(by_time)
    equity = config.backtest.initial_equity
    peak = equity
    max_dd = 0.0
    positions = {}
    trades = []
    rejected = 0
    day_key = None
    day_start_equity = equity
    realized_today = 0.0

    def close_position(symbol, timestamp, raw_exit, reason):
        nonlocal equity, realized_today, peak, max_dd
        pos = positions.pop(symbol)
        actual_exit = raw_exit * (
            1 - config.backtest.slippage_rate
            if pos["side"] is Side.LONG else 1 + config.backtest.slippage_rate
        )
        gross = (
            (actual_exit - pos["entry"]) * pos["quantity"]
            if pos["side"] is Side.LONG else (pos["entry"] - actual_exit) * pos["quantity"]
        )
        fees = config.backtest.fee_rate * (pos["entry"] + actual_exit) * pos["quantity"]
        net = gross - fees
        equity += net
        realized_today += net
        trades.append(PortfolioTrade(
            symbol, pos["strategy"], pos["side"].value,
            pos["entry_time"], timestamp.isoformat(), pos["entry"],
            actual_exit, pos["quantity"], pos["risk"], gross, fees, net, reason
        ))
        peak = max(peak, equity)
        if peak > 0:
            max_dd = max(max_dd, (peak - equity) / peak)

    for timestamp in timeline:
        current_day = timestamp.astimezone(timezone.utc).date()
        if current_day != day_key:
            day_key = current_day
            day_start_equity = equity
            realized_today = 0.0

        # Only opening prices can release capital before the entry decisions.
        for symbol, _, row in by_time[timestamp]:
            pos = positions.get(symbol)
            if pos is not None:
                opening_exit = _exit_at_open(pos["side"], pos["stop"], pos["target"], row.candle.open)
                if opening_exit:
                    close_position(symbol, timestamp, *opening_exit)

        # Build candidates from the previous completed candle; enter at this bar open.
        candidates = []
        for symbol, index, row in by_time[timestamp]:
            if symbol in positions or index == 0:
                continue
            previous = features[symbol][index - 1]
            for strategy in strategy_names:
                candidate = _signal(strategy, previous)
                if candidate is not None and candidate.reward_risk >= config.backtest.minimum_reward_risk:
                    candidates.append((candidate.score, strategy == "trend_breakout",
                                       symbol, row, candidate))
        candidates.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)

        for score, _, symbol, row, candidate in candidates:
            if symbol in positions:
                continue
            if len(positions) >= config.max_positions:
                rejected += 1
                continue
            if realized_today <= -(day_start_equity * config.max_daily_loss_fraction):
                rejected += 1
                continue
            open_risk = sum(p["risk"] for p in positions.values())
            risk_budget = equity * config.backtest.risk_fraction
            remaining = equity * config.max_open_risk_fraction - open_risk
            allowed_risk = min(risk_budget, remaining)
            if allowed_risk <= 0:
                rejected += 1
                continue

            bar = row.candle
            entry = bar.open * (
                1 + config.backtest.slippage_rate
                if candidate.side is Side.LONG
                else 1 - config.backtest.slippage_rate
            )
            stop_distance = candidate.stop_distance
            stop = entry - stop_distance if candidate.side is Side.LONG else entry + stop_distance
            target = (
                entry + stop_distance * candidate.reward_risk
                if candidate.side is Side.LONG
                else entry - stop_distance * candidate.reward_risk
            )
            if not all(isfinite(x) and x > 0 for x in (entry, stop, target, stop_distance)):
                rejected += 1
                continue
            quantity = _quantity_for_stop_risk(allowed_risk, candidate.side, entry, stop, config.backtest)
            positions[symbol] = {
                "side": candidate.side, "entry": entry, "stop": stop,
                "target": target, "quantity": quantity, "risk": allowed_risk,
                "strategy": candidate.strategy, "entry_time": timestamp.isoformat(),
            }

        for symbol, _, row in by_time[timestamp]:
            pos = positions.get(symbol)
            if pos is not None:
                intrabar_exit = (_exit_at_open(pos["side"], pos["stop"], pos["target"], row.candle.open)
                                 or _exit_in_bar(pos["side"], pos["stop"], pos["target"], row.candle))
                if intrabar_exit:
                    close_position(symbol, timestamp, *intrabar_exit)

    # Close remaining positions at each instrument's final available close.
    for symbol, pos in list(positions.items()):
        last = features[symbol][-1].candle
        exit_price = last.close * (
            1 - config.backtest.slippage_rate
            if pos["side"] is Side.LONG
            else 1 + config.backtest.slippage_rate
        )
        gross = (
            (exit_price - pos["entry"]) * pos["quantity"]
            if pos["side"] is Side.LONG
            else (pos["entry"] - exit_price) * pos["quantity"]
        )
        fees = config.backtest.fee_rate * (
            pos["entry"] * pos["quantity"] + exit_price * pos["quantity"]
        )
        net = gross - fees
        equity += net
        trades.append(PortfolioTrade(
            symbol, pos["strategy"], pos["side"].value,
            pos["entry_time"], last.timestamp.isoformat(), pos["entry"],
            exit_price, pos["quantity"], pos["risk"], gross, fees, net,
            "end_of_data",
        ))
        peak = max(peak, equity)
        if peak > 0:
            max_dd = max(max_dd, (peak - equity) / peak)

    wins = [trade.net_pnl for trade in trades if trade.net_pnl > 0]
    losses = [-trade.net_pnl for trade in trades if trade.net_pnl < 0]
    gross_wins, gross_losses = sum(wins), sum(losses)
    profit_factor = (
        gross_wins / gross_losses if gross_losses
        else (float("inf") if gross_wins else 0.0)
    )
    net_profit = equity - config.backtest.initial_equity
    return PortfolioResult(
        config.backtest.initial_equity, equity, net_profit,
        net_profit / config.backtest.initial_equity * 100,
        max_dd * 100, len(trades),
        len(wins) / len(trades) * 100 if trades else 0.0,
        profit_factor, rejected, tuple(trades),
    )
