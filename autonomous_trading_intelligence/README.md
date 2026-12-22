# Autonomous Trading Intelligence

A zero-cost-first, paper-only research project. It includes public Binance,
Bybit, Kraken and Coinbase spot market-data adapters, OHLCV validation, two rule-based research strategies,
historical simulation, chronological validation, and restartable simulated
paper execution. It does **not** connect to a trading account, submit live
orders, or claim profitability.

## Current scope
- Public, unauthenticated Binance, Bybit, Kraken and Coinbase spot market data
  for crypto only.
- Validated candle storage, historical CSV ingestion, and checksum manifests.
- Trend-breakout and mean-reversion research rules with causal OHLCV features.
- Cost-aware paper backtests, walk-forward folds, and fixed-rule chronological
  train/validation/test screening.
- Restart recovery, idempotent signal processing, and portfolio risk controls
  for simulated paper orders.
- Direct DNS/TCP/TLS/HTTP/WebSocket diagnostics for four public exchanges; a
  healthy result requires validated market payloads, not merely a successful
  handshake or HTTP status.

## Important
- Paper mode only. Live execution is intentionally absent.
- Strategy parameters are experimental and must be validated with historical data, realistic fees, slippage, and out-of-sample testing.
- Do not add broker credentials or enable live trading in this project.
- A $10,000 paper balance is a simulation assumption, not money or an account balance verified by this code.

## Requirements
- Python 3.11+
- Runtime uses the Python standard library plus the pinned `websocket-client`
  dependency for streaming and diagnostics; pytest is needed for tests.

## Test
```bash
python -m pytest -q
```

See [FORWARD_TESTING.md](FORWARD_TESTING.md) for historical-data, split-test,
walk-forward, network-diagnostic and live-data paper-only commands. See
[ENGINEERING_AUDIT.md](ENGINEERING_AUDIT.md) for verified limitations and
remaining implementation priorities.

For a bounded mobile Colab session, use the repository-root
`ATI_Colab_Live_Paper.ipynb`. It requires five minutes of validated Binance
and Bybit completed-candle observations before starting the existing
Binance paper runtime. Bybit is a preflight comparison, not automatic paper
failover; Colab is not a permanent runtime. Live results remain unverified
until the notebook itself records genuine exchange events.

Run the portable public-data diagnostic without starting the trading engine:

```bash
python -m autonomous_trading.connectivity --timeout 4 --json connectivity-report.json
```

It emits a readable report and a new JSON file, tests only already configured
DNS resolvers, and omits proxy credentials and raw exception text. See
[FORWARD_TESTING.md](FORWARD_TESTING.md) before sharing reports or using an
alternate runtime.

## Project structure
The implementation is under `src/autonomous_trading/`, with focused tests in
`tests/`, and synthetic-only research examples in `research_runs/`.


## Milestone 2: historical data ingestion

`src/autonomous_trading/market_data.py` reads CSV files with the columns
`timestamp,open,high,low,close,volume`. It requires timezone-aware ISO-8601
timestamps or Unix seconds, validates OHLC relationships and non-negative
volume, and reports duplicate timestamps, out-of-order rows, and missing
intervals. When an interval is supplied, opening timestamps must align to
UTC intervals (weekly bars start Monday). Invalid rows are excluded and
reported; the loader never silently repairs market data.

Example:
```python
from autonomous_trading.market_data import ingest_csv

result = ingest_csv("data/raw/BTC_1h.csv", expected_interval_seconds=3600)
print(result.report)
```


## Milestone 3: features, strategies, and research backtester

- `features.py` computes EMA, Wilder-style RSI/ATR, prior-window highs/lows,
  and rolling return volatility using only information available at each bar.
- `strategies.py` contains two transparent research candidates: trend breakout
  and mean reversion. These are hypotheses, not validated profitable systems.
- `backtest.py` enters at the next bar open after a completed-bar signal,
  applies configurable fees and slippage, sizes from a fixed equity risk
  fraction, and assumes stop-first when stop and target are both touched in
  the same OHLC bar (conservative ambiguity handling).

