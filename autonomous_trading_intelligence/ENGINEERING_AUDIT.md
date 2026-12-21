# Engineering audit and prioritized implementation plan

## Scope and evidence

The repository is a paper-only research prototype. It contains Python source,
pytest coverage, package metadata, one GitHub Actions workflow, user and
operations documentation, and explicitly synthetic research fixtures/reports.
The source supports Binance public spot OHLCV, two implemented strategy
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

- The Binance adapter validates completed klines and retries transient
  failures with bounded per-host attempts/backoff, including a capped
  `Retry-After` delay. Its four hosts share one provider, so fallback is not
  independent-source redundancy. Persisted per-host diagnostic evidence and
  gap recovery remain incomplete.
- The collector validates timestamps, OHLCV, continuity, stored-history gaps,
  and revisions. It fails closed rather than autonomously repairing gaps.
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
- Persisted market marks are not trusted after restart. An open position remains
  stale until a fresh live ticker is received, blocking additional risk.
- Runtime locks on another host cannot be validated and intentionally fail
  closed. A local PID lock is conservative and may need operator intervention
  in unusual PID-reuse or host-recovery cases.
- Daily loss and drawdown guards are conservative, but no reliable midnight
  mark is synthesized for carried positions. Risk controls do not make
  stop-gap loss bounded or validate an instrument specification's provenance.
- Portfolio correlation checks depend on caller-provided aligned return data;
  asynchronous markets and mark quality still require careful handling.
- The `portfolio-backtest` CLI now requires distinct input files with identical,
  completed, gap-free candle timelines and records source hashes and
  configuration. This avoids asynchronous-bar ambiguity in that CLI path, but
  the underlying portfolio simulator still uses realized-only daily loss and
  drawdown, assumed point values, and no funding or partial-fill model.

### Medium — automation and maintenance

- `.github/workflows/python-ci.yml` runs tests and syntax checks on pushes,
  pull requests, and manual dispatch, but the job is disabled with
  `if: ${{ false }}` because zero-overage billing could not be verified. Do not
  enable it until the owner confirms the account spending/budget controls.
- Formatting, linting, and static typing are not configured as required checks.
- CI artifact paths currently reference synthetic reports; they must remain
  labelled as synthetic and must not imply actual research or trading results.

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
4. **Research validity:** extend the fixed-rule train/validation/test and
   walk-forward reports with parameter sensitivity, regime analysis, robust
   statistical controls, and realistic gap/cost assumptions. Add independent
   holdout evidence only when real data is available.
5. **Forward paper operation:** only after real feed health, process each newly
   completed candle once; persist accepted and rejected decisions, positions,
   equity and daily risk reports; recover safely and monitor stale data.
6. **Optional automation quality:** after confirming zero-overage billing, enable
   Actions and add appropriately scoped format/lint/type checks without paid
   services or paid overages.

Do not add strategies or describe the system as profitable until the recovery,
data, and research foundations above produce independently verifiable evidence.
