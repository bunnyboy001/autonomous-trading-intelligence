# Exness quote-candle aggregation

The `autonomous_trading.exness_quote_candles.aggregate_exness_ticks`
function converts validated Exness tick-history rows into UTC-aligned bars.

Each bar preserves separate bid, ask and midpoint OHLC values, tick count,
average spread and maximum spread. It does not collapse bid/ask into a single
price series, assume a fixed spread, or synthesize ticks/candles during periods
with no observations.

Supported intervals: 1m, 5m, 15m, 30m, 1h, 4h and 1d. The current open bucket
is excluded by default. Use `include_incomplete=True` only for explicit
diagnostic inspection, never as a completed backtest bar.

Example:

```python
from autonomous_trading.exness_tick_history import parse_exness_tick_zip
from autonomous_trading.exness_quote_candles import aggregate_exness_ticks

ticks, report = parse_exness_tick_zip("XAUUSDm_ticks.zip")
candles = aggregate_exness_ticks(ticks, interval="1m")
print(report)
print(candles[-1])
```

These are bars aggregated from Exness historical indicative quotes, not
exchange-traded volume bars or guaranteed executable prices. They do not model
commission, swaps, slippage, latency, rejected orders or fills. They are
research inputs only; the paper execution layer must model those separately.