Run:
```bash
python -m unittest discover -s tests -v
```

A backtest on synthetic test candles is only a software test. Do not interpret
it as evidence of trading performance. Real historical datasets, instrument
contract specifications, funding/borrow costs, spread, execution constraints,
walk-forward validation, and out-of-sample results are still required.


## Milestone 4: regime classification and validation

- `regime.py` classifies directional, neutral, transition and elevated-volatility
  conditions using completed-bar indicators.
- `decision.py` arbitrates candidate strategies and rejects mean-reversion
  candidates during strong directional regimes.
- `validation.py` provides chronological walk-forward evaluation windows.
  It uses fixed strategy parameters and does not tune on test windows.

These modules are research baselines. The walk-forward helper currently
reports independent segment results and is not a full portfolio simulation
with capital carried between folds. That limitation must be addressed before
using it for final performance claims.


## Milestone 5: paper execution and trade audit

- `paper_execution.py` simulates opening and closing positions with configurable
  fees and slippage. It is an in-memory paper broker only; it has no live
  exchange connection or order-routing capability.
- `trade_store.py` persists paper-order lifecycle events in SQLite and safely
  updates an order when it transitions from open to closed.
- If both stop and target are touched in the same OHLC bar, the simulator
  assumes the stop occurred first.

This is an execution simulation primitive, not a continuously running bot.
The integrated paper runtime and portfolio backtester are documented below.
The primitive still does not model funding, partial fills, or latency.


## Milestone 6: integrated paper trading orchestration

`engine.py` coordinates the risk manager, paper broker and SQLite audit store.
It checks realized/marked daily loss, maximum open positions, and aggregate
open stop-risk before opening a simulated position. Checksummed snapshots,
order-ledger reconciliation, persisted decisions/cursors, and a local
single-runner lock support fail-closed restart recovery.
Each runtime cycle also persists a checksummed daily paper report with equity,
closed-trade, decision, and feed-health metrics.

Limitations: daily accounting uses UTC calendar days and blocks new risk after
a carried position crosses midnight without a trustworthy baseline. Portfolio
risk depends on explicit instrument specifications. There is no live execution
path. Restarted open positions remain stale until fresh ticker data arrives.


## Milestone 7: public crypto market-data adapters

- `providers.py` implements a read-only Binance public spot kline adapter.
  It uses only public market-data endpoints and requires no API key; transient
  failures get bounded retries and endpoint fallback.
- `BybitPublicData` independently implements public spot klines, last-price
  tickers, and instrument filters using Bybit's documented V5 endpoints. It
  paginates history, sorts reverse-ordered API rows chronologically, excludes
  the still-forming candle, and uses bounded retries and documented host
  fallback. It has no authenticated or order endpoint.
- `data_pipeline.py` downloads historical candles into validated OHLCV CSV.
- Both downloaders write provider provenance, source documentation, UTC candle
  boundaries, quality counts, file size, and a SHA-256 checksum to a manifest.
- `collect` and `paper-run` accept `--provider binance|bybit`. Paper fills
  remain simulated only and require public instrument filters at startup.
- No account, trading, wallet, or private endpoints are implemented.

Example (requires internet access in the Python runtime):
```python
from autonomous_trading.data_pipeline import download_binance_csv

report = download_binance_csv(
    symbol="BTCUSDT",
    interval="1h",
    total_candles=2000,
    output_path="data/raw/BTCUSDT_1h.csv",
)
print(report)
```

The public adapters also include Kraken and Coinbase USD spot 1-minute REST
candles. Kraken uses its public OHLC endpoint; Coinbase uses Exchange product
candles. Both implementations validate the returned pair/product, OHLCV,
timestamps and completion state. Their public endpoints require no credentials.
Coinbase Advanced Trade WebSocket candles are 5-minute buckets, not 1-minute;
the separate Exchange REST endpoint is used for 1-minute historical candles.

