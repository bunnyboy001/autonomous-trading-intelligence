# Independent Exness strategy comparison

`compare_exness_strategies` runs the trend-breakout, mean-reversion and
range-rejection variants independently over the same Exness bid/ask quote
candles and the same execution/account assumptions.

Each strategy has an isolated equity path and one-position simulator. This
answers a research comparison question; it does not combine signals into a
portfolio or apply the unified multi-timeframe pipeline.

Range rejection uses its own 1.5R default target, so the comparison permits
that strategy's lower default reward/risk while retaining the configured
minimum for the other strategies. This difference must be kept visible when
interpreting results.

All contract, commission, swap, lot, leverage and rollover inputs remain
caller-supplied and must be verified from the actual account. Slippage is a
research assumption. Exness historical quotes are indicative, not guaranteed
fills. A strategy with no trades is not evidence of failure or success; inspect
coverage and market-regime representation before drawing conclusions.

No profitability claim is made. Use chronological development, walk-forward
and untouched holdout periods, plus cost stress tests before evaluating any
strategy for paper deployment.
