# Historical backtesting and live-data forward paper testing

## Data sources

The Binance adapter is read-only. It tries these public REST hosts in order
with at most two attempts per host for transient network, rate-limit and server
errors; exponential backoff and numeric `Retry-After` delays are capped at two
seconds:

1. `https://data-api.binance.vision`
2. `https://api.binance.com`
3. `https://api1.binance.com`
4. `https://api2.binance.com`

It uses public `/api/v3/klines`, `/api/v3/ticker/price`, and `/api/v3/exchangeInfo` endpoints only. No API key, account endpoint, wallet endpoint, order endpoint, or withdrawal endpoint is used. Binance documents these public market-data URLs and their unauthenticated availability in its market-data-only documentation.

Historical downloads use backward pagination from the newest closed candle.
They reject short responses rather than silently accepting less than the
requested coverage. CSV validation checks UTC interval alignment, ordering,
duplicates, OHLC validity and missing intervals; a SHA-256 manifest records
the requested and received counts. Failed validation leaves existing files
unchanged. CSV and manifest replacements are separate operations: if a process
is interrupted between them, verify the checksum before using the dataset.
`assess_dataset` also rejects incomplete latest candles and inconsistent
requested counts or recorded first/last timestamps. Older manifests without
those optional fields remain supported.

## Historical download and backtest

```bash
python -m pip install -e .
python -m autonomous_trading.cli download --symbol BTCUSDT --interval 1h --candles 5000 --output data/raw/BTCUSDT_1h.csv
python -m autonomous_trading.cli backtest --csv data/raw/BTCUSDT_1h.csv --symbol BTCUSDT --interval 1h --strategy trend_breakout --report reports/BTCUSDT_trend.json --trades reports/BTCUSDT_trades.csv
python -m autonomous_trading.cli validate --csv data/raw/BTCUSDT_1h.csv --symbol BTCUSDT --interval 1h --strategies trend_breakout mean_reversion --folds 5 --report reports/BTCUSDT_walk_forward.json
python -m autonomous_trading.cli split-test --csv data/raw/BTCUSDT_1h.csv --symbol BTCUSDT --interval 1h --strategy trend_breakout --report reports/BTCUSDT_split_test.json
python -m autonomous_trading.cli sensitivity --csv data/raw/BTCUSDT_1h.csv --symbol BTCUSDT --interval 1h --strategy trend_breakout --report reports/BTCUSDT_sensitivity.json
```

The downloader refuses empty, invalid or gapped data. Do not use `--allow-gaps` for evidence intended to support deployment decisions unless every gap has been investigated and the override is explicitly documented.

`split-test` evaluates fixed strategy rules on disjoint chronological train,
validation and final test windows. Earlier candles are used only for causal
indicator warm-up; positions/equity reset between windows. The JSON report
includes the source CSV SHA-256, partition boundaries, trades and performance
metrics. It does not tune parameters, establish statistical significance, or
turn the final test into profitability evidence.

`sensitivity` tests the documented stop, reward and selection-threshold
scenarios. Train and validation performance determine the ranking; the final
test partition is evaluated only for the selected scenario after selection. A
test repeatedly inspected while changing the research process is no longer an
independent holdout. The robustness score
penalizes weak worst-period returns, instability, drawdown, insufficient
samples, and robustly negative train/validation expectancy. A moving-block
bootstrap is reported with its confidence interval and limitations. A selected
scenario must have trades and positive returns in both development partitions,
at least the configured minimum combined trades, and a positive robustness
score. Selection is a research screen, not a deployment authorization.

For a reproducible shared-capital, multi-market simulation with synchronized
candles, use:

```bash
python -m autonomous_trading.cli portfolio-backtest \
  --market BTCUSDT=data/raw/BTCUSDT_1h.csv \
  --market ETHUSDT=data/raw/ETHUSDT_1h.csv --interval 1h \
  --report reports/portfolio.json
```