`diagnose-providers` independently probes each REST and WebSocket host for
BTC, ETH and SOL, recording DNS, TCP, TLS, HTTP/handshake, subscription and
payload outcomes with timestamps and checksums. `collect --provider auto-usdt`
routes only between Binance and Bybit; `auto-usd` routes only between Kraken
and Coinbase. A secondary is considered only after its candles pass timestamp,
continuity, completeness and freshness checks and overlap existing stored
candles within a strict price-deviation bound. USD and USDT are not interchangeable.
Health is stored per provider, transport and instrument in the SQLite database.
Multi-provider failover currently applies to REST candle collection only; the
paper runtimes retain their explicit Binance or Bybit provider selection.

The adapters, routing and diagnostics have synthetic-fixture tests only. On
2026-12-22 at 04:49:04 UTC, the direct diagnostic failed DNS for all REST and
WebSocket hosts tested across Binance, Bybit, Kraken and Coinbase. TCP, TLS,
HTTP, WebSocket subscription and market payload stages were therefore not
attempted; no genuine candle was received and no forward paper decision was
verified. This is evidence about this environment's resolver path, not an
exchange outage or geographic restriction. The sources do not provide gold,
equity-index, order-book depth, options GEX or institutional order-flow data.


## Milestone 8: command-line backtesting and reproducible reports

The command-line workflow now connects validated OHLCV CSV ingestion to the
existing historical backtester and writes a JSON performance report plus a
trade-level CSV ledger. It refuses invalid rows and, by default, refuses data
with missing intervals. `--allow-gaps` is an explicit override and the report
records that override.

Install the local package from the project root:
```bash
python -m pip install -e .
```

Run a research backtest:
```bash
python -m autonomous_trading.cli backtest \
  --csv data/raw/BTCUSDT_1h.csv \
  --symbol BTCUSDT \
  --interval 1h \
  --strategy trend_breakout \
  --report reports/BTCUSDT_1h_trend_breakout.json \
  --trades reports/BTCUSDT_1h_trades.csv
```

Available strategies: `trend_breakout`, `mean_reversion`.
Available interval labels include `1m`, `5m`, `15m`, `1h`, `4h`, `1d`, and `1w`.
The CLI does not automatically download data. Use the `download` command in an
internet-connected Python environment, inspect the resulting CSV and manifest,
then run a backtest or evaluation command.

The report contains instrument and interval labels, data-quality counts,
initial/final equity, net profit, return, maximum drawdown, trade count, win
rate, profit factor and a trade ledger. These are historical simulation
statistics only. They are not proof of future profitability. The single-market
backtest is OHLCV-based and uses fixed strategy parameters. A separate
`split-test` command reports fixed-rule chronological train, validation and
test partitions with a source checksum; it does not fit parameters or establish
statistical significance. The portfolio backtest is separately documented
below.

Example chronological split report:
```bash
python -m autonomous_trading.cli split-test \
  --csv data/raw/BTCUSDT_1h.csv --symbol BTCUSDT --interval 1h \
  --strategy trend_breakout --report reports/BTCUSDT_split_test.json
```

Parameter sensitivity uses a disjoint train/validation/test protocol rather
than selecting on the final holdout:

```bash
python -m autonomous_trading.cli sensitivity \
  --csv data/raw/BTCUSDT_1h.csv --symbol BTCUSDT --interval 1h \
  --strategy trend_breakout --report reports/BTCUSDT_sensitivity.json
```

Selection is based only on train/validation robustness, positive returns and
trades in both periods, and a minimum 30-trade combined sample by default.
The report adds a moving-block bootstrap for train and
validation trades; weak returns, instability, drawdown, small samples and
robustly negative expectancy are penalized. Only the selected scenario is
evaluated on the final test. Repeatedly adjusting the process after observing
the test invalidates its independence.


## Milestone 9: shared-capital portfolio backtesting

`portfolio_backtest.py` evaluates multiple instruments with one shared equity
pool. It ranks simultaneous candidates by signal score, allows at most one
open position per instrument, and enforces shared maximum-position,
aggregate-open-risk and marked-equity daily-loss limits. It supports multiple
strategy candidates and records which strategy generated each trade.

