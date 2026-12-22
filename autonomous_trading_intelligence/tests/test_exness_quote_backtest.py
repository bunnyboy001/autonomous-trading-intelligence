from datetime import datetime, timedelta, timezone

import pytest

from autonomous_trading.exness_execution_costs import ExnessExecutionSpec
from autonomous_trading.exness_quote_candles import ExnessQuoteCandle, PriceOHLC
from autonomous_trading.exness_account_constraints import ExnessAccountConstraints
from autonomous_trading.exness_quote_backtest import (
    ExnessQuoteBacktestConfig, run_exness_quote_backtest,
)


def flat_candles(count=65):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    result = []
    for i in range(count):
        price = 2300.0
        bid = PriceOHLC(price, price, price, price)
        ask = PriceOHLC(price + 0.2, price + 0.2, price + 0.2, price + 0.2)
        mid = PriceOHLC(price + 0.1, price + 0.1, price + 0.1, price + 0.1)
        result.append(ExnessQuoteCandle(
            start + timedelta(minutes=i), "1m", bid, ask, mid, 10, 0.2, 0.2
        ))
    return result


@pytest.fixture
def spec():
    # Synthetic test inputs only; not verified Exness account settings.
    return ExnessExecutionSpec("XAUUSDm", 100, 3.5, 0.05, -2.0, 1.0)


def account():
    # Synthetic values only; not Exness account settings.
    return ExnessAccountConstraints(0.01, 0.01, 10.0, 100.0, "UTC", "21:00", 2)


def test_flat_market_produces_no_trade_and_preserves_equity(spec):
    result = run_exness_quote_backtest(flat_candles(), spec=spec, account_constraints=account())
    assert result.trade_count == 0
    assert result.final_equity_usd == pytest.approx(10_000)
    assert result.net_profit_usd == pytest.approx(0)


def test_requires_minimum_history(spec):
    with pytest.raises(ValueError, match="60 quote candles"):
        run_exness_quote_backtest(flat_candles(59), spec=spec, account_constraints=account())


def test_rejects_unsorted_quote_candles(spec):
    bars = flat_candles()
    bars[2], bars[3] = bars[3], bars[2]
    with pytest.raises(ValueError, match="chronological"):
        run_exness_quote_backtest(bars, spec=spec, account_constraints=account())


def test_rejects_mixed_intervals(spec):
    bars = flat_candles()
    bars[-1] = ExnessQuoteCandle(
        bars[-1].timestamp, "5m", bars[-1].bid, bars[-1].ask,
        bars[-1].mid, 10, 0.2, 0.2
    )
    with pytest.raises(ValueError, match="one interval"):
        run_exness_quote_backtest(bars, spec=spec, account_constraints=account())


def test_rejects_invalid_strategy_configuration():
    with pytest.raises(ValueError, match="Unsupported strategy"):
        ExnessQuoteBacktestConfig(strategy="unknown")
