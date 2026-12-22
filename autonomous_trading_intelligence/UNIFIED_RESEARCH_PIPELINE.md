# Unified research pipeline

`run_research_pipeline` connects completed-candle features, OHLC structure snapshots, regime classification, strategy eligibility, confluence scoring and multi-timeframe selection into one auditable chronological research run.

## Inputs

Provide a mapping of timeframe labels to strictly chronological, timezone-aware candles. The caller must provide only completed bars and complete higher-timeframe candles. The pipeline cannot independently verify whether a feed's bar is final or whether a higher-timeframe candle was correctly resampled.

## Per-bar flow

1. Build causal EMA, RSI, ATR and prior-range features on the primary timeframe.
2. Build causal structure and volatility snapshots.
3. Align supplied timeframe histories without selecting a timestamp after the primary decision bar.
4. Classify the regime and apply the explicit strategy eligibility policy.
5. Score eligible strategy candidates against OHLC structure proxies.
6. Require directional multi-timeframe alignment for breakout candidates. Range and mean-reversion candidates are blocked when timeframe context is missing or conflicting.
7. Return the candidate list, selected candidate, regime, structure, timeframe context and reason for every primary bar.

## Important limitations

- Scores are heuristic ranks, not calibrated probabilities.
- OHLC sweep/rejection labels are proxies, not evidence of resting orders or actual order flow.
- Candle volume is not order-flow delta. GEX and heatmap data are not inferred.
- This is a research orchestration layer, not a live or paper order executor.
- No performance claim is made. Real XAUUSD bid/ask data, verified instrument settings, cost stress tests and walk-forward/holdout validation remain necessary.
