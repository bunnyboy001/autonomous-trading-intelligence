"""Causal, dependency-free technical features for OHLCV candles."""

from __future__ import annotations
from dataclasses import dataclass
from math import sqrt
from .market_data import Candle


@dataclass(frozen=True)
class FeatureRow:
    candle: Candle
    ema_fast: float | None
    ema_slow: float | None
    rsi: float | None
    atr: float | None
    prior_high: float | None
    prior_low: float | None
    volatility: float | None


def _ema(values: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    seed = sum(values[:period]) / period
    out[period - 1] = seed
    alpha = 2.0 / (period + 1)
    current = seed
    for i in range(period, len(values)):
        current = alpha * values[i] + (1 - alpha) * current
        out[i] = current
    return out


def build_features(
    candles: tuple[Candle, ...] | list[Candle],
    fast_period: int = 12,
    slow_period: int = 26,
    rsi_period: int = 14,
    atr_period: int = 14,
    breakout_lookback: int = 20,
    volatility_period: int = 20,
) -> list[FeatureRow]:
    if min(fast_period, slow_period, rsi_period, atr_period,
           breakout_lookback, volatility_period) <= 0:
        raise ValueError("Periods must be positive")
    if fast_period >= slow_period:
        raise ValueError("fast_period must be smaller than slow_period")

    n = len(candles)
    closes = [c.close for c in candles]
    ef, es = _ema(closes, fast_period), _ema(closes, slow_period)

    tr: list[float] = []
    changes: list[float] = []
    for i, c in enumerate(candles):
        prev_close = candles[i - 1].close if i else c.close
        tr.append(max(c.high - c.low, abs(c.high - prev_close), abs(c.low - prev_close)))
        changes.append(c.close - prev_close)

    atr: list[float | None] = [None] * n
    if n >= atr_period:
        atr[atr_period - 1] = sum(tr[:atr_period]) / atr_period
        for i in range(atr_period, n):
            atr[i] = ((atr[i - 1] * (atr_period - 1)) + tr[i]) / atr_period

    rsi: list[float | None] = [None] * n
    if n > rsi_period:
        gains = [max(x, 0.0) for x in changes[1:rsi_period + 1]]
        losses = [max(-x, 0.0) for x in changes[1:rsi_period + 1]]
        avg_gain, avg_loss = sum(gains) / rsi_period, sum(losses) / rsi_period
        def calc_rsi(g, l):
            if l == 0:
                return 100.0 if g > 0 else 50.0
            return 100.0 - 100.0 / (1.0 + g / l)
        rsi[rsi_period] = calc_rsi(avg_gain, avg_loss)
        for i in range(rsi_period + 1, n):
            avg_gain = (avg_gain * (rsi_period - 1) + max(changes[i], 0.0)) / rsi_period
            avg_loss = (avg_loss * (rsi_period - 1) + max(-changes[i], 0.0)) / rsi_period
            rsi[i] = calc_rsi(avg_gain, avg_loss)

    rows: list[FeatureRow] = []
    for i, candle in enumerate(candles):
        prior_high = max(x.high for x in candles[max(0, i - breakout_lookback):i]) if i >= breakout_lookback else None
        prior_low = min(x.low for x in candles[max(0, i - breakout_lookback):i]) if i >= breakout_lookback else None
        vol = None
        if i >= volatility_period:
            returns = [
                closes[j] / closes[j - 1] - 1
                for j in range(i - volatility_period + 1, i + 1)
            ]
            mean = sum(returns) / len(returns)
            vol = sqrt(sum((x - mean) ** 2 for x in returns) / len(returns))
        rows.append(FeatureRow(candle, ef[i], es[i], rsi[i], atr[i],
                               prior_high, prior_low, vol))
    return rows
