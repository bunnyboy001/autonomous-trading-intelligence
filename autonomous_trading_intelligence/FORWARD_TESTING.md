# Historical backtesting and live-data forward paper testing

## Bounded Colab live observation and paper session

The repository root contains `ATI_Colab_Live_Paper.ipynb`. Run its cells in
order in an existing free Colab session. It clones or fast-forwards a clean
checkout, installs the project, warms 100 completed Binance candles per symbol,
and observes the public Binance and Bybit streams for at least 300 seconds.
The observation gate requires five matching consecutive completed one-minute
candle timestamps per provider and symbol, OHLC deviations no greater than
2%, recent validated exchange timestamps and forming events from both sources.
Exact duplicate completed events are counted and ignored; gaps, conflicting
duplicates, stale data, disconnects, queue overflow or malformed messages fail
the gate. The report includes normalized candle checksums, timestamps, latency,
source URLs and counts. No reconnect is attempted during this bounded gate:
a disconnect stops the gate, so repeat it from the start. Report `disconnects`
is null when the failure type cannot establish whether a disconnect occurred.

After a successful fresh gate, the notebook invokes the existing
`paper-websocket` runtime with the public market-data-only Binance host on
port 443. Historical warm-up never opens simulated trades. The durable inbox,
REST gap recovery, persisted decision/cursor ledger and portfolio risk
controls remain those of the existing runtime. The notebook requires a new
gate for each launch; stream health and recovery are then enforced by the
runtime. Per-candle Binance source and timestamp are recorded in
`candle_observations`, joinable to `paper_decisions` by symbol, interval and
timestamp. The gate checks Bybit independently **before** the runtime, not
continuously during it. Bybit automatic execution failover and live
cross-provider comparison during paper decisions are not implemented; Kraken
and Coinbase are not used in this workflow.

The notebook stores the working SQLite database on the temporary Colab VM.
Drive is not mounted without an explicit user choice. When mounted, an
explicit final cell uses SQLite's backup API to save a consistent checkpoint;
an abrupt disconnect can lose all changes since the last checkpoint. A
restored checkpoint is reconciled by the existing runtime, which refuses to
reconstruct potential paper fills over gaps with open positions. A checkpoint
must not be used by concurrent runtimes. Colab may stop at any time and is not
a persistent 24/7 service.

The user reported that a separate Colab diagnostic received Binance and Bybit
REST candles and validated forming WebSocket events; its raw evidence is not
available in this environment. On 2026-12-22 at 05:24 UTC, an attempt to run
the new gate here failed DNS before receiving any events. Consequently no
five-candle live session, provider comparison, reconnect, forward paper
decision or fill has been independently demonstrated for this workflow.

## Portable connectivity diagnosis

On an already available Python 3.11+ environment, install this project from
the repository and run the standalone diagnostic without starting the paper
engine:

```bash
python -m pip install -e .
python -m autonomous_trading.connectivity --timeout 4 --json connectivity-report.json
```

The command refuses to overwrite an existing report. It prints a readable
report and writes machine-readable JSON; use `--json -` to print JSON to
stdout and the readable report to stderr. Exit 2 means at least one tested
market endpoint did not return validated data, not necessarily that every
provider failed. The timeout is per stage, not a whole-command deadline.
It tests the configured Binance, Bybit, Kraken and Coinbase public REST and
WebSocket endpoints, configured Binance and Bybit REST fallbacks, the existing
Binance port 9443 stream, Gate.io REST, and ordinary HTTPS control sites.
WebSocket and REST stages are separate: `not_attempted` is not a failure
observation. Binance's stream path is an implicit subscription. Some
WebSocket payloads are **forming** candles; only a validated event explicitly
marked complete is evidence of a completed candle. Coinbase Advanced Trade
candles use five-minute buckets. A successful handshake is not evidence that
market data was received.

The command uses direct connections, never changes DNS, does not attempt to
bypass configured security controls and uses no private credentials. It inspects only the count of
configured DNS resolvers and presence of proxy/CA overrides, never their
values. It also queries up to three nameservers already configured in
`/etc/resolv.conf` for A records; it does not query independent external
resolvers. The JSON omits raw exception text and subscription responses.
Review the report before sharing: resolved IP addresses, public URLs and
timestamps may still be sensitive in some environments. This tool performs no
paper orders, replay, restart or reconnect demonstration.

