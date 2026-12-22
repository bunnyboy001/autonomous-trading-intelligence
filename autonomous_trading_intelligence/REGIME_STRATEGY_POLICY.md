# Regime-aware strategy eligibility

The research decision layer now applies an explicit strategy eligibility gate after
classifying the completed-bar regime:

| Regime | Eligible strategy |
|---|---|
| trending_up / trending_down | trend_breakout |
| transition | mean_reversion |
| range_or_neutral | none |
| warming_up / unknown | none |
| any high_volatility_* regime | none |

This policy is deliberately conservative. The current strategy library has no
dedicated range-bound strategy, and high-volatility conditions remain blocked
until a separate volatility-aware risk model is validated. Transition eligibility
does not guarantee a mean-reversion signal; the strategy's own conditions must
still be satisfied.

This is deterministic routing, not trained adaptation and not evidence of a
predictive edge. The regime classifier and strategy thresholds are research
heuristics. All decisions must be tested on genuine XAUUSD data with causal,
completed-bar inputs and realistic costs before any performance conclusions.
