"""Explicit regime-to-strategy eligibility policy for research decisions."""

from __future__ import annotations


def eligible_strategies_for_regime(regime_label: str) -> tuple[str, ...]:
    """Return strategies permitted to compete in a classified market regime.

    Elevated-volatility and insufficient-data regimes fail closed. Range
    rejection is eligible only in the classifier's neutral/range regime.
    """
    if regime_label in {"trending_up", "trending_down"}:
        return ("trend_breakout",)
    if regime_label == "transition":
        return ("mean_reversion",)
    if regime_label == "range_or_neutral":
        return ("range_rejection",)
    return ()
