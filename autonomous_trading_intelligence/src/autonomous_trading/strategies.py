"""Rule-based research strategies. Signals are evaluated only on completed bars."""

from __future__ import annotations
from dataclasses import dataclass
from math import isfinite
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


def _validate_parameters(minimum_score: float, stop_atr_multiplier: float, reward_risk: float) -> None:
    if (not all(isfinite(value) for value in (minimum_score, stop_atr_multiplier, reward_risk))
            or not 0 <= minimum_score <= 1 or stop_atr_multiplier <= 0 or reward_risk <= 0):
        raise ValueError("Invalid strategy parameters")


def trend_breakout(
    row: FeatureRow,
    minimum_score: float = 0.70,
    stop_atr_multiplier: float = 1.5,
    reward_risk: float = 2.0,
) -> StrategySignal | None:
    _validate_parameters(minimum_score, stop_atr_multiplier, reward_risk)
    c = row.candle
    if None in (row.ema_fast, row.ema_slow, row.rsi, row.atr, row.prior_high, row.prior_low):
        return None
    if row.atr <= 0:
        return None

    if c.close > row.prior_high and row.ema_fast > row.ema_slow and 52 <= row.rsi <= 75:
        score = min(1.0, 0.55 + (row.rsi - 52) / 100 + 0.15)
        if score >= minimum_score:
            return StrategySignal(Side.LONG, stop_atr_multiplier * row.atr, reward_risk, score,
                                  "trend_breakout", "Close above prior range with bullish EMA alignment.")
    if c.close < row.prior_low and row.ema_fast < row.ema_slow and 25 <= row.rsi <= 48:
        score = min(1.0, 0.55 + (48 - row.rsi) / 100 + 0.15)
        if score >= minimum_score:
            return StrategySignal(Side.SHORT, stop_atr_multiplier * row.atr, reward_risk, score,
                                  "trend_breakout", "Close below prior range with bearish EMA alignment.")
    return None


def mean_reversion(
    row: FeatureRow,
    minimum_score: float = 0.72,
    stop_atr_multiplier: float = 1.25,
    reward_risk: float = 2.0,
) -> StrategySignal | None:
    _validate_parameters(minimum_score, stop_atr_multiplier, reward_risk)
    if None in (row.ema_slow, row.rsi, row.atr):
        return None
    if row.atr <= 0:
        return None
    distance = (row.candle.close - row.ema_slow) / row.atr
    if row.rsi <= 25 and distance <= -1.5:
        score = min(1.0, 0.72 + (25 - row.rsi) / 100)
        if score >= minimum_score:
            return StrategySignal(Side.LONG, stop_atr_multiplier * row.atr, reward_risk, score,
                                  "mean_reversion", "Oversold and extended below slow EMA.")
    if row.rsi >= 75 and distance >= 1.5:
        score = min(1.0, 0.72 + (row.rsi - 75) / 100)
        if score >= minimum_score:
            return StrategySignal(Side.SHORT, stop_atr_multiplier * row.atr, reward_risk, score,
                                  "mean_reversion", "Overbought and extended above slow EMA.")
    return None


def range_rejection(
    row: FeatureRow,
    minimum_score: float = 0.70,
    stop_atr_multiplier: float = 1.25,
    reward_risk: float = 1.5,
    minimum_wick_fraction: float = 0.35,
) -> StrategySignal | None:
    """Fade a prior-range sweep only after the completed candle reclaims the boundary.

    The setup is an OHLC rejection proxy. It does not observe resting liquidity,
    stop orders, volume delta or institutional order flow.
    """
    _validate_parameters(minimum_score, stop_atr_multiplier, reward_risk)
    if not isfinite(minimum_wick_fraction) or not 0 < minimum_wick_fraction < 1:
        raise ValueError("minimum_wick_fraction must be between 0 and 1")
    if row.atr is None or row.atr <= 0 or row.prior_high is None or row.prior_low is None:
        return None
    c = row.candle
    candle_range = c.high - c.low
    if candle_range <= 0:
        return None

    upper_wick = c.high - max(c.open, c.close)
    lower_wick = min(c.open, c.close) - c.low
    if c.high > row.prior_high and c.close < row.prior_high:
        wick_fraction = upper_wick / candle_range
        if wick_fraction >= minimum_wick_fraction:
            score = min(1.0, 0.60 + 0.40 * wick_fraction)
            if score >= minimum_score:
                return StrategySignal(
                    Side.SHORT, stop_atr_multiplier * row.atr, reward_risk, score,
                    "range_rejection", "Upper range sweep rejected; candle closed back below prior high."
                )
    if c.low < row.prior_low and c.close > row.prior_low:
        wick_fraction = lower_wick / candle_range
        if wick_fraction >= minimum_wick_fraction:
            score = min(1.0, 0.60 + 0.40 * wick_fraction)
            if score >= minimum_score:
                return StrategySignal(
                    Side.LONG, stop_atr_multiplier * row.atr, reward_risk, score,
                    "range_rejection", "Lower range sweep rejected; candle closed back above prior low."
                )
    return None


def evaluate_strategies(row: FeatureRow) -> list[StrategySignal]:
    """Return candidate signals; portfolio layer must arbitrate conflicts."""
    return [signal for signal in (
        trend_breakout(row),
        mean_reversion(row),
        range_rejection(row),
    ) if signal is not None]
