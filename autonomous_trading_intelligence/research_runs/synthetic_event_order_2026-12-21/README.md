# Synthetic event-ordering smoke run

This run uses the synthetic candles from `../synthetic_smoke_2026-12-21/`.
It is a software check, not exchange history, forward testing or evidence of
an edge. The simulator still has material limitations documented in the audit.

Run from the project directory:

```bash
python -m autonomous_trading.cli backtest --csv research_runs/synthetic_smoke_2026-12-21/SYNTHETIC_BTC_1h.csv --symbol SYNTHETIC_BTC --interval 1h --strategy trend_breakout --report research_runs/synthetic_event_order_2026-12-21/backtest.json --trades research_runs/synthetic_event_order_2026-12-21/trades.csv
python -m autonomous_trading.cli validate --csv research_runs/synthetic_smoke_2026-12-21/SYNTHETIC_BTC_1h.csv --symbol SYNTHETIC_BTC --interval 1h --strategies trend_breakout mean_reversion --folds 4 --report research_runs/synthetic_event_order_2026-12-21/validation.json
```

Default fees are 0.05% per side and slippage is 0.02% per side. These are
assumptions, not verified market execution costs. Stops and targets are checked
on the entry candle, with adverse stop-first ordering for ambiguous bars.
Backtest maximum drawdown includes candle-close marks, not intrabar extremes.
The prior smoke run used different execution and sizing logic; its metrics are
not directly comparable.
