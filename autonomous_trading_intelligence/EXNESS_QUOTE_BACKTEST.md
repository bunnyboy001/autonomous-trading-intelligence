# Exness quote-aware XAUUSD historical backtest

`run_exness_quote_backtest` is a separate research path that consumes
`ExnessQuoteCandle` bid/ask bars and a caller-supplied
`ExnessExecutionSpec`. It calculates indicators on midpoint candles but
simulates executable sides separately:

- Long entries use ask; long exits and stop/target checks use bid.
- Short entries use bid; short exits and stop/target checks use ask.
- Adverse slippage is applied to entry and exit.
- Round-trip commission is charged.
- Long/short swap is applied using UTC calendar-date changes as a simplified
  overnight estimate.

Example:

```python
from autonomous_trading.exness_tick_history import parse_exness_tick_zip
from autonomous_trading.exness_quote_candles import aggregate_exness_ticks
from autonomous_trading.exness_execution_costs import ExnessExecutionSpec
from autonomous_trading.exness_quote_backtest import run_exness_quote_backtest

ticks, import_report = parse_exness_tick_zip("XAUUSDm_ticks.zip")
bars = aggregate_exness_ticks(ticks, interval="5m")
spec = ExnessExecutionSpec(
    symbol="XAUUSDm",
    contract_size_oz_per_lot=VERIFIED_CONTRACT_SIZE,
    commission_usd_per_lot_per_side=VERIFIED_COMMISSION,
    slippage_price_per_side=RESEARCH_SLIPPAGE_ASSUMPTION,
    long_swap_usd_per_lot_per_night=VERIFIED_LONG_SWAP,
    short_swap_usd_per_lot_per_night=VERIFIED_SHORT_SWAP,
)
result = run_exness_quote_backtest(bars, spec=spec)
print(result)
```

The uppercase values above are placeholders, not code constants. Obtain actual
contract and fee data from the user's Exness instrument/account specification.
Slippage remains a research assumption unless independently measured.

## Important limitations

- Volume is rounded to caller-supplied minimum, step and maximum lot limits;
  estimated margin is checked against equity using caller-supplied effective
  leverage. This is not a full broker margin or stop-out model.
- Swap is counted at caller-supplied local rollover boundaries, with a
  configurable triple-swap weekday. Verify timezone, boundary and weekday
  against the current Exness rollover calendar.
- Intrabar stop/target ordering is unknowable from OHLC; stop is conservatively
  prioritized when both levels are touched.
- Stop gaps use the observed opening executable quote, then adverse slippage.
- This is a single-position, single-instrument baseline. It is not portfolio
  simulation and does not model partial fills, latency, rejections, changing
  spread during order execution or financing schedule changes.
- Indicative historical quotes are not guaranteed executable fills.

Results are research estimates, not evidence of future profitability. Do not
use them to enable live trading.