Inputs must be complete, gap-free, interval-aligned and have identical candle
timestamps. The JSON report records CSV checksums, assumptions, risk limits,
and trades. The caller must verify that all markets share a quote currency and
correct point values. Portfolio daily loss and drawdown use realized equity;
the simulator does not model funding, partial fills, market impact or
mark-to-market portfolio drawdown. It is not a live or forward test.

## Continuous forward paper testing

```bash
python -m autonomous_trading.cli paper-run --symbols BTCUSDT ETHUSDT SOLUSDT --interval 1m --poll-seconds 15 --cycles 0 --db data/forward_paper.sqlite
```

- Exchange quantity step, minimum/maximum quantity and price tick are read from public `exchangeInfo` filters at startup.
- Fee (0.10% per side) and slippage (0.05% per side) are explicit conservative assumptions, not a quote of the user's account fee tier.
- Spot mode is long-only; short candidates are skipped because spot inventory does not create a short-selling facility.
- Signals use the latest completed candle. Paper entry uses a subsequent ticker-price snapshot, not the historical candle open.
- On the first healthy cycle the runner records a cursor and waits for a newly completed candle; it does not trade on startup history. A missing live ticker prevents an entry.
- If more than one candle has elapsed since the cursor, processing halts for that symbol without advancing the cursor. This requires operator review; missed position exits are not reconstructed automatically.
- The daily-loss gate latches on either realized loss or marked-equity loss and blocks further entries for the UTC day. Risk sizing uses the lower of realized and marked equity. Missing or stale marks also block new entries.
- If an open position spans a UTC day change, no reliable midnight equity baseline exists; new entries are blocked for that day, even if the position closes. This conservative lockout is persisted and survives process restarts.
- The OHLC bar in which an order was opened is skipped for stop/target evaluation because OHLC cannot establish whether the extreme occurred before or after the simulated fill.
- Completed-candle processing cursors persist in SQLite to prevent duplicate decisions after a restart.
- The SQLite file stores feed health, candles, runtime cursors, idempotent decision records, paper trade lifecycle records and a checksummed engine/risk snapshot. Each final candle checkpoint atomically commits the order ledger, engine snapshot, decision and cursor. A new order and its snapshot are also persisted immediately before that checkpoint; if interrupted in between, recovery restores the open order and old cursor, and idempotency prevents a duplicate. Startup reconciles account equity and daily realized P&L against the order ledger and refuses configuration mismatches, orphaned history or corrupt state.
- The collector checks candle completion, UTC interval alignment, OHLCV values and contiguous timestamps, including the boundary with stored candles. It rejects revised completed candles and records an unhealthy feed rather than silently accepting a gap or conflicting history; resolving such cases requires operator review.
- Restart recovery restores open orders, account balance, daily-loss baseline/lock, realized daily P&L and drawdown peak/lock. Persisted marks are never trusted after restart; open positions require fresh live ticker marks before new risk is allowed. Existing order history without a valid matching engine snapshot fails closed.
- A SQLite process lock prevents concurrent local paper runners. A lock from another host cannot be safely reclaimed automatically and requires operator investigation.
- No real orders are submitted. This is a paper-only forward research process.

## Important market limitations

This connector covers Binance spot crypto only. It does not provide XAUUSD/physical gold, S&P 500 index CFD/futures, options GEX, broker-specific spreads, or full institutional order-flow. Those require separate providers and verified contract specifications. Binance spot trade/order-book feeds are not substitutes for gold or index-market feeds.

## Evidence standard

A live feed is considered connected only when a real collection cycle reports healthy data and recent timestamps. A forward test is considered started only after the paper-run process is running on an internet-connected machine and storing subsequent cycles. The latest diagnostic could not resolve DNS for any configured Binance host, and HTTPS requests returned HTTP 000 before connecting. This diagnoses the current environment's resolver/network path, not Binance availability. Mocked tests and synthetic backtests are not live-data verification.
