# Initial engineering audit and implementation plan

## Status and evidence

This project is a paper-only research prototype, not an unattended or validated
trading system. Its two OHLCV strategy baselines, simulated broker, public Binance
spot data adapter, SQLite stores, walk-forward folds and tests provide useful
starting points. No authenticated account or order-placement connector is
required or authorized. The checked-in research run is explicitly synthetic.
Software tests do not establish live connectivity or strategy performance.
This initial audit is not a line-by-line review of every file or a complete
security assessment; the remaining inventory and verification are still due.
On 2026-12-21 a single BTCUSDT, ETHUSDT and SOLUSDT public collection attempt
failed because this execution environment could not resolve the Binance hosts.
No live candles or forward paper trades were obtained in that attempt.

The prior README's 105-test claim was historical: the baseline on this checkout
was 112 passing tests. That is not independent confirmation of every milestone.
The original checked-in synthetic backtest and walk-forward commands reproduced
their documented figures before simulation fixes. They are retained as a
historical record; corrected outputs are in `research_runs/synthetic_event_order_2026-12-21/`.
Neither run uses real market data or validates a strategy.
The notebook and documentation describe a temporary Colab workflow; they are
not evidence that a continuous forward session is operating. Do not rely on the
current prototype for unattended paper trading.

## Highest-priority gaps

- **Simulation correctness:** Both research backtesters now distinguish opening
  gap exits from later intrabar exits, check entry bars, and size at the stop
  including assumed fees and slippage. Stop gaps can exceed that budget.
  Single-market drawdown includes candle-close marks, not intrabar extremes;
  portfolio drawdown remains realized-only. The portfolio uses a union of
  opening timestamps and does not model asynchronous overlapping candle
  durations. Contract point values remain assumed, not verified.
  Reports are historical smoke-test outputs, not validated evidence.
- **Forward safety:** Startup history must not be traded as new data; current
  ticker prices must not silently fall back to candle closes. These safeguards
  and a missed-candle stop are implemented in the first batch. Missed candles
  currently require operator review, not automatic recovery. SQLite order and
  cursor updates are not an atomic transaction; concurrent runners are not
  protected by a process lease. Rejected/no-signal decisions are not all
  persisted. Restart with any order history is deliberately blocked because
  equity, positions, peak drawdown and daily risk state are not reconstructed.
- **Risk:** The paper engine now latches its daily-loss gate on realized or
  marked losses, uses the lower of realized and marked equity for new risk,
  and blocks new risk for a UTC day if a position crosses the day boundary
  without a reliable midnight baseline. This is conservative, not recovery of
  an actual midnight equity mark. Correlation checks are optional and rely on caller-supplied aligned data.
  Binance metadata does not yet enforce all applicable notional filters.
  Estimated costs are not a guarantee against gaps or fills.
- **Data:** The collector now rejects incomplete, misaligned, invalid,
  discontinuous or revised completed candles, including gaps against stored
  history. Recovery is deliberately manual. The adapter uses several Binance
  hosts, not independent providers. Retry/backoff and rate-limit handling and
  persistent feed recovery need hardening. Gold and equity-index
  sources and instrument specifications remain unverified and are not
  represented by crypto.
- **Research validity:** Fixed-strategy folds are not nested parameter selection
  with an untouched final holdout. Parameter sensitivity, regime analysis,
  risk-adjusted returns and stronger multiple-testing/sample-size controls are
  incomplete. Candle-derived proxies are not genuine order flow, options GEX,
  funding or order-book data.
- **Automation:** A CI workflow is configured for tests and Python syntax
  checks, but its job is disabled with `if: ${{ false }}` because this is a
  private repository and the session could not verify the account's zero-spend
  Actions budget. After verifying a zero-overage budget, the owner can remove
  that condition to enable automatic runs. Formatting,
  lint and static typing are not yet configured or enforced. The uploaded
  research reports are existing synthetic artifacts, not new live results.
  GitHub-hosted CI consumes the account's free quota; the repository cannot
  guarantee zero overage charges if account spending settings permit them.

## Prioritized batches

1. Establish CI and prevent startup-history entries, ticker fallback and unsafe
   account resets; stop on missed candles. Preserve paper-only operation.
2. Continue simulation hardening: implement synchronized marked-equity
   portfolio drawdown and daily loss, verified instrument specifications and
   safe handling of asynchronous bars. Event ordering, entry-bar stops, gap
   fills and cost-inclusive sizing were corrected with regression tests and a
   new labelled synthetic report.
3. Implement atomic durable event, cursor, position, equity and risk state;
   single-runner protection; complete decision auditing; replay only for
   state recovery, never as live forward trades. Test crashes and restarts.
4. Continue feed hardening: add bounded backoff honoring
   rate limits, verified independent free sources and timestamp-safe storage.
   Investigate gold and indices separately without substituting crypto.
5. Add chronological train/validation/untouched holdout research, walk-forward
   selection, sensitivity and regime analysis, robust statistics and
   multiple-testing controls. Validate with synthetic fixtures before using
   independently sourced market data.
6. Add strategy candidates only after execution correctness; integrate
   verified contract specifications, exchange filters and reliable
   correlation-aware risk. Add lint, formatting and type-check baselines.

All batches require focused regression tests, the complete suite and updated
documentation. No paid services, real-money orders, secrets, or claims of
profitability are authorized.
