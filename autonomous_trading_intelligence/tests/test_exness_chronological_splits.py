from datetime import datetime, timedelta, timezone

import pytest

from autonomous_trading.exness_chronological_splits import (
    split_exness_quotes_chronologically,
)
from autonomous_trading.exness_quote_candles import ExnessQuoteCandle, PriceOHLC


def quote_rows(count=300):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    result = []
    for i in range(count):
        bid = PriceOHLC(2300, 2301, 2299, 2300)
        ask = PriceOHLC(2300.2, 2301.2, 2299.2, 2300.2)
        mid = PriceOHLC(2300.1, 2301.1, 2299.1, 2300.1)
        result.append(ExnessQuoteCandle(
            start + timedelta(minutes=i), "1m", bid, ask, mid, 10, 0.2, 0.2
        ))
    return result


def test_splits_are_chronological_non_overlapping_and_cover_all_rows():
    rows = quote_rows()
    result = split_exness_quotes_chronologically(rows)
    assert result.counts == {"training": 180, "validation": 60, "holdout": 60}
    assert result.training[-1].timestamp < result.validation[0].timestamp
    assert result.validation[-1].timestamp < result.holdout[0].timestamp
    assert (result.training + result.validation + result.holdout) == tuple(rows)


def test_custom_fractions_assign_remainder_to_holdout():
    result = split_exness_quotes_chronologically(
        quote_rows(500), training_fraction=0.70, validation_fraction=0.15
    )
    assert result.counts == {"training": 350, "validation": 75, "holdout": 75}


@pytest.mark.parametrize("train,validation", [(0, 0.2), (0.6, 0.4), (float("nan"), 0.2)])
def test_rejects_invalid_split_fractions(train, validation):
    with pytest.raises(ValueError):
        split_exness_quotes_chronologically(
            quote_rows(), training_fraction=train, validation_fraction=validation
        )


def test_rejects_insufficient_history():
    with pytest.raises(ValueError, match="Insufficient history"):
        split_exness_quotes_chronologically(quote_rows(100))


def test_rejects_duplicate_or_unsorted_timestamps():
    rows = quote_rows()
    rows[10], rows[11] = rows[11], rows[10]
    with pytest.raises(ValueError, match="chronological"):
        split_exness_quotes_chronologically(rows)
