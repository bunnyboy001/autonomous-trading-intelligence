# XAUUSD confluence scoring

`confluence.py` ranks existing strategy candidates using transparent
OHLC-derived structure evidence. It does not create an independent entry
strategy or claim that its score is a probability of success.

The current heuristic score starts with 60% of the candidate strategy score,
then applies:
- +0.15 when the structure trend agrees with the candidate direction.
- -0.15 when the structure trend opposes it.
- +0.15 for a same-direction prior-range breakout.
- +0.15 for a same-direction liquidity-sweep-and-reclaim proxy.
- -0.10 for an opposing sweep proxy.
- -0.05 during elevated volatility.

The result is clamped to [0, 1] and filtered by a configurable minimum.
Candidates are returned in descending score order. These weights are
engineering hypotheses, not empirically calibrated parameters.

## Data honesty

The structure trend, breakout and sweep are derived from completed OHLC bars.
A sweep is only a price-range proxy; it does not identify resting orders,
stop clusters, institutional activity or true order flow. Candle volume is
not treated as order flow. GEX and options positioning are not inferred from
spot candles. Those require separate verified datasets and provider provenance.

## Validation

Tests use synthetic fixtures to verify score arithmetic, direction handling,
rejection and factor labels. They do not establish strategy profitability.
Before using the scores for paper decisions, evaluate them on real XAUUSD
historical data with strict chronological splits and costs.
