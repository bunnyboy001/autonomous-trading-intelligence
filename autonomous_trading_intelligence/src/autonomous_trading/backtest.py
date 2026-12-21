"""Conservative single-position OHLCV backtester for strategy research."""

from __future__ import annotations
from dataclasses import dataclass
from math import isfinite
from typing import Mapping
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

    def __post_init__(self):
        if (not all(isfinite(x) for x in (
                self.initial_equity, self.risk_fraction, self.fee_rate,
                self.slippage_rate, self.minimum_reward_risk))
                or self.initial_equity <= 0 or not 0 < self.risk_fraction <= 0.02
                or not 0 <= self.fee_rate < 1 or not 0 <= self.slippage_rate < 1
                or self.minimum_reward_risk <= 0):
            raise ValueError("Invalid backtest configuration")


def _exit_at_open(side: Side, stop: float, target: float, price: float):
    if side is Side.LONG:
        if price <= stop:
            return price, "stop"
        if price >= target:
            return target, "target"
    else:
        if price >= stop:
            return price, "stop"
        if price <= target:
            return target, "target"
    return None


def _exit_in_bar(side: Side, stop: float, target: float, bar: Candle):
    stop_hit = bar.low <= stop if side is Side.LONG else bar.high >= stop
    target_hit = bar.high >= target if side is Side.LONG else bar.low <= target
    if stop_hit:
        return stop, "stop"
    if target_hit:
        return target, "target"
    return None


def _quantity_for_stop_risk(
    budget: float, side: Side, entry: float, stop: float, config: BacktestConfig,
) -> float:
    stop_fill = stop * (1 - config.slippage_rate if side is Side.LONG else 1 + config.slippage_rate)
    price_loss = entry - stop_fill if side is Side.LONG else stop_fill - entry
    costs = (entry + stop_fill) * config.fee_rate
    return budget / (price_loss + costs)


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
    strategy_parameters: Mapping[str, float] | None = None,
) -> BacktestResult:
    if strategy_name not in {"trend_breakout", "mean_reversion"}:
        raise ValueError("Unknown strategy")
    if len(candles) < 60:
        raise ValueError("At least 60 candles are required for warm-up and testing")
    if any(a.timestamp >= b.timestamp for a, b in zip(candles, candles[1:])):
        raise ValueError("Candles must be strictly chronological and unique")
    if not isinstance(start_index, int) or start_index < 1 or start_index >= len(candles):
        raise ValueError("start_index must be an integer within the candle range")

    parameters = dict(strategy_parameters or {})
    valid_parameters = {"minimum_score", "stop_atr_multiplier", "reward_risk"}
    if set(parameters) - valid_parameters:
        raise ValueError("Unknown strategy parameter")
    if any(not isfinite(value) for value in parameters.values()):
        raise ValueError("Strategy parameters must be finite")
    if ("minimum_score" in parameters and not 0 <= parameters["minimum_score"] <= 1
            or "stop_atr_multiplier" in parameters and parameters["stop_atr_multiplier"] <= 0
            or "reward_risk" in parameters and parameters["reward_risk"] <= 0):
        raise ValueError("Invalid strategy parameter")
    features = build_features(candles)
    equity = config.initial_equity
    peak = equity
    max_dd = 0.0
    trades: list[Trade] = []
    position = None

    def close_position(bar: Candle, exit_price: float, exit_reason: str) -> None:
        nonlocal equity, peak, max_dd, position
        if position["side"] is Side.LONG:
            actual_exit = exit_price * (1 - config.slippage_rate)
            gross = (actual_exit - position["entry"]) * position["quantity"]
        else:
            actual_exit = exit_price * (1 + config.slippage_rate)
            gross = (position["entry"] - actual_exit) * position["quantity"]
        fees = config.fee_rate * (position["entry"] + actual_exit) * position["quantity"]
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

    for i in range(start_index, len(features)):
        bar = features[i].candle
        if position is not None:
            opening_exit = _exit_at_open(position["side"], position["stop"], position["target"], bar.open)
            if opening_exit:
                close_position(bar, *opening_exit)

        # Only opening prices and prior completed signals are available here.
        if position is None and i >= 1:
            signal_row = features[i - 1]
            signal = (trend_breakout(signal_row, **parameters)
                      if strategy_name == "trend_breakout"
                      else mean_reversion(signal_row, **parameters))
            if signal is not None and signal.reward_risk >= config.minimum_reward_risk:
                entry_ref = bar.open
                if signal.side is Side.LONG:
                    entry = entry_ref * (1 + config.slippage_rate)
                    stop = entry - signal.stop_distance
                    target = entry + signal.stop_distance * signal.reward_risk
                else:
                    entry = entry_ref * (1 - config.slippage_rate)
                    stop = entry + signal.stop_distance
                    target = entry - signal.stop_distance * signal.reward_risk
                if all(isfinite(x) and x > 0 for x in (entry, stop, target, signal.stop_distance, equity)):
                    quantity = _quantity_for_stop_risk(equity * config.risk_fraction, signal.side, entry, stop, config)
                    position = {
                        "side": signal.side, "entry": entry, "stop": stop, "target": target,
                        "quantity": quantity, "strategy": signal.strategy,
                        "entry_time": bar.timestamp.isoformat()
                    }

        if position is not None:
            intrabar_exit = (_exit_at_open(position["side"], position["stop"], position["target"], bar.open)
                             or _exit_in_bar(position["side"], position["stop"], position["target"], bar))
            if intrabar_exit:
                close_position(bar, *intrabar_exit)
            else:
                direction = 1 if position["side"] is Side.LONG else -1
                mark_exit = bar.close * (1 - direction * config.slippage_rate)
                gross = direction * (mark_exit - position["entry"]) * position["quantity"]
                fees = config.fee_rate * (position["entry"] + mark_exit) * position["quantity"]
                marked_equity = equity + gross - fees
                peak = max(peak, marked_equity)
                if peak > 0:
                    max_dd = max(max_dd, (peak - marked_equity) / peak)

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