Example:
```python
from autonomous_trading.market_data import ingest_csv
from autonomous_trading.portfolio_backtest import (
    PortfolioConfig, run_portfolio_backtest,
)

btc = ingest_csv("data/raw/BTCUSDT_1h.csv", 3600).candles
eth = ingest_csv("data/raw/ETHUSDT_1h.csv", 3600).candles

result = run_portfolio_backtest(
    {"BTCUSDT": btc, "ETHUSDT": eth},
    strategy_names=("trend_breakout", "mean_reversion"),
    config=PortfolioConfig(),
)
print(result)
```

Marked equity is sampled at synchronized candle opens and closes, includes
estimated round-trip fees and exit slippage for open positions, and supplies
the reported peak and maximum drawdown. UTC daily-loss baselines carry the
prior completed portfolio mark across midnight; a loss breach blocks additional
entries through that day. This remains a research baseline, not a production
portfolio simulator: it assumes point value 1 and does not model
correlation-aware risk, funding, borrow, exchange-specific quantity steps,
partial fills or market impact. All markets must have identical timestamp
sequences; missing or asynchronous marks are rejected. OHLC candles cannot
reconstruct the intrabar price path. Do not interpret results as validated
profitability. The `portfolio-backtest` CLI also records input hashes and
configuration; see `FORWARD_TESTING.md`.


## Milestone 10: out-of-sample strategy validation

`validation.py` now compares fixed candidate strategies over identical,
chronological, non-overlapping test windows. Pre-test bars warm up indicators,
but the backtester does not open positions before each fold's test boundary.
Each fold starts with fresh simulated equity, so fold returns are comparable
but are not a continuous compounded portfolio curve.

Example:
```python
from autonomous_trading.market_data import ingest_csv
from autonomous_trading.validation import validate_strategy_set
from autonomous_trading.reporting import build_validation_report, write_json_report

candles = ingest_csv("data/raw/BTCUSDT_1h.csv", 3600).candles
results = validate_strategy_set(
    candles,
    strategy_names=("trend_breakout", "mean_reversion"),
    folds=3,
)
report = build_validation_report(
    results, instrument="BTCUSDT", interval="1h",
    source_csv="data/raw/BTCUSDT_1h.csv",
)
write_json_report(report, "reports/BTCUSDT_validation.json")
```

Metrics include average and median fold return, percentage of positive folds,
worst fold return, worst fold candle-close marked drawdown, total trades and aggregate
profit factor. Screening labels are deliberately conservative and are not
live-trading approvals. Fixed parameters are not trained or optimized here;
proper nested walk-forward parameter selection, multiple-market validation,
continuous portfolio equity and portfolio mark-to-market drawdown remain future work.


CLI validation alternative:
```bash
python -m autonomous_trading.cli validate \
  --csv data/raw/BTCUSDT_1h.csv \
  --symbol BTCUSDT \
  --interval 1h \
  --strategies trend_breakout mean_reversion \
  --folds 3 \
  --report reports/BTCUSDT_validation.json
```


## Milestone 11: closed-candle integrity and dataset provenance

The Binance adapter now excludes the currently forming kline when the provider
returns its close-time field. Historical CSV downloads are validated strictly:
invalid rows and missing intervals cause the download to fail rather than
silently entering the research pipeline. A JSON sidecar manifest records
provider, symbol, interval, candle count, UTC range, download time and quality
summary.

`market_data.resample_ohlcv()` can aggregate aligned lower-timeframe candles
into larger UTC intervals (for example 1m to 5m or 15m to 1h). It only emits
complete buckets with every expected source candle; incomplete buckets are
dropped. It does not fill gaps or fabricate prices.

Example:
```python
from autonomous_trading.market_data import ingest_csv, resample_ohlcv

one_minute = ingest_csv("data/raw/BTCUSDT_1m.csv", 60).candles
five_minute = resample_ohlcv(one_minute, "1m", "5m")
```

Provider coverage is Binance and Bybit public spot crypto only. Gold, index CFDs,
futures, broker-specific contract sizes, order book, options GEX and
institutional order flow are not implemented. Do not assume a crypto spot
volume series is equivalent to centralized FX, gold or index volume.


## Milestone 12: causal market intelligence

