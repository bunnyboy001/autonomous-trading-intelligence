"""Explicit regime-to-strategy eligibility policy for research decisions."""

from __future__ import annotations


def eligible_strategies_for_regime(regime_label: str) -> tuple[str, ...]:
    """Return strategies permitted to compete in a classified market regime.

    This is an eligibility gate, not a performance claim or a signal generator.
    Unknown, warming-up, neutral-range and elevated-volatility regimes fail closed
    until a dedicated strategy/risk model has been independently validated.
    """
    if regime_label == "trending_up" or regime_label == "trending_down":
        return ("trend_breakout",)
    if regime_label == "transition":
        return ("mean_reversion",)
    return ()
