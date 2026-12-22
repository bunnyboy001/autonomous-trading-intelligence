# Engineering audit and prioritized implementation plan

## Scope and evidence

The repository is a paper-only research prototype. It contains Python source,
pytest coverage, package metadata, one GitHub Actions workflow, user and
operations documentation, and explicitly synthetic research fixtures/reports.
The source supports Binance and Bybit public spot OHLCV, two implemented strategy
baselines, simulated execution, SQLite candle/trade stores, chronological
fixed-strategy folds, and reporting utilities. There is no live order-submission
or account-connection implementation. Research artifacts are not evidence of
profitability.

The recovery and fixed-rule research batch was published as
`338ed188df61e036f9554e8a436b6fa6b36a2cd1`, with 150 passing tests and 15
passing subtests at publication. Parameter-sensitivity work described below
is subsequent development.

The latest independent network probes tested DNS resolution and HTTPS requests
separately for `data-api.binance.vision`, `api.binance.com`,
`api1.binance.com`, and `api2.binance.com`. DNS failed for every hostname;
HTTPS returned HTTP 000 because the names could not be resolved. This diagnoses
the current execution environment's resolver/network path, not Binance service
availability. No market payload was received or validated, and no live candles
or forward paper trades were recorded.

On 2026-12-21 at 20:24 UTC, a follow-up environment probe also failed DNS
for `api.exchange.coinbase.com` and `api.kraken.com`, while
`www.github.com` resolved. HTTPS attempts to Binance, Coinbase Exchange and
Kraken failed before a market response. This supports a hostname/network-path
restriction in this execution environment; it does not establish provider
outages or prove that other networks can reach the exchanges.

