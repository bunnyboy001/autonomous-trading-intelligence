# Synthetic research smoke test — 2026-12-21

This run validates the backtest and walk-forward reporting pipeline only.

**Historical record:** these reports were generated before the event-ordering
and cost-inclusive sizing corrections. The commands below now produce different
results. See `../synthetic_event_order_2026-12-21/` for the corrected smoke run.

**The 3,000 OHLCV bars are generated synthetic data, not exchange history.**
The return and profit-factor figures below must not be interpreted as evidence
of a real-market edge or expected future returns.

## Reproduction

From the project root, after installing the package:

```bash
python -m autonomous_trading.cli backtest --csv research_runs/synthetic_smoke_2026-12-21/SYNTHETIC_BTC_1h.csv --symbol SYNTHETIC_BTC --interval 1h --strategy trend_breakout --report research_runs/synthetic_smoke_2026-12-21/backtest.json --trades research_runs/synthetic_smoke_2026-12-21/trades.csv
python -m autonomous_trading.cli validate --csv research_runs/synthetic_smoke_2026-12-21/SYNTHETIC_BTC_1h.csv --symbol SYNTHETIC_BTC --interval 1h --strategies trend_breakout mean_reversion --folds 4 --report research_runs/synthetic_smoke_2026-12-21/validation.json
```

## Results

- Trend breakout backtest: 136 trades, +6.95% simulated return, 6.09% maximum drawdown, 1.31 profit factor.
- Trend breakout walk-forward: 4 chronological folds, 3 positive folds, 1 negative fold, 1.05 aggregate profit factor.
- Mean reversion walk-forward: 1 positive fold out of 4, 0.36 aggregate profit factor; classified weak/inconsistent.

These results are intentionally retained as a software smoke-test record, not a strategy selection or live-trading recommendation.
