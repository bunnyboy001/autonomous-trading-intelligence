# Historical backtesting and live-data forward paper testing

## Data sources

The Binance adapter is read-only. It tries these public REST hosts in order:

1. `https://data-api.binance.vision`
2. `https://api.binance.com`
3. `https://api1.binance.com`
4. `https://api2.binance.com`

It uses public `/api/v3/klines`, `/api/v3/ticker/price`, and `/api/v3/exchangeInfo` endpoints only. No API key, account endpoint, wallet endpoint, order endpoint, or withdrawal endpoint is used. Binance documents these public market-data URLs and their unauthenticated availability in its market-data-only documentation.

Historical downloads use backward pagination from the newest closed candle, so requests above 1,000 candles do not silently stop at the first page. The CSV is validated for ordering, duplicates, OHLC validity and missing intervals; a SHA-256 manifest is written alongside it.

## Historical download and backtest

```bash
python -m pip install -e .
python -m autonomous_trading.cli download --symbol BTCUSDT --interval 1h --candles 5000 --output data/raw/BTCUSDT_1h.csv
python -m autonomous_trading.cli backtest --csv data/raw/BTCUSDT_1h.csv --symbol BTCUSDT --interval 1h --strategy trend_breakout --report reports/BTCUSDT_trend.json --trades reports/BTCUSDT_trades.csv
python -m autonomous_trading.cli validate --csv data/raw/BTCUSDT_1h.csv --symbol BTCUSDT --interval 1h --strategies trend_breakout mean_reversion --folds 5 --report reports/BTCUSDT_walk_forward.json
```

The downloader refuses empty, invalid or gapped data. Do not use `--allow-gaps` for evidence intended to support deployment decisions unless every gap has been investigated and the override is explicitly documented.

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
- If an open position spans a UTC day change, no reliable midnight equity baseline exists; new entries are blocked for that day, even if the position closes. This does not replace durable risk-state recovery.
- The OHLC bar in which an order was opened is skipped for stop/target evaluation because OHLC cannot establish whether the extreme occurred before or after the simulated fill.
- Completed-candle processing cursors persist in SQLite to prevent duplicate decisions after a restart.
- The SQLite file stores feed health, candles, runtime cursors and paper trade lifecycle records.
- The collector checks candle completion, UTC interval alignment, OHLCV values and contiguous timestamps, including the boundary with stored candles. It rejects revised completed candles and records an unhealthy feed rather than silently accepting a gap or conflicting history; resolving such cases requires operator review.
- Until full broker equity, daily-loss and drawdown recovery is implemented, the runner refuses to restart a database containing **any** paper order history, including closed positions. This prevents silently resetting the account and its risk controls; use a new database only when intentionally starting a separate paper experiment.
- No real orders are submitted. This is a paper-only forward research process.

## Important market limitations

This connector covers Binance spot crypto only. It does not provide XAUUSD/physical gold, S&P 500 index CFD/futures, options GEX, broker-specific spreads, or full institutional order-flow. Those require separate providers and verified contract specifications. Binance spot trade/order-book feeds are not substitutes for gold or index-market feeds.

## Evidence standard

A live feed is considered connected only when a real collection cycle reports healthy data and recent timestamps. A forward test is considered started only after the paper-run process is running on an internet-connected machine and storing subsequent cycles. This chat's execution environment currently cannot resolve external DNS, so its own live-feed attempt failed; mocked tests and synthetic backtests are not live-data verification.
