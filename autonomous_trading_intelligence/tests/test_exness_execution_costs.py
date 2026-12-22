import pytest

from autonomous_trading.models import Side
from autonomous_trading.exness_execution_costs import ExnessExecutionSpec, estimate_quote_fill


@pytest.fixture
def spec():
    # Synthetic test inputs only; not asserted Exness contract/account values.
    return ExnessExecutionSpec("XAUUSDm", 100, 3.5, 0.05, -2.0, 1.0)


def test_long_uses_ask_entry_and_bid_exit_and_deducts_costs(spec):
    result = estimate_quote_fill(
        side=Side.LONG, quantity_lots=0.1,
        entry_bid=2300.0, entry_ask=2300.2,
        exit_bid=2310.0, exit_ask=2310.2,
        holding_nights=2, spec=spec,
    )
    assert result.entry_fill == pytest.approx(2300.25)
    assert result.exit_fill == pytest.approx(2309.95)
    assert result.gross_pnl_usd == pytest.approx(97.0)
    assert result.commission_usd == pytest.approx(0.7)
    assert result.swap_usd == pytest.approx(-0.4)
    assert result.net_pnl_usd == pytest.approx(95.9)
    assert result.spread_cost_usd == pytest.approx(2.0)
    assert result.slippage_cost_usd == pytest.approx(1.0)


def test_short_uses_bid_entry_and_ask_exit(spec):
    result = estimate_quote_fill(
        side=Side.SHORT, quantity_lots=0.1,
        entry_bid=2300.0, entry_ask=2300.2,
        exit_bid=2290.0, exit_ask=2290.2,
        holding_nights=1, spec=spec,
    )
    assert result.entry_fill == pytest.approx(2299.95)
    assert result.exit_fill == pytest.approx(2290.25)
    assert result.gross_pnl_usd == pytest.approx(97.0)
    assert result.swap_usd == pytest.approx(0.1)
    assert result.net_pnl_usd == pytest.approx(96.4)


def test_rejects_invalid_quote_and_quantity(spec):
    with pytest.raises(ValueError, match="positive"):
        estimate_quote_fill(
            side=Side.LONG, quantity_lots=0,
            entry_bid=2300, entry_ask=2300.1,
            exit_bid=2301, exit_ask=2301.1,
            holding_nights=0, spec=spec,
        )
    with pytest.raises(ValueError, match="Ask"):
        estimate_quote_fill(
            side=Side.LONG, quantity_lots=0.1,
            entry_bid=2300.2, entry_ask=2300.1,
            exit_bid=2301, exit_ask=2301.1,
            holding_nights=0, spec=spec,
        )


def test_rejects_negative_nights_and_bad_spec():
    valid = ExnessExecutionSpec("XAUUSDm", 100, 3.5, 0.05, -2, -1)
    with pytest.raises(ValueError, match="holding_nights"):
        estimate_quote_fill(
            side=Side.LONG, quantity_lots=0.1,
            entry_bid=2300, entry_ask=2300.1,
            exit_bid=2301, exit_ask=2301.1,
            holding_nights=-1, spec=valid,
        )
    with pytest.raises(ValueError, match="non-negative"):
        ExnessExecutionSpec("XAUUSDm", 100, 3.5, 0.05, -2, float("nan"))
