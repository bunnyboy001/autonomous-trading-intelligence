"""Transparent confluence scoring for completed-bar XAUUSD research signals.

Scores combine existing rule-based candidates with OHLC-derived structure
proxies. They are heuristic ranks, not calibrated probabilities.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from .features import FeatureRow
from .intelligence import StructureSnapshot
from .models import Side
from .strategies import StrategySignal, evaluate_strategies


@dataclass(frozen=True)
class ScoredSignal:
    signal: StrategySignal
    confluence_score: float
    supporting_factors: tuple[str, ...]
    opposing_factors: tuple[str, ...]


def score_signal(
    signal: StrategySignal,
    structure: StructureSnapshot,
    *,
    minimum_score: float = 0.65,
) -> ScoredSignal | None:
    """Score a candidate with causal structure evidence, without inventing data."""
    if not isfinite(minimum_score) or not 0 <= minimum_score <= 1:
        raise ValueError("minimum_score must be between 0 and 1")
    if not isfinite(signal.score) or not 0 <= signal.score <= 1:
        raise ValueError("signal score must be between 0 and 1")

    supporting: list[str] = []
    opposing: list[str] = []
    score = signal.score * 0.60
    direction = "bullish" if signal.side is Side.LONG else "bearish"
    opposing_direction = "bearish" if signal.side is Side.LONG else "bullish"

    if structure.trend == ("up" if signal.side is Side.LONG else "down"):
        score += 0.15
        supporting.append("structure_trend_aligned")
    elif structure.trend == ("down" if signal.side is Side.LONG else "up"):
        score -= 0.15
        opposing.append("structure_trend_opposed")

    if structure.breakout == direction:
        score += 0.15
        supporting.append("range_breakout_aligned")
    if structure.liquidity_sweep == direction:
        score += 0.15
        supporting.append("liquidity_sweep_reclaim_proxy")
    elif structure.liquidity_sweep == opposing_direction:
        score -= 0.10
        opposing.append("opposing_liquidity_sweep_proxy")

    if structure.volatility == "high":
        score -= 0.05
        opposing.append("elevated_volatility_risk")
    elif structure.volatility == "normal":
        supporting.append("normal_volatility_regime")

    score = max(0.0, min(1.0, score))
    if score < minimum_score:
        return None
    return ScoredSignal(signal, score, tuple(supporting), tuple(opposing))


def evaluate_confluence(
    row: FeatureRow,
    structure: StructureSnapshot,
    *,
    minimum_score: float = 0.65,
) -> list[ScoredSignal]:
    """Evaluate both baseline strategies and rank candidates by confluence."""
    scored = [
        result
        for signal in evaluate_strategies(row)
        if (result := score_signal(signal, structure, minimum_score=minimum_score)) is not None
    ]
    return sorted(scored, key=lambda item: item.confluence_score, reverse=True)
