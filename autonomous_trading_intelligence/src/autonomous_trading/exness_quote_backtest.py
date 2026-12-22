"""Quote-aware historical XAUUSD research backtest using bid/ask candles.

Signals are calculated from midpoint candles. Entries and exits use executable
quote sides (ask to buy, bid to sell), with explicit slippage, commission and
approximate overnight swap charges. This is a research simulator, not a broker
fill model.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from math import isfinite

from .exness_execution_costs import ExnessExecutionSpec
from .exness_account_constraints import ExnessAccountConstraints
from .exness_quote_candles import ExnessQuoteCandle
from .features import build_features
from .market_data import Candle
from .models import Side
from .strategies import mean_reversion, range_rejection, trend_breakout


@dataclass(frozen=True)
class ExnessQuoteBacktestConfig:
    initial_equity_usd: float = 10_000.0
    risk_fraction: float = 0.0025
    minimum_reward_risk: float = 2.0
    strategy: str = "trend_breakout"
    minimum_score: float = 0.70
    stop_atr_multiplier: float = 1.5
    reward_risk: float = 2.0

    def __post_init__(self) -> None:
        values = (self.initial_equity_usd, self.risk_fraction,
                  self.minimum_reward_risk, self.minimum_score,
                  self.stop_atr_multiplier, self.reward_risk)
        if not all(isfinite(v) for v in values):
            raise ValueError("Backtest configuration must be finite")
        if self.initial_equity_usd <= 0 or not 0 < self.risk_fraction <= 0.02:
            raise ValueError("Invalid initial equity or risk fraction")
        if self.minimum_reward_risk <= 0 or not 0 <= self.minimum_score <= 1:
            raise ValueError("Invalid signal thresholds")
        if self.stop_atr_multiplier <= 0 or self.reward_risk <= 0:
            raise ValueError("Stop and reward/risk settings must be positive")
        if self.strategy not in {"trend_breakout", "mean_reversion", "range_rejection"}:
            raise ValueError("Unsupported strategy")


@dataclass(frozen=True)
class ExnessQuoteTrade:
    side: str
    entry_time: str
    exit_time: str
    quantity_lots: float
    entry_fill: float
    exit_fill: float
    gross_pnl_usd: float
    commission_usd: float
    swap_usd: float
    net_pnl_usd: float
    exit_reason: str
    holding_nights: int


@dataclass(frozen=True)
class ExnessQuoteBacktestResult:
    initial_equity_usd: float
    final_equity_usd: float
    net_profit_usd: float
    return_pct: float
    max_drawdown_pct: float
    trade_count: int
    win_rate_pct: float
    profit_factor: float
    trades: tuple[ExnessQuoteTrade, ...]


def _mid_candle(bar: ExnessQuoteCandle) -> Candle:
    return Candle(
        timestamp=bar.timestamp,
        open=bar.mid.open,
        high=bar.mid.high,
        low=bar.mid.low,
        close=bar.mid.close,
        volume=float(bar.tick_count),
    )


def run_exness_quote_backtest(
    candles: tuple[ExnessQuoteCandle, ...] | list[ExnessQuoteCandle],
    *,
    spec: ExnessExecutionSpec,
    account_constraints: ExnessAccountConstraints,
    config: ExnessQuoteBacktestConfig = ExnessQuoteBacktestConfig(),
) -> ExnessQuoteBacktestResult:
    """Run a single-position XAUUSD backtest on ordered bid/ask quote candles.

    Lot sizing is rounded to caller-supplied broker volume constraints and
    checked against an effective leverage-based margin estimate. Swap is
    charged at configured local rollover crossings, including the configured
    triple-swap weekday. All account settings must be independently verified.
    """
    if len(candles) < 60:
        raise ValueError("At least 60 quote candles are required")
    if any(a.timestamp >= b.timestamp for a, b in zip(candles, candles[1:])):
        raise ValueError("Quote candles must be strictly chronological")
    interval = candles[0].interval
    if any(c.interval != interval for c in candles):
        raise ValueError("All quote candles must use one interval")
    for c in candles:
        if c.timestamp.tzinfo is None or c.timestamp.utcoffset() is None:
            raise ValueError("Quote candle timestamps must be timezone-aware")
        values = (c.bid.open, c.bid.high, c.bid.low, c.bid.close,
                  c.ask.open, c.ask.high, c.ask.low, c.ask.close,
                  c.mid.open, c.mid.high, c.mid.low, c.mid.close,
                  c.average_spread, c.maximum_spread)
        if not all(isfinite(x) for x in values) or min(values[:12]) <= 0:
            raise ValueError("Quote candle prices must be positive and finite")
        for price_bar in (c.bid, c.ask, c.mid):
            if (price_bar.high < max(price_bar.open, price_bar.close, price_bar.low)
                    or price_bar.low > min(price_bar.open, price_bar.close, price_bar.high)):
                raise ValueError("Invalid quote candle OHLC")
        if c.tick_count < 1 or c.average_spread < 0 or c.maximum_spread < c.average_spread:
            raise ValueError("Invalid quote candle spread or tick count")
    if spec.symbol != "XAUUSDm":
        raise ValueError("Execution spec symbol must match verified XAUUSDm input")

    midpoint_candles = [_mid_candle(c) for c in candles]
    features = build_features(midpoint_candles)
    equity = config.initial_equity_usd
    peak = equity
    max_drawdown = 0.0
    trades: list[ExnessQuoteTrade] = []
    position = None

    def close(bar: ExnessQuoteCandle, raw_exit: float, reason: str) -> None:
        nonlocal equity, peak, max_drawdown, position
        p = position
        slip = spec.slippage_price_per_side
        exit_fill = raw_exit - slip if p["side"] is Side.LONG else raw_exit + slip
        direction = 1 if p["side"] is Side.LONG else -1
        gross = direction * (exit_fill - p["entry_fill"]) * p["lots"] * spec.contract_size_oz_per_lot
        commission = 2 * spec.commission_usd_per_lot_per_side * p["lots"]
        swap_rate = (spec.long_swap_usd_per_lot_per_night
                     if p["side"] is Side.LONG else spec.short_swap_usd_per_lot_per_night)
        nights, swap = account_constraints.rollover_charges(
            entry_time=p["entry_time"], exit_time=bar.timestamp,
            lots=p["lots"], swap_usd_per_lot_per_night=swap_rate,
        )
        net = gross - commission + swap
        equity += net
        trades.append(ExnessQuoteTrade(
            p["side"].value, p["entry_time"].isoformat(), bar.timestamp.isoformat(),
            p["lots"], p["entry_fill"], exit_fill, gross, commission, swap,
            net, reason, nights,
        ))
        position = None
        peak = max(peak, equity)
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - equity) / peak)

    for i in range(1, len(candles)):
        bar = candles[i]
        if position is not None:
            if position["side"] is Side.LONG:
                opening = bar.bid.open
                stop_hit = bar.bid.low <= position["stop"]
                target_hit = bar.bid.high >= position["target"]
            else:
                opening = bar.ask.open
                stop_hit = bar.ask.high >= position["stop"]
                target_hit = bar.ask.low <= position["target"]
            if ((position["side"] is Side.LONG and opening <= position["stop"])
                    or (position["side"] is Side.SHORT and opening >= position["stop"])):
                close(bar, opening, "stop_gap")
            elif ((position["side"] is Side.LONG and opening >= position["target"])
                    or (position["side"] is Side.SHORT and opening <= position["target"])):
                close(bar, position["target"], "target_gap")
            elif stop_hit:
                close(bar, position["stop"], "stop")
            elif target_hit:
                close(bar, position["target"], "target")

        if position is None:
            row = features[i - 1]
            if config.strategy == "trend_breakout":
                signal = trend_breakout(
                    row, minimum_score=config.minimum_score,
                    stop_atr_multiplier=config.stop_atr_multiplier,
                    reward_risk=config.reward_risk,
                )
            elif config.strategy == "mean_reversion":
                signal = mean_reversion(
                    row, minimum_score=config.minimum_score,
                    stop_atr_multiplier=config.stop_atr_multiplier,
                    reward_risk=config.reward_risk,
                )
            else:
                signal = range_rejection(
                    row, minimum_score=config.minimum_score,
                    stop_atr_multiplier=config.stop_atr_multiplier,
                    reward_risk=config.reward_risk,
                )
            if signal is not None and signal.reward_risk >= config.minimum_reward_risk:
                slip = spec.slippage_price_per_side
                entry_quote = bar.ask.open if signal.side is Side.LONG else bar.bid.open
                entry_fill = entry_quote + slip if signal.side is Side.LONG else entry_quote - slip
                stop = (entry_fill - signal.stop_distance if signal.side is Side.LONG
                        else entry_fill + signal.stop_distance)
                target = (entry_fill + signal.stop_distance * signal.reward_risk
                          if signal.side is Side.LONG
                          else entry_fill - signal.stop_distance * signal.reward_risk)
                stop_quote = stop
                entry_spread = bar.ask.open - bar.bid.open
                estimated_round_trip_cost_per_lot = (
                    (entry_spread + 2 * slip) * spec.contract_size_oz_per_lot
                    + 2 * spec.commission_usd_per_lot_per_side
                )
                risk_per_lot = (
                    signal.stop_distance * spec.contract_size_oz_per_lot
                    + estimated_round_trip_cost_per_lot
                )
                budget = equity * config.risk_fraction
                raw_lots = budget / risk_per_lot if risk_per_lot > 0 else 0
                lots = account_constraints.round_lots_down(raw_lots)
                required_margin = (account_constraints.required_margin_usd(
                    price=entry_fill, lots=lots,
                    contract_size_oz_per_lot=spec.contract_size_oz_per_lot,
                ) if lots > 0 else float("inf"))
                if (lots > 0 and isfinite(lots) and required_margin <= equity
                        and stop_quote > 0 and target > 0 and entry_fill > 0):
                    position = {
                        "side": signal.side, "entry_fill": entry_fill,
                        "stop": stop, "target": target, "lots": lots,
                        "entry_time": bar.timestamp,
                    }

        marked = equity
        if position is not None:
            mark_quote = bar.bid.close if position["side"] is Side.LONG else bar.ask.close
            mark_exit = (mark_quote - spec.slippage_price_per_side
                         if position["side"] is Side.LONG
                         else mark_quote + spec.slippage_price_per_side)
            direction = 1 if position["side"] is Side.LONG else -1
            unrealized = direction * (mark_exit - position["entry_fill"]) * position["lots"] * spec.contract_size_oz_per_lot
            marked = equity + unrealized
        peak = max(peak, marked)
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - marked) / peak)

    if position is not None:
        last = candles[-1]
        close(last, last.bid.close if position["side"] is Side.LONG else last.ask.close, "end_of_data")

    wins = [t.net_pnl_usd for t in trades if t.net_pnl_usd > 0]
    losses = [-t.net_pnl_usd for t in trades if t.net_pnl_usd < 0]
    gross_wins, gross_losses = sum(wins), sum(losses)
    profit_factor = gross_wins / gross_losses if gross_losses else (float("inf") if gross_wins else 0.0)
    net = equity - config.initial_equity_usd
    return ExnessQuoteBacktestResult(
        config.initial_equity_usd, equity, net,
        net / config.initial_equity_usd * 100, max_drawdown * 100,
        len(trades), len(wins) / len(trades) * 100 if trades else 0.0,
        profit_factor, tuple(trades),
    )