`intelligence.py` adds a transparent OHLCV research layer:

- Prior-window swing high/low levels exclude the current candle.
- Breakout labels require a completed candle close beyond the prior range.
- Liquidity-sweep *proxies* flag a wick through a prior extreme followed by a close back inside.
- ATR-normalized volatility is classified as low, normal or high relative to a trailing baseline.
- Multi-timeframe trend snapshots use only candles timestamped at or before each decision timestamp; conflicting timeframe trends are labelled conflicted rather than forced into a directional trade.

Example:
```python
from autonomous_trading.intelligence import analyze_structure, align_timeframes

structure = analyze_structure(candles, lookback=20)
mtf = align_timeframes({"1h": candles_1h, "4h": candles_4h}, lookback=20)
print(structure[-1])
print(mtf[-1])
```

Important limitations:
- A wick-and-close pattern is only an OHLCV proxy. It does not prove that stop orders were swept or reveal actual resting liquidity.
- This module does not provide order-book depth, tape/order flow, options gamma exposure (GEX), heatmaps, news, or macro data.
- The multi-timeframe function assumes supplied candle timestamps refer to completed bars. Use complete-only resampling and do not pass a still-forming higher-timeframe candle.
- These labels are descriptive inputs, not standalone trade signals. No profitability claim is made.


## Milestone 13: evidence-aware strategy arbitration

The decision layer now exposes an assessment for every strategy candidate:
- Strategy's original score.
- Context score from trend, momentum, structure, volatility and explicitly neutral placeholders for unavailable liquidity/macro inputs.
- Combined score (65% strategy score, 35% context evidence).
- Accepted/rejected status and a human-readable reason.
- Selected strategy and final quality score when a candidate passes.

A high-volatility regime is rejected until a dedicated volatility-aware risk model exists. Mean-reversion candidates are blocked in directional trends. No unavailable macro, order-flow or liquidity feed is represented as observed data.

This is a transparent research heuristic, not a statistically calibrated probability of success. The 0.72 default threshold is provisional and must be evaluated with realistic out-of-sample data before any live use.


## Milestone 14: strategy performance intelligence

`performance.py` analyzes closed trade records by strategy and reports:
- Trade count, win/loss/breakeven counts and win rate.
- Net P&L, expectancy, average win/loss and profit factor.
- Maximum realized drawdown and longest consecutive losing streak.
- Share of positive calendar months represented in the supplied trade history.
- A conservative status: `insufficient_sample`, `degraded`, `watch`, or `research_candidate`.

Default screening requires at least 30 closed trades, profit factor of at least 1.20, positive expectancy, and at least 60% positive months. These are provisional research thresholds, not statistical proof. The module does not automatically disable strategies or authorize live trading.

Example:
```python
from autonomous_trading.performance import analyze_strategy_performance

report = analyze_strategy_performance(trade_records, initial_equity=10_000)
for strategy in report.strategies:
    print(strategy.strategy, strategy.status, strategy.expectancy_per_trade)
```


## Milestone 15: portfolio risk intelligence

`portfolio_risk.py` adds:
- Instrument-specific point value, tick size, quantity step and min/max quantity metadata.
- Position sizing that rounds quantity down to the permitted step and includes estimated stop loss, fees and slippage in the risk budget.
- Pearson correlation estimates from timestamp-aligned close series; unequal series are rejected.
- Conservative correlated-cluster exposure limits. Connected high-correlation instruments are grouped and their open stop risks summed.
- A peak-equity drawdown guard that latches permanently once its configured threshold is reached.

The module does not automatically connect to a broker or obtain contract metadata. Verified instrument specifications and timestamp-aligned completed price series must be supplied by a trusted adapter. Correlation is unstable, regime-dependent and not a guarantee that assets will remain correlated. This is a research safety layer, not a substitute for exchange margin, liquidation, gap, liquidity or execution-risk controls.


## Milestone 16: integrated portfolio risk gate

The paper engine now requires an explicit `InstrumentSpec` for each symbol before it can open a position. It uses instrument-aware quantity-step sizing with estimated stop loss, fees and slippage, checks the total open-risk ceiling, and applies a latched peak-equity drawdown circuit breaker. If aligned close histories are supplied with `set_correlation_prices`, correlated-cluster risk checks are also applied.

