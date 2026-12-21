"""Conservative single-position OHLCV backtester for strategy research."""

from __future__ import annotations
from dataclasses import dataclass
from .features import build_features
from .market_data import Candle
from .models import Side
from .strategies import StrategySignal, trend_breakout, mean_reversion


@dataclass(frozen=True)
class BacktestConfig:
    initial_equity: float = 10_000.0
    risk_fraction: float = 0.0025
    fee_rate: float = 0.0005
    slippage_rate: float = 0.0002
    minimum_reward_risk: float = 2.0


@dataclass(frozen=True)
class Trade:
    strategy: str
    side: str
    entry_time: str
    exit_time: str
    entry_price: float
    exit_price: float
    quantity: float
    gross_pnl: float
    fees: float
    net_pnl: float
    exit_reason: str


@dataclass(frozen=True)
class BacktestResult:
    initial_equity: float
    final_equity: float
    net_profit: float
    return_pct: float
    max_drawdown_pct: float
    trade_count: int
    win_rate_pct: float
    profit_factor: float
    trades: tuple[Trade, ...]


def run_backtest(
    candles: tuple[Candle, ...] | list[Candle],
    strategy_name: str = "trend_breakout",
    config: BacktestConfig = BacktestConfig(),
    start_index: int = 1,
) -> BacktestResult:
    if strategy_name not in {"trend_breakout", "mean_reversion"}:
        raise ValueError("Unknown strategy")
    if config.initial_equity <= 0 or not 0 < config.risk_fraction <= 0.02:
        raise ValueError("Invalid equity or risk fraction")
    if config.fee_rate < 0 or config.slippage_rate < 0:
        raise ValueError("Fees and slippage cannot be negative")
    if len(candles) < 60:
        raise ValueError("At least 60 candles are required for warm-up and testing")
    if not isinstance(start_index, int) or start_index < 1 or start_index >= len(candles):
        raise ValueError("start_index must be an integer within the candle range")

    features = build_features(candles)
    equity = config.initial_equity
    peak = equity
    max_dd = 0.0
    trades: list[Trade] = []
    position = None

    for i in range(start_index, len(features)):
        bar = features[i].candle

        # Manage any existing position before considering a new signal.
        if position is not None:
            exit_price = None
            exit_reason = ""
            if position["side"] is Side.LONG:
                stop_hit = bar.low <= position["stop"]
                target_hit = bar.high >= position["target"]
            else:
                stop_hit = bar.high >= position["stop"]
                target_hit = bar.low <= position["target"]

            # If both levels trade inside one OHLC bar, assume the adverse stop was hit first.
            if stop_hit:
                # A stop crossed by the bar open is filled at the worse opening
                # price, not at the unavailable stop level.
                if position["side"] is Side.LONG:
                    exit_price = min(position["stop"], bar.open)
                else:
                    exit_price = max(position["stop"], bar.open)
                exit_reason = "stop"
            elif target_hit:
                exit_price, exit_reason = position["target"], "target"

            if exit_price is not None:
                if position["side"] is Side.LONG:
                    actual_exit = exit_price * (1 - config.slippage_rate)
                    gross = (actual_exit - position["entry"]) * position["quantity"]
                else:
                    actual_exit = exit_price * (1 + config.slippage_rate)
                    gross = (position["entry"] - actual_exit) * position["quantity"]
                fees = config.fee_rate * (
                    position["entry"] * position["quantity"] +
                    actual_exit * position["quantity"]
                )
                net = gross - fees
                equity += net
                trades.append(Trade(
                    position["strategy"], position["side"].value,
                    position["entry_time"], bar.timestamp.isoformat(),
                    position["entry"], actual_exit, position["quantity"],
                    gross, fees, net, exit_reason
                ))
                position = None
                peak = max(peak, equity)
                if peak > 0:
                    max_dd = max(max_dd, (peak - equity) / peak)

        # Signal from completed previous bar; enter at current bar open to avoid look-ahead.
        if position is None and i >= 1:
            signal_row = features[i - 1]
            signal = (trend_breakout(signal_row) if strategy_name == "trend_breakout"
                      else mean_reversion(signal_row))
            if signal is None or signal.reward_risk < config.minimum_reward_risk:
                continue

            entry_ref = bar.open
            if signal.side is Side.LONG:
                entry = entry_ref * (1 + config.slippage_rate)
                stop = entry - signal.stop_distance
                target = entry + signal.stop_distance * signal.reward_risk
            else:
                entry = entry_ref * (1 - config.slippage_rate)
                stop = entry + signal.stop_distance
                target = entry - signal.stop_distance * signal.reward_risk

            risk_budget = equity * config.risk_fraction
            quantity = risk_budget / signal.stop_distance
            if quantity <= 0 or not all(map(lambda x: x > 0, (entry, stop, target))):
                continue
            position = {
                "side": signal.side, "entry": entry, "stop": stop, "target": target,
                "quantity": quantity, "strategy": signal.strategy,
                "entry_time": bar.timestamp.isoformat()
            }

    # Mark any final open position at the last close; no future bar is assumed.
    if position is not None:
        last = candles[-1]
        if position["side"] is Side.LONG:
            exit_price = last.close * (1 - config.slippage_rate)
            gross = (exit_price - position["entry"]) * position["quantity"]
        else:
            exit_price = last.close * (1 + config.slippage_rate)
            gross = (position["entry"] - exit_price) * position["quantity"]
        fees = config.fee_rate * (
            position["entry"] * position["quantity"] +
            exit_price * position["quantity"]
        )
        net = gross - fees
        equity += net
        trades.append(Trade(
            position["strategy"], position["side"].value,
            position["entry_time"], last.timestamp.isoformat(),
            position["entry"], exit_price, position["quantity"],
            gross, fees, net, "end_of_data"
        ))
        peak = max(peak, equity)
        if peak > 0:
            max_dd = max(max_dd, (peak - equity) / peak)

    wins = [t.net_pnl for t in trades if t.net_pnl > 0]
    losses = [-t.net_pnl for t in trades if t.net_pnl < 0]
    gross_wins, gross_losses = sum(wins), sum(losses)
    pf = gross_wins / gross_losses if gross_losses else (float("inf") if gross_wins else 0.0)
    net_profit = equity - config.initial_equity
    return BacktestResult(
        config.initial_equity, equity, net_profit,
        net_profit / config.initial_equity * 100,
        max_dd * 100, len(trades),
        len(wins) / len(trades) * 100 if trades else 0.0,
        pf, tuple(trades)
    )
