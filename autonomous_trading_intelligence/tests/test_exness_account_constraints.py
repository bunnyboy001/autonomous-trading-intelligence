from datetime import datetime, timezone

import pytest

from autonomous_trading.exness_account_constraints import ExnessAccountConstraints


@pytest.fixture
def constraints():
    # Synthetic test configuration only, not Exness account settings.
    return ExnessAccountConstraints(
        minimum_lot=0.01, lot_step=0.01, maximum_lot=5.0,
        effective_max_leverage=100.0,
        rollover_timezone="UTC", rollover_time_local="21:00",
        triple_swap_weekday=2, triple_swap_multiplier=3.0,
    )


def test_rounds_lots_down_and_respects_minimum_and_maximum(constraints):
    assert constraints.round_lots_down(0.027) == pytest.approx(0.02)
    assert constraints.round_lots_down(0.009) == 0
    assert constraints.round_lots_down(9.0) == pytest.approx(5.0)


def test_margin_estimate_uses_effective_leverage(constraints):
    margin = constraints.required_margin_usd(
        price=2300, lots=0.1, contract_size_oz_per_lot=100
    )
    assert margin == pytest.approx(230.0)


def test_rollover_count_uses_configured_local_boundary(constraints):
    entry = datetime(2026, 12, 22, 20, 59, tzinfo=timezone.utc)
    exit_time = datetime(2026, 12, 23, 21, 1, tzinfo=timezone.utc)
    count, swap = constraints.rollover_charges(
        entry_time=entry, exit_time=exit_time,
        lots=0.1, swap_usd_per_lot_per_night=-2.0,
    )
    # Tue 21:00 and Wed 21:00; Wednesday boundary receives 3x weight.
    assert count == 2
    assert swap == pytest.approx(-0.8)


def test_no_rollover_is_charged_before_boundary(constraints):
    entry = datetime(2026, 12, 22, 21, 0, tzinfo=timezone.utc)
    exit_time = datetime(2026, 12, 22, 21, 0, tzinfo=timezone.utc)
    count, swap = constraints.rollover_charges(
        entry_time=entry, exit_time=exit_time,
        lots=0.1, swap_usd_per_lot_per_night=-2.0,
    )
    assert count == 0
    assert swap == 0


def test_rejects_naive_rollover_times(constraints):
    with pytest.raises(ValueError, match="timezone-aware"):
        constraints.rollover_charges(
            entry_time=datetime(2026, 1, 1),
            exit_time=datetime(2026, 1, 2, tzinfo=timezone.utc),
            lots=0.1, swap_usd_per_lot_per_night=-2.0,
        )


def test_rejects_invalid_configuration():
    with pytest.raises(ValueError, match="Unknown rollover timezone"):
        ExnessAccountConstraints(0.01, 0.01, 1, 100, "Unknown/Zone", "21:00", 2)
