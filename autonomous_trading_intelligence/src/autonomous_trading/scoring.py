"""Transparent signal scoring primitives; not a profitable strategy by themselves."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Evidence:
    trend_alignment: float
    momentum: float
    structure: float
    liquidity: float
    volatility_quality: float
    macro_alignment: float


WEIGHTS = {
    "trend_alignment": 0.25,
    "momentum": 0.15,
    "structure": 0.20,
    "liquidity": 0.15,
    "volatility_quality": 0.15,
    "macro_alignment": 0.10,
}


def score_evidence(evidence: Evidence) -> float:
    """Weighted score from 0.0 to 1.0; inputs must each be in [0, 1]."""
    values = evidence.__dict__
    if any(not isinstance(v, (int, float)) or not 0 <= v <= 1 for v in values.values()):
        raise ValueError("Every evidence component must be between 0 and 1.")
    return sum(values[name] * weight for name, weight in WEIGHTS.items())