Example setup:
```python
from autonomous_trading.portfolio_risk import InstrumentSpec
specs = {
    "BTCUSDT": InstrumentSpec(
        "BTCUSDT", point_value=1.0, tick_size=0.01,
        quantity_step=0.001, minimum_quantity=0.001,
        maximum_quantity=100.0, fee_rate=0.0005, slippage_rate=0.0002
    )
}
engine = PaperTradingEngine(broker, store, instrument_specs=specs)
```

The engine rejects symbols without supplied specifications. Never copy the example values to a real venue without verifying its exact contract rules. The paper broker still uses simplified fills and does not model partial fills, gaps, liquidation or exchange margin. Correlation checks run only after aligned close histories have been supplied; otherwise only total-risk limits apply.


## Milestone 17: risk accounting integrity

The paper engine now uses each instrument's fee and slippage assumptions as the source of truth when simulating fills; broker-wide defaults no longer silently override the instrument specification. Paper orders retain point value and cost rates, and SQLite stores these fields for auditability (with additive migration for earlier databases).

Open-position risk now includes stop-distance exposure plus estimated round-trip fees and slippage. The engine also maintains mark-to-market equity using the latest supplied completed close, estimates exit costs, reports unrealized P&L and drawdown, and latches the drawdown guard when marked equity breaches the configured threshold. Missing or stale marks for open positions block additional entries. The default mark freshness window is five minutes and can be configured.

These are still estimates. Backtest and paper fills now account for adverse
gaps through stops, but gaps can exceed the planned risk budget. Partial fills,
spread dynamics, liquidation, margin and market impact are not modelled.
Mark-to-market safety depends on timely, correctly timestamped prices. A stale
feed blocks new risk; it is not a price forecast.

## Milestone 18: dataset provenance and readiness gate

`dataset_quality.py` adds a fail-closed research-readiness check for downloaded OHLCV CSVs. It verifies the adjacent provenance manifest, manifest version, filename, file size, SHA-256 checksum, validated row count, duplicate/order/alignment/gap checks, minimum history length and latest-candle completeness and freshness. Requested coverage and first/last timestamps are checked when present. The downloader writes file size and SHA-256 into its manifest.

Example:
```python
from autonomous_trading.dataset_quality import assess_dataset

readiness = assess_dataset("data/BTCUSDT_1h.csv", minimum_candles=500)
if not readiness.ready:
    raise RuntimeError("Dataset is not ready: " + "; ".join(readiness.reasons))
```

A ready dataset has passed these mechanical checks only. It may still contain survivorship bias, regime imbalance, exchange-specific artifacts or insufficient coverage for a strategy. This gate does not validate economic representativeness or establish profitability.


## Milestone 19: cross-market research and cost stress matrix

`research.py` runs the existing fixed-strategy walk-forward validator independently across multiple market datasets and produces descriptive cross-market summaries. It also re-runs each strategy under explicit fee/slippage scenarios so a fragile result that disappears under higher costs is visible. The framework deliberately does not optimize indicator parameters or auto-promote a strategy. Aggregate market statistics are not a pooled portfolio backtest.

Example:
```python
from autonomous_trading.research import CostScenario, run_research_matrix, run_cost_stress

matrix = run_research_matrix({"BTCUSDT": btc_candles, "ETHUSDT": eth_candles})
stress = run_cost_stress(
    {"BTCUSDT": btc_candles},
    [CostScenario("base", 0.0005, 0.0002),
     CostScenario("stressed", 0.0020, 0.0010)],
)
```

The framework requires enough chronological data for each fold. A candidate classification is only research triage; it is not evidence of future returns. Multiple markets and scenarios do not remove data snooping, selection bias or regime risk.

## Milestone 20: adverse stop-gap execution assumptions

Both the backtester and paper broker now account for an adverse gap through a stop: if a bar opens beyond the stop, the simulated exit uses the worse opening price rather than assuming a fill at the stop level. The paper engine accepts an explicit bar open price; when omitted by legacy callers it uses the close as a compatibility fallback, which is not a realistic gap model. New integrations should always pass full OHLC bars.