At 2026-12-22 04:55 UTC, the configured resolver returned DNS `REFUSED` for
the A records of `data-api.binance.vision`, `data-stream.binance.vision`,
`api.bybit.com`, `api.kraken.com` and `api.exchange.coinbase.com`, as well as
the control domains `www.python.org` and `example.com`. It returned `NOERROR`
for `www.github.com`; direct TCP and verified TLS succeeded there and HTTP
returned 301. OS resolution for the exchange hosts failed before TCP, TLS,
HTTP, WebSocket or subscription stages. This shows a resolver-path refusal,
not whether the policy is intentional, who controls it, whether independent
resolvers behave the same, or whether the exchanges impose geographic
restrictions. Standard HTTP proxy variables were unset, nonstandard
proxy-related variables and CA overrides existed, and Python's TLS context
required certificate and hostname verification. Their values were not
inspected or recorded. No genuine market candle or forward decision was
received.

## Zero-cost runtime candidates

| Environment | Connectivity and WebSockets | Persistence and budget |
|---|---|---|
| Current runtime | Exchange DNS refused; no WebSocket connection verified. | Available now, but no guarantee of long-running persistence. |
| Existing user-owned machine | Python WebSockets are technically possible; its network must pass the diagnostic. | Can persist SQLite locally while powered and backed up; electricity/network may have costs. No separate machine is available in this session. |
| GitHub Codespaces | Exchange access and outbound WebSockets are unverified here. | Personal accounts may have included compute/storage; remaining allowance and zero-overage settings are unverified. Default idle timeout is 30 minutes and stopped environments can be deleted. Do not start one without confirming budget. |
| Google Colab free | Python networking is supported, but exchange access and WebSockets are unverified. | A temporary runtime, at most 12 hours subject to availability, idle and usage limits. VM disk is ephemeral; Drive requires explicit permission and is not a reliable live SQLite store. Not a 24/7 service. |
| Render free web service | Exchange outbound connectivity is unverified; WebSocket server support is not proof of exchange access. | Spins down after inactivity and loses local files on spin-down/restart; free services have no persistent disk. Unsuitable for this SQLite runtime as-is. |

