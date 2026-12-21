"""Simple causal market-regime classifier for research."""

from __future__ import annotations
from dataclasses import dataclass
from .features import FeatureRow


@dataclass(frozen=True)
class Regime:
    label: str
    confidence: float
    rationale: str


def classify_regime(row: FeatureRow) -> Regime:
    """Classify using completed-bar EMA alignment, RSI and normalized ATR.

    This is a transparent baseline classifier, not a trained or validated model.
    """
    if row.ema_fast is None or row.ema_slow is None or row.rsi is None or row.atr is None:
        return Regime("warming_up", 0.0, "Insufficient indicator history.")
    close = row.candle.close
    if close <= 0:
        return Regime("unknown", 0.0, "Invalid close price.")
    normalized_atr = row.atr / close

    if row.ema_fast > row.ema_slow and row.rsi >= 55:
        label = "trending_up"
        confidence = min(0.95, 0.55 + min((row.rsi - 55) / 100, 0.25))
        rationale = "Fast EMA above slow EMA with positive momentum."
    elif row.ema_fast < row.ema_slow and row.rsi <= 45:
        label = "trending_down"
        confidence = min(0.95, 0.55 + min((45 - row.rsi) / 100, 0.25))
        rationale = "Fast EMA below slow EMA with negative momentum."
    elif 45 < row.rsi < 55:
        label = "range_or_neutral"
        confidence = 0.60
        rationale = "Momentum is near neutral; directional evidence is weak."
    else:
        label = "transition"
        confidence = 0.50
        rationale = "Trend and momentum evidence are not aligned."

    if normalized_atr > 0.04:
        return Regime("high_volatility_" + label, min(confidence, 0.65),
                      rationale + " Normalized ATR is elevated.")
    return Regime(label, confidence, rationale)
