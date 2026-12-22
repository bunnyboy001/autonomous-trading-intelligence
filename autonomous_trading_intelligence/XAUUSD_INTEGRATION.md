# XAUUSD integration status

## Why XAUUSD needs broker-specific metadata

XAUUSD is an over-the-counter spot/CFD symbol, not a single centrally
standardized exchange contract. Brokers can differ in symbol suffix, ounces per
lot, tick size, tick value, minimum volume, volume step, maximum volume,
trading hours, spread, commissions, swaps and execution rules. A universal
"1 lot = 100 oz" assumption is unsafe.

## Implemented foundation

The package now contains `autonomous_trading.xauusd.XAUUSDContractSpec`.
It requires the broker identity, exact symbol, USD quote currency, contract
size, tick size/value, volume limits, UTC observation time and source
provenance. It provides:

- stale/future metadata rejection;
- gross USD P/L from broker tick value;
- stop-distance lot sizing rounded down to the broker volume step;
- rejection when the minimum lot would exceed the risk budget.

The values in unit tests are synthetic examples only. They are not a real
broker's specification and must never be used to size a real or paper XAUUSD
position.

## Not yet enabled

No XAUUSD provider is connected or approved by this foundation. Do not route
crypto candles, generic spot-gold proxies, or synthetic prices into XAUUSD
signals. No XAUUSD strategy, backtest, forward test, spread model or execution
simulation is considered validated until a chosen broker/feed is documented
and its actual symbol metadata and historical/live data are verified.

## Acceptance gate for the next integration

1. Identify the actual broker/feed and exact XAUUSD symbol.
2. Capture its official contract specification and timestamp it.
3. Verify tick size/value, contract size and volume limits against a second
   broker terminal/API read where possible.
4. Obtain genuine historical and live bid/ask data from that same feed.
5. Test timestamp gaps, stale quotes, spread spikes, session closures and
   symbol-specific price precision.
6. Keep all order execution disabled; paper-only validation first.