Targets retain conservative limit-price fills when the market opens beyond a target. Intrabar order sequencing remains unknown from OHLC data, so when stop and target both trade in one bar, the stop is assumed first. This still does not model partial fills, spread changes, market impact, latency or exchange-specific order rules.


## Milestone 21: persistent live public-market feed

`live_feed.py` adds a read-only collector for completed Binance or Bybit spot
candles. It polls public REST endpoints, stores candles idempotently in SQLite,
and records provider provenance and a canonical candle-response SHA-256 with
each health event. A
feed is marked unhealthy when the latest completed candle is stale,
future-dated, missing, or the provider request fails. Unhealthy feed data must
not be used to authorize a new paper trade. Binance remains the default;
select Bybit with `--provider bybit`.

Run one collection cycle (default symbols BTCUSDT, ETHUSDT, SOLUSDT):

```bash
python -m autonomous_trading.cli collect --symbols BTCUSDT ETHUSDT SOLUSDT --interval 1m --cycles 1
```

Run continuously (requires an always-on computer and internet connection):

```bash
python -m autonomous_trading.cli collect --symbols BTCUSDT ETHUSDT SOLUSDT --interval 1m --poll-seconds 15 --cycles 0
```

The default SQLite database is `data/live_market.sqlite`. This collector only
collects public spot OHLCV candles; it does not trade, and it does not provide
Gold/XAUUSD, equity-index, futures funding, options GEX, or institutional order
flow. The Binance and Bybit public services document unauthenticated market-data
REST endpoints; the current implementation uses REST polling. See the official API references:
- https://developers.binance.me/en/docs/products/spot/faqs/market_data_only
- https://github.com/binance/binance-spot-api-docs/blob/master/rest-api.md
- https://bybit-exchange.github.io/docs/v5/market/kline

A live feed connection has **not** been verified from this build environment;
its network access is unavailable. The collector is implemented and tested
with deterministic provider doubles. It must be run on an internet-connected
computer to establish real feed availability and populate the database.

## Milestone 22: trade-sequence robustness diagnostics

`robustness.py` adds a deterministic circular moving-block bootstrap over
chronologically ordered net trade P/L. It reports a confidence interval for
historical mean trade expectancy, the share of bootstrap samples with positive
expectancy and total P/L, and simulated total-P/L percentiles. Contiguous blocks
preserve some short-range clustering rather than treating every trade as
independent. Small samples are explicitly classified as insufficient.

Example:
```python
from autonomous_trading.robustness import analyze_trade_robustness

result = analyze_trade_robustness(
    [trade.net_pnl for trade in backtest_result.trades],
    simulations=5000,
    block_size=5,
    seed=42,
)
print(result)
```

This is a historical uncertainty diagnostic, not a predictive model. Results
remain conditional on the supplied trade sequence and its cost assumptions;
bootstrap cannot repair biased data, unrealistic fills, regime shifts or
missing tail events. A positive classification does not enable live trading.

## Milestone 23: event-driven paper-market runtime

`paper_runtime.py` connects the read-only public candle collector to the
feature pipeline, regime-aware strategy arbitration, integrated portfolio risk
engine, SQLite trade audit store, and paper broker.

Runtime behaviour:
- Processes only healthy completed-candle feed cycles.
- Requires an explicit `InstrumentSpec` for every configured symbol; missing
  metadata fails closed rather than guessing contract sizing.
- Evaluates the latest completed candle and uses a subsequent live ticker
  snapshot for paper entry, avoiding same-close signal/entry look-ahead.
- Manages existing paper positions with the newly completed candle before
  evaluating the next candidate.
- Avoids processing the same completed candle twice during a runtime session.
- Rejects stale/unhealthy feed cycles and reports paper equity, marked equity,
  drawdown, open positions, decisions, and closed order IDs.

Example integration (run only in an internet-connected Python environment):