No new resources or billing settings were created. Codespaces' included usage
and limits are documented by [GitHub](https://docs.github.com/en/billing/concepts/product-billing/github-codespaces)
and its [idle timeout](https://docs.github.com/en/codespaces/setting-your-user-preferences/setting-your-timeout-period-for-github-codespaces);
[Colab's FAQ](https://research.google.com/colaboratory/faq.html) describes its
runtime and Drive limits; [Render](https://render.com/docs/free) documents its
free service limits. These documents do not prove any exchange endpoint is
reachable from those environments. No runtime was demonstrated to receive
genuine data during this investigation.

## Data sources

Run the read-only direct-network diagnostic before attempting a live-data run:

```bash
python -m autonomous_trading.cli diagnose-network --timeout 5
```

It reports DNS, TCP, certificate-verified TLS, HTTP and candle-validation
stages independently for Binance, Bybit, Gate.io and Coinbase. A 403 means
access denied for an unknown reason; 451 reports a legal restriction, not a
proven location. Only validated fresh, contiguous, completed BTC spot candles
can produce samples under the ignored `data/real_market_samples/` directory.
Each sample records the public endpoint, observation time, quote currency and
SHA-256 in the diagnostic output. Binance, Bybit and Gate.io use USDT; Coinbase
uses USD. Symbols are verified against the response where the API supplies
them, otherwise the report identifies request-only verification. This command
tests a direct connection and does not diagnose any configured HTTP proxy.
Mocked unit tests never establish actual connectivity. Exit status 2 means at
least one provider failed or returned invalid data.

## Binance WebSocket paper runtime

Install the project and run both direct diagnostics before attempting a session:

```bash
python -m pip install -e .
python -m autonomous_trading.cli diagnose-websocket --timeout 5
python -m autonomous_trading.cli diagnose-network --timeout 5
python -m autonomous_trading.cli paper-websocket --symbols BTCUSDT ETHUSDT SOLUSDT --cycles 0 --db data/forward_paper.sqlite
python -m autonomous_trading.cli paper-report --db data/forward_paper.sqlite
```

Stop the continuous runner with Ctrl-C before running the final report command,
or run the report in a separate terminal.

`diagnose-websocket` separately reports DNS, TCP, certificate-verified TLS,
WebSocket handshake, subscription acknowledgement, and a validated BTCUSDT
event. It connects directly to `wss://stream.binance.com:9443/ws`; a
`validated_forming` event is not a completed candle. Exit status 2 means no
acknowledged subscription with a validated event was observed. The REST
diagnostic tests `data-api.binance.vision` separately. A DNS failure does not
prove an exchange-wide outage or geographic restriction.

The paper runner resolves public spot filters and loads at least 80 validated,
contiguous completed 1-minute candles per symbol before starting the stream.
New histories require a reachable REST warm-up; existing cursors and pending
events are reconciled after connection. Each WebSocket message is checked
for symbol, interval, timestamps, freshness, OHLCV and Binance's `k.x` closed
flag. Forming candles never enter the decision queue. Completed candles are
committed to the checksummed SQLite `stream_events` inbox before entering the
bounded thread-safe queue. A received message is accepted only after that
commit; events the process never received must be recovered from REST. The
paper cursor and decisions are committed together in the existing ledger.
On restart the inbox is read using that cursor; it is not acknowledged merely
by removing an in-memory queue item. Server pings are answered by the WebSocket
library; the client also sends pings. A stale symbol, disconnect, invalid
message, conflicting duplicate, gap or queue overflow blocks new risk.
Reconnect attempts are bounded over the lifetime of the process (default 5,
configurable from 1 to 10) with exponential backoff and jitter. Queue overflow
stops the stream, but the event that overflowed is already journaled.

After an acknowledged connection, reconnect or detected gap, the runner uses
public REST to compare the cursor candle and recover every subsequent completed
minute up to the latest closed candle. It validates exact timestamps, OHLCV,
continuity and agreement with existing candles and journal entries; the REST
symbol is request-bound because klines omit symbol metadata. Recovery advances
the cursor with explicit `historical_resynchronization` skipped records, never
strategy decisions or simulated historical entries. All instruments are
blocked from decisions during an incomplete recovery. Feed-health rows expose
`CONNECTING`, `HEALTHY`, `STALE`, `DISCONNECTED`, `RESYNCHRONIZING` and
`DEGRADED` states. Recovery retries are capped at five per connection with
bounded exponential backoff; restart or reconnect is required after exhaustion.
The WebSocket reader has its own separate bounded reconnect limit.

Recovery refuses more than 998 missing intervals, inconsistent histories,
unreconciled orders, and missing intervals while **any paper position is
open**. It cannot safely infer what an unobserved paper stop or target would
have filled at; operator review is required rather than fabricating a fill or
resuming trading. Recovery makes progress durable per candle, so an interrupted
run can resume without duplicating skipped records. The SQLite inbox is
currently retained indefinitely; monitor available disk space and back up the
database, including its WAL files. A write failure stops or degrades the feed.

Per-cycle feed health retains the transport and a checksum of the normalized
batch. The `candle_observations` SQLite table additionally records the
WebSocket provider, observation time and checksum of each normalized closed
event. The existing `candle_sources` value is retained as the Binance REST
source-family compatibility key for warm-up and streaming; it is not a
per-candle transport label.

Ticker prices and instrument filters still require live Binance REST responses.
Ticker refreshes use the existing synchronous REST retry path and can delay
paper processing during an outage; the queue does not provide hard-real-time
execution or guaranteed stop fills.
REST resynchronization is not an automatic live-feed fallback and cannot bypass
DNS/network restrictions. The existing `paper-run --provider binance` command
is a manual REST-only alternative **only if** its public endpoints actually
respond and its feed-health checks pass. Neither command uses credentials or
real orders. Run the synthetic tests with `python -m pytest -q`; passing tests
does not prove connectivity, forward decisions or performance.

On 2026-12-22 at 04:07 UTC the WebSocket diagnostic failed DNS for
`stream.binance.com`; TCP, TLS, handshake and subscription were not attempted.
Direct REST probes also failed DNS for `data-api.binance.vision`,
`api.binance.com`, `api1.binance.com` and `api2.binance.com`; TCP, TLS and
HTTP were not attempted for them. No genuine market event or forward paper
decision was verified in those probes.

## Independent public-provider diagnostics and REST failover

The provider diagnostic tests the following unauthenticated public market
endpoints independently:

| Provider | REST host | WebSocket host | Quote |
|---|---|---|---|
| Binance | `data-api.binance.vision` | `data-stream.binance.vision:443` | USDT |
| Bybit | `api.bybit.com` | `stream.bybit.com` | USDT |
| Kraken | `api.kraken.com` | `ws.kraken.com` | USD |
| Coinbase Exchange / Advanced Trade | `api.exchange.coinbase.com` | `advanced-trade-ws.coinbase.com` | USD |

The requests follow the official [Binance Spot REST](https://developers.binance.com/docs/binance-spot-api-docs/rest-api/market-data-endpoints)
and [WebSocket](https://developers.binance.com/en/docs/products/spot/web-socket-streams),
[Bybit V5 Kline REST](https://bybit-exchange.github.io/docs/v5/market/kline)
and [public WebSocket Kline](https://bybit-exchange.github.io/docs/v5/websocket/public/kline),
[Kraken OHLC REST](https://docs.kraken.com/api/docs/rest-api/get-ohlc-data)
and [WebSocket v2 OHLC](https://docs.kraken.com/exchange/api-reference/unified-ws/ohlc),
and [Coinbase Exchange candles REST](https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-candles)
and [Advanced Trade WebSocket candles](https://docs.cdp.coinbase.com/coinbase-business/advanced-trade-apis/websocket/websocket-channels)
documentation.

Run:

```bash
python -m autonomous_trading.cli diagnose-providers \
  --timeout 4 --db data/provider_registry.sqlite
python -m autonomous_trading.cli collect \
  --provider auto-usdt --symbols BTCUSDT ETHUSDT SOLUSDT \
  --interval 1m --db data/free_usdt_market.sqlite
python -m autonomous_trading.cli collect \
  --provider auto-usd --symbols BTCUSD ETHUSD SOLUSD \
  --interval 1m --db data/free_usd_market.sqlite
```

The diagnostic makes direct connections without using proxy settings and emits
DNS, TCP, certificate-verified TLS, HTTP or WebSocket handshake, subscription,
and validated payload results separately, with observation timestamps and
payload checksums. Its exit status is zero only when all advertised REST
markets and WebSocket streams produced validated payloads; a successful DNS
lookup, TLS connection or HTTP response alone is not healthy market data.
Diagnostic samples and health are stored locally in the selected SQLite
database, not committed to the repository.

The collector's `auto-usdt` route compares Binance/Bybit; `auto-usd` compares
Kraken/Coinbase. It adopts a secondary only after completed, aligned, fresh,
contiguous candles overlap the stored source and pass the configured OHLC
deviation bound. It fails closed without sufficient overlap or when prices
conflict. USD and USDT are never mixed. These auto routes are REST collection
only; the existing persistent paper runtimes still require the explicit
Binance or Bybit runtime and are not yet wired to these USD adapters.
Coinbase's Advanced Trade candles WebSocket publishes 5-minute buckets; its
Exchange REST candles support the 1-minute collector interval.

At 2026-12-22 04:49:04 UTC, all four providers' BTC, ETH and SOL REST hosts and
WebSocket hosts failed DNS resolution in this execution environment. TCP, TLS,
HTTP, WebSocket handshake/subscription, and market payload results were
therefore not attempted. The diagnostic produced no real samples or
cross-provider comparisons; no genuine market candles or forward paper
decisions were verified. A DNS failure does not establish a provider outage or
geographic restriction. Unit tests use synthetic fixtures and are not
connectivity evidence.

The Binance adapter is read-only. It tries these public REST hosts in order
with at most two attempts per host for transient network, rate-limit and server
errors; exponential backoff and numeric `Retry-After` delays are capped at two
seconds:

1. `https://data-api.binance.vision`
2. `https://api.binance.com`
3. `https://api1.binance.com`
4. `https://api2.binance.com`

It uses public `/api/v3/klines`, `/api/v3/ticker/price`, and `/api/v3/exchangeInfo` endpoints only. No API key, account endpoint, wallet endpoint, order endpoint, or withdrawal endpoint is used. Binance documents these public market-data URLs and their unauthenticated availability in its market-data-only documentation.

The independent Bybit adapter uses only public V5 spot endpoints:
`/v5/market/kline`, `/v5/market/tickers`, and
`/v5/market/instruments-info`. Its documented mainnet fallback hosts are
`api.bybit.com` and `api.bytick.com`. It supports BTCUSDT, ETHUSDT, and SOLUSDT
when each symbol is listed as trading. Kline rows are reverse ordered by the
provider; the adapter sorts them chronologically and excludes the forming
candle. The official references are
[Get Kline](https://bybit-exchange.github.io/docs/v5/market/kline),
[Get Tickers](https://bybit-exchange.github.io/docs/v5/market/tickers),
[Get Instruments Info](https://bybit-exchange.github.io/docs/v5/market/instrument),
and [API integration guidance](https://bybit-exchange.github.io/docs/v5/guide).
Historical manifests and feed-health rows identify which provider supplied
the data. USD and USDT market candles are not interchangeable.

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

For development-only regime, parameter and transaction-cost stress analysis:

```bash
python -m autonomous_trading.cli research-development \
  --csv research_runs/synthetic_smoke_2026-12-21/SYNTHETIC_BTC_1h.csv \
  --symbol SYNTHETIC_BTC --interval 1h --source-kind synthetic \
  --report reports/synthetic_development.json
```

The report uses only the first 80% of observations by default and does not
evaluate the remaining holdout. It compares fixed parameter and fee/slippage
scenarios, groups trades by the causal signal-candle regime, and separately
reports single-market marked-portfolio cost stress. It performs no scenario
selection. `--source-kind` is a caller declaration, not verified provenance.
The checked-in synthetic fixture was previously used in full-sample smoke
tests, so its withheld portion is **not** an independent research holdout.
No actual historical market data is included in this repository.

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
the marked-equity curve, and trades. The caller must verify that all markets
share a quote currency and correct point values. Equity is marked at candle
opens and closes with estimated round-trip fees and exit slippage; daily-loss
limits use the marked equity and preserve the prior completed mark as the UTC
midnight baseline. Missing or asynchronous marks fail closed. OHLC candles do
not reveal the intrabar price path, and the simulator does not model funding,
partial fills, market impact or correlation-aware exposure. It is not a live
or forward test.

The independent Bybit public adapter is available with:

```bash
python -m autonomous_trading.cli download \
  --provider bybit --symbol BTCUSDT --interval 1h --candles 5000 \
  --output data/raw/bybit_BTCUSDT_1h.csv
python -m autonomous_trading.cli collect \
  --provider bybit --symbols BTCUSDT ETHUSDT SOLUSDT \
  --interval 1m --db data/bybit_market.sqlite
python -m autonomous_trading.cli paper-run \
  --provider bybit --symbols BTCUSDT ETHUSDT SOLUSDT \
  --interval 1m --db data/bybit_forward_paper.sqlite
```

Bybit provides public spot data without an API key; source names and canonical
candle-response SHA-256 checksums are recorded in feed-health rows, while
download manifests include the CSV checksum. The code and
mock-based tests do not establish that the current execution environment can
reach Bybit. Do not treat a run as live forward testing unless its feed-health
records show healthy cycles with actual validated completed candles.

## Continuous forward paper testing

```bash
python -m autonomous_trading.cli paper-run --symbols BTCUSDT ETHUSDT SOLUSDT --interval 1m --poll-seconds 15 --cycles 0 --db data/forward_paper.sqlite
python -m autonomous_trading.cli paper-report --db data/forward_paper.sqlite
```

- Each runtime cycle persists a checksummed UTC-day report containing marked
  equity, realized/unrealized P&L, drawdown, risk locks, closed-trade
  statistics, decision outcomes, and feed-health/checksum evidence.
- `paper-report --date YYYY-MM-DD` retrieves a specific saved day; without
  `--date`, it returns the latest report. Reports are generated from persisted
  paper state and explicitly do not establish live connectivity or profitability.
- New risk is blocked if any configured symbol is unhealthy, warming up,
  awaiting initialization, or has missed completed candles. Existing positions
  retain their paper exit handling when their own feed is healthy. Failed
  ticker refreshes invalidate marks immediately; daily reports omit marked
  equity, unrealized P&L, and return when marks are stale or unavailable.
- Exchange quantity step, minimum/maximum quantity and price tick are read from the selected provider's public instrument-info endpoint at startup.
- Bybit spot sizing additionally uses its documented base precision,
  maximum market quantity and minimum order amount. Binance's existing spot
  connector does not yet enforce every exchange minimum-notional filter.
- Fee (0.10% per side) and slippage (0.05% per side) are explicit conservative assumptions, not a quote of the user's account fee tier.
- Spot mode is long-only; short candidates are skipped because spot inventory does not create a short-selling facility.
- Signals use the latest completed candle. Paper entry uses a subsequent ticker-price snapshot, not the historical candle open.
- On the first healthy cycle the runner records a cursor and waits for a newly completed candle; it does not trade on startup history. A missing live ticker prevents an entry.
- In the REST-only `paper-run`, if more than one candle has elapsed since the
  cursor, processing halts for that symbol without advancing the cursor. The
  WebSocket runner instead uses the resynchronization procedure described
  above; neither runner reconstructs missed position exits automatically.
- The daily-loss gate latches on either realized loss or marked-equity loss and blocks further entries for the UTC day. Risk sizing uses the lower of realized and marked equity. Missing or stale marks also block new entries.
- If an open position spans a UTC day change, no reliable midnight equity baseline exists; new entries are blocked for that day, even if the position closes. This conservative lockout is persisted and survives process restarts.
- The OHLC bar in which an order was opened is skipped for stop/target evaluation because OHLC cannot establish whether the extreme occurred before or after the simulated fill.
- Completed-candle processing cursors persist in SQLite to prevent duplicate decisions after a restart.
- The SQLite file stores feed health, candles, runtime cursors, idempotent decision records, paper trade lifecycle records and a checksummed engine/risk snapshot. Each final candle checkpoint atomically commits the order ledger, engine snapshot, decision and cursor. A new order and its snapshot are also persisted immediately before that checkpoint; if interrupted in between, recovery restores the open order and old cursor, and idempotency prevents a duplicate. Startup reconciles account equity and daily realized P&L against the order ledger and refuses configuration mismatches, orphaned history or corrupt state.
- The collector checks candle completion, UTC interval alignment, OHLCV values and contiguous timestamps, including the boundary with stored candles. Conflicting histories require operator review; the WebSocket runner attempts the bounded gap recovery described above.
- Restart recovery restores open orders, account balance, daily-loss baseline/lock, realized daily P&L and drawdown peak/lock. Persisted marks are never trusted after restart; open positions require fresh live ticker marks before new risk is allowed. Existing order history without a valid matching engine snapshot fails closed.
- A SQLite process lock prevents concurrent local paper runners. A lock from another host cannot be safely reclaimed automatically and requires operator investigation.
- No real orders are submitted. This is a paper-only forward research process.

## Important market limitations

These connectors cover Binance and Bybit spot crypto only. They do not provide
XAUUSD/physical gold, S&P 500 index CFD/futures, options GEX, broker-specific
spreads, or full institutional order-flow. Those require separate providers
and verified contract specifications. Spot crypto is not a substitute for
gold or index-market feeds.

## Evidence standard

A live feed is considered connected only when a real collection cycle reports healthy data and recent timestamps. A forward test is considered started only after the paper-run process is running on an internet-connected machine and storing subsequent cycles. On 2026-12-22 at 02:49 UTC, DNS failed for `api.bybit.com`, `api.gateio.ws`, and Binance's `data-api.binance.vision`; Bybit, Gate.io and Binance HTTPS requests therefore failed before a market response. `www.github.com` resolved and returned HTTP 200 in the same probe. This diagnoses the current environment's resolver/network path, not an exchange outage. No actual market payload, live candle, or forward paper trade was verified. Mocked tests and synthetic backtests are not live-data verification.
