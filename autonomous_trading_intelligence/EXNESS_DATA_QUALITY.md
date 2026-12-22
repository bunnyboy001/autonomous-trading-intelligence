# Exness historical data-quality checks

Use `assess_exness_data_quality(ticks, candles, ...)` after parsing and
aggregation. It reports:
- Maximum observed time between consecutive ticks and each gap exceeding the
  configured threshold.
- Missing candle intervals between observed candles (the report does not fill
  them).
- Candle bars classified as `adequate` or `sparse` using a configurable
  minimum tick count.

Example:

```python
from autonomous_trading.exness_tick_history import parse_exness_tick_zip
from autonomous_trading.exness_quote_candles import aggregate_exness_ticks
from autonomous_trading.exness_data_quality import assess_exness_data_quality

ticks, import_report = parse_exness_tick_zip("XAUUSDm_ticks.zip")
candles = aggregate_exness_ticks(ticks, interval="1m")
quality = assess_exness_data_quality(
    ticks, candles, max_tick_gap_seconds=10,
    minimum_ticks_per_candle=2,
)
print(quality)
```

The default thresholds are diagnostic starting points, not validated market
standards. Select and document thresholds for the dataset and intended
strategy timeframe. Sparse bars and gaps should be excluded or handled
explicitly during later research; never forward-fill them as if observed.

A small tick gap does not prove data completeness, and a high tick count does
not prove quote quality. This report does not identify market closures,
news-related repricing, feed outages versus genuinely quiet periods, or
execution availability. Exness tick history remains indicative reference
pricing, not guaranteed fills or exchange order flow.
