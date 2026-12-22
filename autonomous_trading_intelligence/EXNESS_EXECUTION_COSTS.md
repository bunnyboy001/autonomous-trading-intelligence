# XAUUSD quote-aware execution-cost model

The `ExnessExecutionSpec` and `estimate_quote_fill` helper estimate
round-trip paper P/L from separate bid/ask quotes.

- Long: enter at ask plus adverse slippage; exit at bid minus slippage.
- Short: enter at bid minus adverse slippage; exit at ask plus slippage.
- Commission: charged on both entry and exit using USD per lot per side.
- Swap: supplied as USD per lot per night, separately for long and short.
- Gross P/L uses contract size in troy ounces per lot.

All contract and cost values must be verified for the actual Exness account and
instrument before use. The tests use synthetic values solely to verify the
arithmetic; they are not Exness specifications or estimates of current fees.
No broker values are hardcoded as defaults.

This is a quote-based estimate, not a fill simulator or guarantee. It does not
model changing spread during execution, latency, partial fills, rejected
orders, market closures, triple-swap calendars, holidays, variable financing,
or stop execution through gaps. Those need separate modelling and validation.
It does not connect to MT5 and cannot submit orders. Paper-only.