Coinbase Exchange publishes [historical product candles](https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-candles)
with a documented 300-candle request limit; Kraken publishes a
[public OHLC endpoint](https://docs.kraken.com/api/docs/rest-api/get-ohlc-data)
whose latest candle is uncommitted and whose recent-history window is limited.
Neither integration has been implemented or verified here. Instrument pairs
and quote currencies must be matched explicitly: USD markets are not USDT
markets and crypto is not a substitute for gold or indices.

On 2026-12-22 at 02:49 UTC, DNS and HTTPS were tested separately for the
independent Bybit and Gate.io public hosts. `api.bybit.com`,
`api.gateio.ws`, and Binance `data-api.binance.vision` failed DNS; HTTPS could
not receive a market response. `www.github.com` resolved and returned HTTP
200. This is evidence of this execution environment's network path, not an
exchange outage. No real market payload or forward paper trade was received.
The read-only Bybit public adapter is implemented and mock-tested against
[official Kline](https://bybit-exchange.github.io/docs/v5/market/kline),
[ticker](https://bybit-exchange.github.io/docs/v5/market/tickers), and
[instrument-filter](https://bybit-exchange.github.io/docs/v5/market/instrument)
schemas; live connectivity remains unverified.

On 2026-12-22 at 02:58:48 UTC, the new direct-network diagnostic independently
tested Binance (`data-api.binance.vision`), Bybit (`api.bybit.com`), Gate.io
(`api.gateio.ws`) and Coinbase (`api.exchange.coinbase.com`). All four failed
DNS with `No address associated with hostname`; TCP, TLS and HTTP were not
attempted. No geographic HTTP restriction, market response or real data sample
was observed. At 03:00:50 UTC, a direct control probe to `www.github.com`
resolved, established TCP and certificate-verified TLS 1.3, and received HTTP
301. These tests describe this runtime's direct network path, not exchange
availability elsewhere; proxy paths were not tested by this diagnostic.

On 2026-12-22 at 04:49:04 UTC, `diagnose-providers` independently tested
Binance REST `data-api.binance.vision` and WebSocket
`data-stream.binance.vision:443`, Bybit `api.bybit.com` and
`stream.bybit.com`, Kraken `api.kraken.com` and `ws.kraken.com`, and Coinbase
Exchange REST `api.exchange.coinbase.com` and Advanced Trade WebSocket
`advanced-trade-ws.coinbase.com`. DNS failed for every REST and WebSocket host
for BTC, ETH and SOL. TCP, TLS, HTTP, WebSocket handshake, subscriptions and
market payloads were not attempted; no market samples or provider comparisons
were produced. This diagnoses the resolver path in this environment, not
provider health, exchange downtime or a geographic restriction.

At 04:55 UTC on the same day, direct DNS A queries to the single configured
resolver returned `REFUSED` for the exchange hosts above, `www.python.org` and
`example.com`, but `NOERROR` for `www.github.com`. Direct verified TLS to the
GitHub control succeeded and returned HTTP 301. This establishes refusal by
the configured resolver path, not who operates it or why it refuses those
names. No independent external resolver was queried: bypassing configured
security controls is out of scope. `/etc/nsswitch.conf` used `files dns`;
`resolvectl` could not contact a system bus. Standard HTTP proxy variables
were unset while nonstandard proxy-related and CA-override variables were
present; their values were not recorded. Python's SSL context had certificate
and hostname verification enabled. Available interface/route and cgroup
indicators did not reveal an authoritative outbound policy. The portable
`python -m autonomous_trading.connectivity` command records these distinctions
without starting the trading engine or printing raw environment values.

## Findings, severity-ranked

### Critical — no evidence supports live operation or strategy profitability

- The only checked-in research data and generated reports are synthetic.
- Actual public market connectivity is currently unverified because DNS fails
  before HTTPS can connect.
- Forward paper execution therefore has not been demonstrated against actual
  newly received market data. Keep any run labelled as live/forward only when
  fresh, validated market responses are persisted.
- The project must remain paper-only. No API credentials, private account
  endpoints, real-money orders, or paid data services are required or
  implemented.

### High — remaining research-validity gaps

- `walk_forward` tests fixed strategies with chronological folds and causal
  indicator warm-up. A separate fixed-rule `split-test` now reports disjoint
  train, validation and final test windows with source checksums, but it does
  not fit or select parameters. Parameter sensitivity, nested selection and
  independent repeated holdouts remain incomplete.
- A parameter-sensitivity pipeline now ranks train/validation results while
  keeping the final test holdout out of selection. It penalizes instability,
  drawdown, insufficient samples and robustly negative train/validation
  expectancy, and reports a moving-block bootstrap. It is not a complete
  correction for strategy/parameter multiple testing or non-stationarity.
- Current strategy candidates are trend/breakout and mean reversion. Desired
  price-action, liquidity-sweep, and adaptive multi-timeframe concepts are not
  all independent validated implementations. OHLCV-derived features are
  proxies, not actual order flow, order-book depth, funding, open interest,
  options GEX, or heatmap data.
- The corrected synthetic walk-forward artifact previously carried the
  affirmative `promising_research_candidate` classification despite synthetic
  input. Its README disclosed the limitation, but the machine-readable label
  was inconsistent; the artifact is now relabelled
  `synthetic_software_check`. Re-running the generic validator still emits
  research-triage classifications, so synthetic provenance must remain
  explicit in reports.
- Instrument cost assumptions, gaps, spread, and spot filters do not fully
  represent exchange-specific execution. Binance exchange metadata does not
  establish account-specific commissions or all minimum-notional constraints.

### High — feed reliability is not production-ready

- Binance's 1-minute public WebSocket journals validated closed events before
  enqueueing them and reconciles cursor gaps with REST after reconnect. Recovered
  candles are recorded as skipped historical data, not live strategy decisions.
  Recovery refuses unresolved ledger conflicts, gaps over 998 minutes and
  gaps while any paper position is open; operator review is required. Retry
  counts are bounded and inbox retention is currently unbounded. Socket and
  REST-ticker availability remain separate. At 04:07 UTC on 2026-12-22, DNS
  failed for `stream.binance.com` and all four configured Binance REST hosts; no socket
  handshake, subscription, real candle or stream-driven paper decision was
  verified. The implementation and restart tests use synthetic messages.
- The Binance and independent Bybit adapters validate completed public spot
  klines, retry transient failures with bounded per-host attempts/backoff, and
  use documented host fallback. Bybit is selectable for historical download,
  candle collection, and the existing paper-only runtime; its data manifest
  and feed-health records retain provider provenance and SHA-256 checksums.
  Per-source candle series are isolated to prevent accidental cross-provider
  mixing. These implementations are mock-tested only because market hosts
  still fail DNS here. Persisted per-host diagnostic evidence and generic
  non-WebSocket gap recovery remain incomplete.
- Kraken and Coinbase public 1-minute USD REST adapters now validate OHLCV and
  completed candles. A persistent provider registry tracks capability and
  independent REST/WebSocket health by instrument. `diagnose-providers`
  inspects all four providers and saves validated response samples with
  provenance/checksums. `collect --provider auto-usdt|auto-usd` provides
  same-quote REST fallback only after timestamp/continuity/freshness checks and
  overlap comparison with stored candles; no USD/USDT mixing is allowed.
  Synthetic tests pass, but DNS failure prevented live validation and failover
  evidence. The paper runtimes are still limited to their Binance/Bybit
  implementations; this provider router is not a forward paper runtime.
- The dedicated Colab notebook adds a five-minute, Binance/Bybit completed
  candle observation gate before the existing Binance WebSocket paper runtime.
  The gate fails closed on gaps, conflicts, stale events, disconnection and
  overflow; it does not reconnect or perform trading. Bybit comparison is
  preflight-only and does not provide in-session paper execution fallback.
  The user reports successful Binance/Bybit forming messages and REST candles
  in Colab, but raw reports were not available here. This environment's
  2026-12-22 05:24 UTC observation attempt failed DNS before events. Five
  genuine completed candles per instrument, runtime forward decisions and
  safe reconnect behavior have not been independently demonstrated live.
- The new `diagnose-network` command records per-stage timestamps, DNS
  addresses, transport/TLS/HTTP outcomes and validated completed-candle
  evidence separately. It writes checksummed real samples only after response
  validation; no sample was produced in the failed direct probe.
- Bybit spot instrument parsing previously used derivatives-style `qtyStep`
  and `maxOrderQty` fields. It now uses documented spot `basePrecision`,
  `maxMarketOrderQty` and `minOrderAmt`; sizing rejects orders below the
  minimum amount. Public endpoint behavior remains unverified here.
- The REST-only collector validates timestamps, OHLCV, continuity, stored-history
  gaps, and revisions, and fails closed rather than repairing gaps.
- Gold and equity-index data sources and specifications are not implemented;
  crypto must not be used as their substitute.

### High — portfolio and paper-engine limitations

- Restart recovery is implemented: paper orders and checksummed engine
  snapshots are persisted; orders, equity and daily realized P&L are reconciled
  on restore; corrupt, mismatched, or orphaned execution history fails closed.
  Per-candle decisions/cursors are committed transactionally, signal/order
  keys prevent duplicate simulated orders, and a local process lock prevents
  concurrent runners. Crash, interrupted-transaction, stale-state,
  configuration-mismatch, and restart tests cover the principal paths.
- Each paper runtime cycle now also persists a checksummed UTC-day performance
  report with marked equity, realized/unrealized P&L, closed-trade statistics,
  decision outcomes, and feed-health/checksum evidence. The report remains a
  paper artifact and does not attest that a source response was live.
- Persisted market marks are not trusted after restart. An open position remains
  stale until a fresh live ticker is received, blocking additional risk.
- A configured symbol's unhealthy feed or missed-candle/warmup state now blocks
  new portfolio risk on other symbols. Failed ticker refreshes invalidate marks
  immediately; reports omit unreliable marked equity and unrealized P&L.
  A synthetic end-to-end test covers feed, decision, paper fill, persistence,
  restart and duplicate-candle handling; it is not live forward evidence.
- Runtime locks on another host cannot be validated and intentionally fail
  closed. A local PID lock is conservative and may need operator intervention
  in unusual PID-reuse or host-recovery cases.
- The forward paper engine's daily-loss and drawdown guards are conservative;
  its UTC-day transition still blocks new risk for carried positions without a
  trusted midnight baseline. The separate historical portfolio simulator now
  carries the previous completed marked equity across midnight. Neither
  control makes stop-gap loss bounded or validates instrument-spec provenance.
- Portfolio correlation checks depend on caller-provided aligned return data;
  asynchronous markets and mark quality still require careful handling.
- The `portfolio-backtest` CLI now requires distinct input files with identical,
  completed, gap-free candle timelines and records source hashes and
  configuration. The simulator now requires synchronized timestamps, marks
  open positions at candle opens and closes with estimated round-trip costs,
  calculates peak/drawdown from marked equity, and enforces a latched daily-loss
  limit against the previous completed UTC-day equity mark. Missing or
  asynchronous marks fail closed. It still assumes point value 1 and does not
  model correlation-aware risk, funding, borrow, partial fills, market impact,
  or intrabar price paths.

### Medium — automation and maintenance

- On 2026-12-22, the minimal GitHub Actions Python CI workflow was enabled
  on the main branch. It runs on pushes, pull requests and manual dispatch,
  installs the package and pytest on Python 3.11, compiles the package, and
  runs the full test suite. The workflow has read-only repository permissions,
  a 10-minute job timeout, and no artifact upload step to avoid unnecessary
  storage use. The first post-enable run completed successfully; this verifies
  that run only, not future Actions billing or account-level spending controls.
- Formatting, linting, and static typing are not configured as required checks.
- CI executes software checks only. It does not fetch live market data, run
  continuous paper trading, or establish strategy profitability.

### Medium — historical data persistence

- Downloads now require the requested candle count, validate UTC alignment and
  completion, and stage data before replacing existing files. The CSV and its
  manifest are replaced separately, so a crash between replacements can leave
  a mismatched pair; checksum verification is required before relying on it.
- The readiness check validates checksums and manifest boundaries where
  present, but research CLI commands do not automatically require a manifest.
  Historical coverage remains bounded by the provider's available history.

## Dependency-ranked plan

1. **Paper recovery and state integrity (implemented; continue hardening):**
   atomically persist order, snapshot, decision, and cursor state; reconcile
   ledgers; fail closed on uncertain baselines; prevent duplicate processing
   and concurrent local runners; cover restart and interrupted-write behavior.
2. **Historical data integrity:** use public sources only; require manifest
   verification in reproducible research runs and improve crash-safe handling
   of CSV/manifest pairs and provider coverage beyond the current limit.
3. **Live feed diagnosis and reliability:** separate DNS, TLS/HTTPS, endpoint,
   response-schema and stale-data failures; retain per-host health evidence and
   investigate independent free sources. Do not report health until actual
   market data is validated.
4. **Research validity:** extend fixed-rule train/validation/test and
   walk-forward reports with regime analysis, stronger multiple-testing
   controls, and instrument-specific gap/cost assumptions. Add independent
   holdout evidence only when real data is available.
5. **Forward paper operation:** only after real feed health, process each newly
   completed candle once; persist accepted and rejected decisions, positions,
   equity and daily risk reports; recover safely and monitor stale data.
6. **Optional automation quality:** after confirming zero-overage billing, enable
   Actions and add appropriately scoped format/lint/type checks without paid
   services or paid overages.

Do not add strategies or describe the system as profitable until the recovery,
data, and research foundations above produce independently verifiable evidence.

## Development-only synthetic research check

The only available candle CSV is explicitly synthetic. A 2026-12-22
development-only run analyzed its first 2,400 of 3,000 bars, leaving the final
600 unevaluated in this run. It compared both strategies, causal signal-candle
regimes, three fixed parameter settings and baseline/stressed costs. In the
single-market marked portfolio, trend baseline/stressed returns were +3.19%
and -4.41%, and mean-reversion returns were -8.04% and -12.40%, respectively.
These are synthetic software diagnostics, not historical market results or
profitability evidence. Previous checked-in smoke tests used the full synthetic
fixture, so its withheld portion is not an independent holdout. No actual
historical market dataset was available for a real multi-market backtest.
