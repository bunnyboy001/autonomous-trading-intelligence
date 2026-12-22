# Range-rejection strategy

This research strategy looks for a completed OHLC candle to pierce a prior lookback high or low and then close back inside the prior range. A sufficiently large rejection wick is required. Upper-boundary rejection proposes a short; lower-boundary rejection proposes a long.

The signal is an OHLC price-action proxy only. It does not establish that resting liquidity or stop orders existed at the boundary, and it does not measure order flow. The strategy is eligible only in the existing `range_or_neutral` regime. It remains disabled in elevated-volatility regimes and requires realistic bid/ask backtesting, out-of-sample validation and execution-cost stress tests before any performance claim.
