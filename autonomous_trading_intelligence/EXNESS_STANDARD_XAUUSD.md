# Exness Standard XAUUSD data integration

## Account and symbol

This project targets the Exness Standard account. Exness documents the
Standard MT4/MT5 symbol suffix as `m`, so the expected symbol is
`XAUUSDm`. The parser requires an exact symbol match and does not silently
rename `XAUUSD`, `XAUUSDm`, or other suffix variants.

Verify the actual symbol in MT5 Market Watch before importing. Broker symbol
availability and account-specific instrument settings must be confirmed in the
terminal.

## Historical tick import

Exness Personal Area provides downloadable tick-history ZIP files. The CSV
contains `Exness, Symbol, Timestamp, Bid, Ask` columns. This implementation
adds a strict parser for that schema and a ZIP wrapper:

- `autonomous_trading.exness_tick_history.parse_exness_tick_csv`
- `autonomous_trading.exness_tick_history.parse_exness_tick_zip`

Example:

```python
from autonomous_trading.exness_tick_history import parse_exness_tick_zip

ticks, report = parse_exness_tick_zip(
    "XAUUSDm_ticks.zip",
    expected_symbol="XAUUSDm",
)
print(report)
print("first quote:", ticks[0])
print("first spread:", ticks[0].spread)
```

The parser checks the exact symbol, timezone-aware timestamps, positive finite
prices, ask >= bid, and strictly increasing unique timestamps. Strict mode is
the default and fails the import on malformed rows. Non-strict mode skips
malformed rows but reports the rejected count.

## Data limitations and safety

Exness describes tick history as indicative reference pricing, not guaranteed
execution prices. It is appropriate for historical quote/spread research, but
must not be treated as a complete execution record or as proof of fill quality.

The parser does not yet produce candles, calculate a strategy, or run a
backtest. It does not provide a live stream. Live MT5 integration, current
symbol metadata (contract size, tick size/value, volume step, trading sessions),
and realistic execution simulation remain separate acceptance gates.

All order execution remains disabled. No credentials are required by this
historical CSV importer.
