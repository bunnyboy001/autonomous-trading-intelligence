from datetime import datetime, timedelta, timezone

import pytest

from autonomous_trading.exness_account_constraints import ExnessAccountConstraints
from autonomous_trading.exness_execution_costs import ExnessExecutionSpec
from autonomous_trading.exness_quote_candles import ExnessQuoteCandle, PriceOHLC
from autonomous_trading.exness_strategy_comparison import compare_exness_strategies


def flat_quotes(count=65):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    result = []
    for i in range(count):
        bid_price = 2300.0
        bid = PriceOHLC(bid_price, bid_price, bid_price, bid_price)
        ask = PriceOHLC(bid_price + 0.2, bid_price + 0.2, bid_price + 0.2, bid_price + 0.2)
        mid = PriceOHLC(bid_price + 0.1, bid_price + 0.1, bid_price + 0.1, bid_price + 0.1)
        result.append(ExnessQuoteCandle(
            start + timedelta(minutes=i), "1m", bid, ask, mid, 10, 0.2, 0.2
        ))
    return result


def test_compares_all_strategies_on_same_quote_history():
    spec = ExnessExecutionSpec("XAUUSDm", 100, 3.5, 0.05, -2.0, 1.0)
    account = ExnessAccountConstraints(0.01, 0.01, 10, 100, "UTC", "21:00", 2)
    result = compare_exness_strategies(
        flat_quotes(), spec=spec, account_constraints=account
    )
    assert set(result.results) == {"trend_breakout", "mean_reversion", "range_rejection"}
    assert result.common_input_candles == 65
    assert all(item.trade_count == 0 for item in result.results.values())
    assert all(item.final_equity_usd == pytest.approx(10_000)
               for item in result.results.values())


def test_comparison_rejects_insufficient_history():
    spec = ExnessExecutionSpec("XAUUSDm", 100, 3.5, 0.05, -2.0, 1.0)
    account = ExnessAccountConstraints(0.01, 0.01, 10, 100, "UTC", "21:00", 2)
    with pytest.raises(ValueError, match="60 quote candles"):
        compare_exness_strategies(
            flat_quotes(59), spec=spec, account_constraints=account
        )