```python
from autonomous_trading.paper_runtime import build_paper_runtime
from autonomous_trading.portfolio_risk import InstrumentSpec

# Verify these values against the venue's current instrument metadata first.
specs = {
    "BTCUSDT": InstrumentSpec(
        symbol="BTCUSDT", point_value=1.0, tick_size=0.01,
        quantity_step=0.00001, minimum_quantity=0.00001,
        maximum_quantity=10.0, fee_rate=0.0005, slippage_rate=0.0002,
    )
}
runtime = build_paper_runtime(
    database_path="data/paper_runtime.sqlite",
    symbols=("BTCUSDT",), instrument_specs=specs, interval="1m",
)
while True:
    cycle = runtime.run_once()
    print(cycle)
    import time
    time.sleep(15)
```

The values above are illustrative only and must be checked against current
exchange metadata; they are not a verified recommendation. The runtime
restores paper positions and risk state from a checksummed SQLite snapshot
reconciled against the order ledger. It remains paper-only and does not provide
a supervised always-on service, alerts, or a live execution adapter. DNS
resolution for the configured public market-data hosts failed in the latest
environment probe, so no live market response was verified.

Run the current test suite with `python -m pytest -q`. Historical milestone test counts are not current evidence.

## Live-data historical and forward paper workflows

See [ENGINEERING_AUDIT.md](ENGINEERING_AUDIT.md) for known safety and research limitations and the prioritized implementation plan. Existing backtest results are not evidence of a validated edge.

See `FORWARD_TESTING.md` for public Binance/Bybit endpoint details,
backward-paginated historical downloaders, backtest/walk-forward commands, and
the continuous paper-only forward runner.

Quick start on an internet-connected computer after `python -m pip install -e .`:

```bash
python -m autonomous_trading.cli download --symbol BTCUSDT --interval 1h --candles 5000 --output data/raw/BTCUSDT_1h.csv
python -m autonomous_trading.cli backtest --csv data/raw/BTCUSDT_1h.csv --symbol BTCUSDT --interval 1h --strategy trend_breakout --report reports/BTCUSDT_trend.json --trades reports/BTCUSDT_trades.csv
python -m autonomous_trading.cli validate --csv data/raw/BTCUSDT_1h.csv --symbol BTCUSDT --interval 1h --strategies trend_breakout mean_reversion --folds 5 --report reports/BTCUSDT_walk_forward.json
python -m autonomous_trading.cli diagnose-websocket --timeout 5
python -m autonomous_trading.cli paper-websocket --symbols BTCUSDT ETHUSDT SOLUSDT --cycles 0 --db data/forward_paper.sqlite
# Alternatively, after verifying REST reachability:
python -m autonomous_trading.cli paper-run --symbols BTCUSDT ETHUSDT SOLUSDT --interval 1m --poll-seconds 15 --cycles 0 --db data/forward_paper.sqlite
python -m autonomous_trading.cli paper-report --db data/forward_paper.sqlite
```

The continuous runner defaults to Binance and also supports public read-only
Bybit spot endpoints. It resolves current tick/lot filters, applies explicit
fee/slippage assumptions, runs long-only paper execution, and persists
candles/feed health/cursors/trade records with provider provenance. It restores
paper positions and risk state from a checksummed snapshot reconciled with the
order ledger, but blocks new risk until open-position marks are refreshed.
Concurrent local runners are rejected. Live orders remain impossible through
this codebase. Passing software tests does not establish live connectivity or
strategy performance.

The Binance WebSocket runner journals closed events and uses REST
resynchronization after reconnects or gaps. Catch-up candles are recorded as
historical skips, not live trades; missing intervals with open paper positions
require operator review. See `FORWARD_TESTING.md` for limits and recovery steps.

The paper engine latches its daily-loss gate on realized or marked losses. If a
position spans a UTC day change, new entries are blocked for that day because
the engine cannot establish a reliable midnight equity baseline.

Synthetic pipeline smoke tests are retained under `research_runs/`. The original run predates execution fixes; the corrected run is in `synthetic_event_order_2026-12-21/`. Neither is real-market evidence. Actual live-feed health and real-market backtest results remain unverified here.
