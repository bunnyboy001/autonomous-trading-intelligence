"""Rule-based research strategies. Signals are evaluated only on completed bars."""

from __future__ import annotations
from dataclasses import dataclass
from .features import FeatureRow
from .models import Side


@dataclass(frozen=True)
class StrategySignal:
    side: Side
    stop_distance: float
    reward_risk: float
    score: float
    strategy: str
    reason: str


def trend_breakout(row: FeatureRow, minimum_score: float = 0.70) -> StrategySignal | None:
    c = row.candle
    if None in (row.ema_fast, row.ema_slow, row.rsi, row.atr, row.prior_high, row.prior_low):
        return None
    if row.atr <= 0:
        return None

    # Breakout is measured against the prior lookback window, excluding this candle.
    if c.close > row.prior_high and row.ema_fast > row.ema_slow and 52 <= row.rsi <= 75:
        score = min(1.0, 0.55 + (row.rsi - 52) / 100 + 0.15)
        if score >= minimum_score:
            return StrategySignal(Side.LONG, 1.5 * row.atr, 2.0, score,
                                  "trend_breakout", "Close above prior range with bullish EMA alignment.")
    if c.close < row.prior_low and row.ema_fast < row.ema_slow and 25 <= row.rsi <= 48:
        score = min(1.0, 0.55 + (48 - row.rsi) / 100 + 0.15)
        if score >= minimum_score:
            return StrategySignal(Side.SHORT, 1.5 * row.atr, 2.0, score,
                                  "trend_breakout", "Close below prior range with bearish EMA alignment.")
    return None


def mean_reversion(row: FeatureRow, minimum_score: float = 0.72) -> StrategySignal | None:
    if None in (row.ema_slow, row.rsi, row.atr):
        return None
    if row.atr <= 0:
        return None
    # Only fade a stretched move when the broader close is not accelerating in the same direction.
    distance = (row.candle.close - row.ema_slow) / row.atr
    if row.rsi <= 25 and distance <= -1.5:
        score = min(1.0, 0.72 + (25 - row.rsi) / 100)
        if score >= minimum_score:
            return StrategySignal(Side.LONG, 1.25 * row.atr, 2.0, score,
                                  "mean_reversion", "Oversold and extended below slow EMA.")
    if row.rsi >= 75 and distance >= 1.5:
        score = min(1.0, 0.72 + (row.rsi - 75) / 100)
        if score >= minimum_score:
            return StrategySignal(Side.SHORT, 1.25 * row.atr, 2.0, score,
                                  "mean_reversion", "Overbought and extended above slow EMA.")
    return None


def evaluate_strategies(row: FeatureRow) -> list[StrategySignal]:
    """Return candidate signals; portfolio layer must arbitrate conflicts."""
    return [signal for signal in (
        trend_breakout(row),
        mean_reversion(row),
    ) if signal is not None]
