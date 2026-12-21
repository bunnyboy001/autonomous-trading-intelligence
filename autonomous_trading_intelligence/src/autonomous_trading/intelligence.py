"""Causal OHLCV market intelligence and multi-timeframe alignment.

All detectors use completed candles only. Liquidity sweep labels are OHLCV
proxies, not claims about actual resting orders or institutional activity.
"""
from __future__ import annotations

from dataclasses import dataclass
from statistics import median
from typing import Mapping, Sequence

from .market_data import Candle


@dataclass(frozen=True)
class StructureSnapshot:
    timestamp: object
    trend: str
    swing_high: float | None
    swing_low: float | None
    breakout: str | None
    liquidity_sweep: str | None
    volatility: str
    atr_fraction: float | None


@dataclass(frozen=True)
class MultiTimeframeSnapshot:
    timestamp: object
    trend_by_timeframe: dict[str, str]
    alignment: str
    directional_bias: str


def _true_ranges(candles: Sequence[Candle]) -> list[float]:
    out = []
    for i, c in enumerate(candles):
        prev = candles[i - 1].close if i else c.close
        out.append(max(c.high - c.low, abs(c.high - prev), abs(c.low - prev)))
    return out


def _trend(candles: Sequence[Candle], lookback: int = 20) -> str:
    if len(candles) < lookback + 1:
        return "insufficient_data"
    window = candles[-lookback:]
    first, last = window[0].close, window[-1].close
    move = last / first - 1.0
    ranges = _true_ranges(window)
    scale = sum(ranges) / len(ranges) / max(last, 1e-12)
    if move > max(0.004, scale * 1.5):
        return "up"
    if move < -max(0.004, scale * 1.5):
        return "down"
    return "range"


def analyze_structure(
    candles: Sequence[Candle],
    lookback: int = 20,
    volatility_lookback: int = 20,
) -> list[StructureSnapshot]:
    """Return one causal snapshot per candle; prior levels exclude current bar."""
    if lookback < 2 or volatility_lookback < 2:
        raise ValueError("lookbacks must be at least 2")
    snapshots: list[StructureSnapshot] = []
    for i, candle in enumerate(candles):
        history = candles[max(0, i - lookback):i]
        if len(history) < lookback:
            snapshots.append(StructureSnapshot(
                candle.timestamp, "insufficient_data", None, None, None, None,
                "insufficient_data", None
            ))
            continue

        prior_high = max(x.high for x in history)
        prior_low = min(x.low for x in history)
        breakout = None
        sweep = None
        if candle.close > prior_high:
            breakout = "bullish"
        elif candle.close < prior_low:
            breakout = "bearish"

        # Sweep proxy: pierce a prior extreme, then close back inside the range.
        if candle.low < prior_low and candle.close > prior_low:
            sweep = "bullish"
        elif candle.high > prior_high and candle.close < prior_high:
            sweep = "bearish"

        tr_window = _true_ranges(candles[max(0, i - volatility_lookback + 1):i + 1])
        atr = sum(tr_window) / len(tr_window)
        atr_fraction = atr / candle.close
        prior_atr = []
        start = max(0, i - volatility_lookback * 3)
        for j in range(start, i):
            sub = _true_ranges(candles[max(0, j - volatility_lookback + 1):j + 1])
            if len(sub) == volatility_lookback:
                prior_atr.append(sum(sub) / len(sub) / candles[j].close)
        baseline = median(prior_atr) if prior_atr else atr_fraction
        if baseline <= 0:
            vol_state = "normal"
        elif atr_fraction > baseline * 1.8:
            vol_state = "high"
        elif atr_fraction < baseline * 0.65:
            vol_state = "low"
        else:
            vol_state = "normal"

        snapshots.append(StructureSnapshot(
            candle.timestamp, _trend(candles[:i + 1], lookback),
            prior_high, prior_low, breakout, sweep, vol_state, atr_fraction
        ))
    return snapshots


def align_timeframes(
    candles_by_timeframe: Mapping[str, Sequence[Candle]],
    lookback: int = 20,
) -> list[MultiTimeframeSnapshot]:
    """Align completed timeframe candles by timestamp without forward look-ahead.

    A timestamp is emitted for each timestamp in the fastest supplied series.
    At each timestamp, only the latest candle at or before that timestamp from
    each timeframe is considered. Caller must supply candle open timestamps
    representing completed bars; resampled data should be complete-only.
    """
    if not candles_by_timeframe:
        return []
    for name, rows in candles_by_timeframe.items():
        if any(a.timestamp >= b.timestamp for a, b in zip(rows, rows[1:])):
            raise ValueError(f"{name} candles must be strictly chronological")
    anchor_name = min(candles_by_timeframe, key=lambda k: len(candles_by_timeframe[k]))
    # Use all supplied timestamps as decision points; no future row is selected.
    decision_times = sorted({c.timestamp for rows in candles_by_timeframe.values() for c in rows})
    snapshots = []
    for timestamp in decision_times:
        trends = {}
        for name, rows in candles_by_timeframe.items():
            eligible = [c for c in rows if c.timestamp <= timestamp]
            trends[name] = _trend(eligible, lookback) if eligible else "insufficient_data"
        usable = [v for v in trends.values() if v in ("up", "down", "range")]
        if not usable:
            alignment, bias = "insufficient_data", "neutral"
        elif all(v == "up" for v in usable):
            alignment, bias = "aligned", "bullish"
        elif all(v == "down" for v in usable):
            alignment, bias = "aligned", "bearish"
        elif "up" in usable and "down" in usable:
            alignment, bias = "conflicted", "neutral"
        else:
            alignment, bias = "partial", "neutral"
        snapshots.append(MultiTimeframeSnapshot(timestamp, trends, alignment, bias))
    return snapshots
