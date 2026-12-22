from datetime import datetime, timedelta, timezone

import pytest

from autonomous_trading.xauusd import XAUUSDContractSpec


def spec(**overrides):
    values = dict(
        broker="Example Broker",
        broker_symbol="XAUUSD",
        quote_currency="USD",
        contract_size_oz_per_lot=100.0,
        tick_size=0.01,
        tick_value_per_lot=1.0,
        minimum_lot=0.01,
        lot_step=0.01,
        maximum_lot=50.0,
        observed_at_utc=datetime(2026, 12, 22, tzinfo=timezone.utc),
        source="Broker instrument specification URL / document",
    )
    values.update(overrides)
    return XAUUSDContractSpec(**values)


def test_contract_requires_broker_specific_provenance():
    with pytest.raises(ValueError, match="provenance"):
        spec(source=" ")


def test_contract_rejects_naive_timestamp():
    with pytest.raises(ValueError, match="timezone-aware"):
        spec(observed_at_utc=datetime(2026, 12, 22))


def test_contract_rejects_invalid_volume_limits():
    with pytest.raises(ValueError, match="minimum_lot"):
        spec(minimum_lot=1.0, maximum_lot=0.1)


def test_metadata_freshness_passes_and_rejects_stale():
    item = spec()
    item.validate_freshness(
        now=datetime(2026, 12, 22, 1, tzinfo=timezone.utc),
        maximum_age_seconds=7200,
    )
    with pytest.raises(ValueError, match="stale"):
        item.validate_freshness(
            now=datetime(2026, 12, 24, tzinfo=timezone.utc),
            maximum_age_seconds=3600,
        )


def test_metadata_rejects_future_timestamp():
    with pytest.raises(ValueError, match="future"):
        spec().validate_freshness(
            now=datetime(2026, 12, 21, tzinfo=timezone.utc)
        )


def test_pnl_uses_broker_tick_value_and_lot_size():
    item = spec(tick_size=0.10, tick_value_per_lot=10.0)
    assert item.pnl_usd(entry=2000.0, exit_price=2001.0, lots=0.5) == pytest.approx(50.0)


def test_stop_sizing_rounds_down_to_volume_step():
    item = spec(tick_size=0.10, tick_value_per_lot=10.0)
    # $100 stop risk budget, $5 per lot risk => 20 lots.
    assert item.lots_for_stop_risk(
        risk_budget_usd=100, entry=2000, stop=1999.5
    ) == pytest.approx(20.0)


def test_stop_sizing_returns_zero_if_minimum_lot_exceeds_budget():
    item = spec(minimum_lot=0.1, lot_step=0.1, tick_size=0.1,
                tick_value_per_lot=10.0)
    assert item.lots_for_stop_risk(
        risk_budget_usd=1, entry=2000, stop=1999
    ) == 0.0


def test_stop_sizing_never_exceeds_maximum_lot():
    item = spec(maximum_lot=1.0, tick_size=0.1, tick_value_per_lot=10.0)
    assert item.lots_for_stop_risk(
        risk_budget_usd=1000, entry=2000, stop=1999
    ) == pytest.approx(1.0)


def test_pnl_rejects_invalid_values():
    with pytest.raises(ValueError):
        spec().pnl_usd(entry=2000, exit_price=float("nan"), lots=1)
