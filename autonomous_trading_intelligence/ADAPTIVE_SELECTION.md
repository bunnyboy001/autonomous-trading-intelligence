# Multi-timeframe adaptive candidate selection

`adaptive_selection.py` is a deterministic policy layer above confluence
scoring. It selects the highest-scoring candidate that agrees with the
provided multi-timeframe directional bias.

Default policy:
- Require sufficient timeframe history.
- Block directional entries when supplied timeframes conflict.
- For aligned bullish context, consider long candidates only.
- For aligned bearish context, consider short candidates only.
- Return no candidate when none agrees with the timeframe bias.
- Keep the score threshold explicit and configurable.

The policy does not train itself, optimize weights or claim that alignment
improves returns. "Adaptive" here means rule-based selection based on the
current supplied regime/context, not machine learning. The caller must ensure
that each timeframe snapshot uses only fully completed bars available at the
decision time. The current `align_timeframes` utility expects the caller to
supply completed candle timestamps; it cannot independently verify bar-close
status or resampling provenance.

Tests use synthetic fixtures and verify deterministic selection and fail-closed
behavior. They do not establish profitability. No live trading is added.
