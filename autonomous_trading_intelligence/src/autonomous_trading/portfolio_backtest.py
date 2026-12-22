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
    max_drawdown_pct: float
    peak_equity: float
    equity_curve: tuple["PortfolioEquityMark", ...]
    trade_count: int
    win_rate_pct: float
    profit_factor: float
    rejected_entries: int
    trades: tuple[PortfolioTrade, ...]


@dataclass(frozen=True)
class PortfolioEquityMark:
    timestamp: str
    phase: str
    realized_equity: float
    unrealized_pnl: float
    marked_equity: float
    peak_equity: float
    drawdown_fraction: float
    daily_baseline_equity: float
    daily_loss_locked: bool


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
    """Run synchronized shared-capital simulation with completed-bar marks."""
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
    synchronized_timestamps = None
    for symbol, candles in markets.items():
        if not symbol.strip():
            raise ValueError("Symbol labels cannot be empty")
        if len(candles) < 60:
            raise ValueError(f"{symbol}: at least 60 candles are required")
        ordered = list(candles)
        if any(a.timestamp >= b.timestamp for a, b in zip(ordered, ordered[1:])):
            raise ValueError(f"{symbol}: candles must be strictly chronological and unique")
        if any(c.timestamp.tzinfo is None or c.timestamp.utcoffset() is None for c in ordered):
            raise ValueError(f"{symbol}: candle timestamps must be timezone-aware")
        if any(
            not all(isfinite(value) for value in (c.open, c.high, c.low, c.close, c.volume))
            or min(c.open, c.high, c.low, c.close) <= 0
            or c.volume < 0
            or c.high < max(c.open, c.close, c.low)
            or c.low > min(c.open, c.close, c.high)
            for c in ordered
        ):
            raise ValueError(f"{symbol}: candle prices or OHLCV values are invalid")
        timestamps = tuple(c.timestamp.astimezone(timezone.utc) for c in ordered)
        if synchronized_timestamps is None:
            synchronized_timestamps = timestamps
        elif timestamps != synchronized_timestamps:
            raise ValueError(f"{symbol}: market timestamps are missing or unsynchronized")
        rows = build_features(ordered)
        features[symbol] = rows
        for index, row in enumerate(rows):
            timestamp = row.candle.timestamp.astimezone(timezone.utc)
            by_time.setdefault(timestamp, []).append((symbol, index, row))

    timeline = sorted(by_time)
    realized_equity = config.backtest.initial_equity
    realized_peak = realized_equity
    max_realized_drawdown = 0.0
    peak_equity = realized_equity
    max_marked_drawdown = 0.0
    positions = {}
    trades = []
    rejected = 0
    day_key = None
    day_start_equity = realized_equity
    daily_loss_locked = False
    previous_marked_equity = realized_equity
    equity_curve = []

    def close_position(symbol, timestamp, raw_exit, reason):
        nonlocal realized_equity, realized_peak, max_realized_drawdown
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
        realized_equity += net
        trades.append(PortfolioTrade(
            symbol, pos["strategy"], pos["side"].value,
            pos["entry_time"], timestamp.isoformat(), pos["entry"],
            actual_exit, pos["quantity"], pos["risk"], gross, fees, net, reason
        ))
        realized_peak = max(realized_peak, realized_equity)
        if realized_peak > 0:
            max_realized_drawdown = max(
                max_realized_drawdown,
                (realized_peak - realized_equity) / realized_peak,
            )

    def unrealized_pnl(prices):
        total = 0.0
        for symbol, pos in positions.items():
            if symbol not in prices:
                raise ValueError(f"{symbol}: missing mark price for an open position")
            price = prices[symbol]
            exit_fill = price * (
                1 - config.backtest.slippage_rate
                if pos["side"] is Side.LONG else 1 + config.backtest.slippage_rate
            )
            direction = 1.0 if pos["side"] is Side.LONG else -1.0
            gross = direction * (exit_fill - pos["entry"]) * pos["quantity"]
            fees = config.backtest.fee_rate * (pos["entry"] + exit_fill) * pos["quantity"]
            total += gross - fees
        return total

    def mark(timestamp, phase, prices):
        nonlocal peak_equity, max_marked_drawdown, daily_loss_locked
        nonlocal previous_marked_equity
        unrealized = unrealized_pnl(prices)
        marked_equity = realized_equity + unrealized
        if not isfinite(marked_equity):
            raise ValueError("Portfolio marked equity is non-finite")
        peak_equity = max(peak_equity, marked_equity)
        drawdown = max(0.0, (peak_equity - marked_equity) / peak_equity)
        max_marked_drawdown = max(max_marked_drawdown, drawdown)
        if marked_equity <= day_start_equity * (1 - config.max_daily_loss_fraction) + 1e-9:
            daily_loss_locked = True
        equity_curve.append(PortfolioEquityMark(
            timestamp=timestamp.isoformat(),
            phase=phase,
            realized_equity=realized_equity,
            unrealized_pnl=unrealized,
            marked_equity=marked_equity,
            peak_equity=peak_equity,
            drawdown_fraction=drawdown,
            daily_baseline_equity=day_start_equity,
            daily_loss_locked=daily_loss_locked,
        ))
        previous_marked_equity = marked_equity
        return marked_equity

    for timestamp in timeline:
        current_day = timestamp.date()
        if current_day != day_key:
            day_key = current_day
            day_start_equity = previous_marked_equity
            daily_loss_locked = False

        current_rows = by_time[timestamp]
        open_prices = {symbol: row.candle.open for symbol, _, row in current_rows}
        close_prices = {symbol: row.candle.close for symbol, _, row in current_rows}
        # Sample opening gaps before stop execution and before allowing new risk.
        mark(timestamp, "open", open_prices)

        for symbol, _, row in current_rows:
            pos = positions.get(symbol)
            if pos is not None:
                opening_exit = _exit_at_open(pos["side"], pos["stop"], pos["target"], row.candle.open)
                if opening_exit:
                    close_position(symbol, timestamp, *opening_exit)

        marked_at_open = mark(timestamp, "post_open_fills", open_prices)

        # Build candidates from the previous completed candle; enter at this bar open.
        candidates = []
        for symbol, index, row in current_rows:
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
            if daily_loss_locked:
                rejected += 1
                continue
            open_risk = sum(p["risk"] for p in positions.values())
            risk_budget = marked_at_open * config.backtest.risk_fraction
            remaining = marked_at_open * config.max_open_risk_fraction - open_risk
            allowed_risk = min(risk_budget, remaining)
            if allowed_risk <= marked_at_open * 1e-6:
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

        for symbol, _, row in current_rows:
            pos = positions.get(symbol)
            if pos is not None:
                intrabar_exit = (_exit_at_open(pos["side"], pos["stop"], pos["target"], row.candle.open)
                                 or _exit_in_bar(pos["side"], pos["stop"], pos["target"], row.candle))
                if intrabar_exit:
                    close_position(symbol, timestamp, *intrabar_exit)
        mark(timestamp, "close", close_prices)

    # Close remaining positions at each instrument's final available close.
    for symbol, pos in list(positions.items()):
        positions.pop(symbol)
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
        realized_equity += net
        trades.append(PortfolioTrade(
            symbol, pos["strategy"], pos["side"].value,
            pos["entry_time"], last.timestamp.isoformat(), pos["entry"],
            exit_price, pos["quantity"], pos["risk"], gross, fees, net,
            "end_of_data",
        ))
        realized_peak = max(realized_peak, realized_equity)
        if realized_peak > 0:
            max_realized_drawdown = max(
                max_realized_drawdown,
                (realized_peak - realized_equity) / realized_peak,
            )
    if positions:
        raise RuntimeError("Portfolio closeout left open positions")

    final_timestamp = timeline[-1]
    peak_equity = max(peak_equity, realized_equity)
    final_drawdown = max(0.0, (peak_equity - realized_equity) / peak_equity)
    max_marked_drawdown = max(max_marked_drawdown, final_drawdown)
    if realized_equity <= day_start_equity * (1 - config.max_daily_loss_fraction) + 1e-9:
        daily_loss_locked = True
    equity_curve.append(PortfolioEquityMark(
        timestamp=final_timestamp.isoformat(),
        phase="final_closeout",
        realized_equity=realized_equity,
        unrealized_pnl=0.0,
        marked_equity=realized_equity,
        peak_equity=peak_equity,
        drawdown_fraction=final_drawdown,
        daily_baseline_equity=day_start_equity,
        daily_loss_locked=daily_loss_locked,
    ))

    wins = [trade.net_pnl for trade in trades if trade.net_pnl > 0]
    losses = [-trade.net_pnl for trade in trades if trade.net_pnl < 0]
    gross_wins, gross_losses = sum(wins), sum(losses)
    profit_factor = (
        gross_wins / gross_losses if gross_losses
        else (float("inf") if gross_wins else 0.0)
    )
    net_profit = realized_equity - config.backtest.initial_equity
    return PortfolioResult(
        config.backtest.initial_equity, realized_equity, net_profit,
        net_profit / config.backtest.initial_equity * 100,
        max_realized_drawdown * 100, max_marked_drawdown * 100, peak_equity,
        tuple(equity_curve), len(trades),
        len(wins) / len(trades) * 100 if trades else 0.0,
        profit_factor, rejected, tuple(trades),
    )
