from datetime import datetime, timezone

import pytest

from autonomous_trading.exness_tick_history import ExnessTick
from autonomous_trading.exness_quote_candles import aggregate_exness_ticks
from autonomous_trading.providers import MarketDataError


def tick(second, bid, ask):
    return ExnessTick(
        datetime.fromtimestamp(second, tz=timezone.utc), bid, ask
    )


def test_aggregates_bid_ask_mid_ohlc_and_spread():
    start = 1_798_000_020  # UTC epoch; bucketed to minute
    ticks = [
        tick(start, 4300.0, 4300.2),
        tick(start + 10, 4300.3, 4300.5),
        tick(start + 20, 4299.9, 4300.1),
    ]
    candles = aggregate_exness_ticks(
        ticks, interval="1m",
        as_of=datetime.fromtimestamp(start + 120, tz=timezone.utc),
    )
    assert len(candles) == 1
    candle = candles[0]
    assert candle.bid.open == 4300.0
    assert candle.bid.high == 4300.3
    assert candle.bid.low == 4299.9
    assert candle.bid.close == 4299.9
    assert candle.ask.open == 4300.2
    assert candle.ask.high == 4300.5
    assert candle.ask.low == 4300.1
    assert candle.mid.open == pytest.approx(4300.1)
    assert candle.tick_count == 3
    assert candle.average_spread == pytest.approx(0.2)
    assert candle.maximum_spread == pytest.approx(0.2)


def test_omits_currently_open_candle_by_default():
    start = 1_798_000_020
    candles = aggregate_exness_ticks(
        [tick(start, 4300, 4300.2)],
        interval="1m",
        as_of=datetime.fromtimestamp(start + 30, tz=timezone.utc),
    )
    assert candles == ()


def test_can_include_incomplete_candle_explicitly():
    start = 1_798_000_020
    candles = aggregate_exness_ticks(
        [tick(start, 4300, 4300.2)],
        interval="1m",
        include_incomplete=True,
        as_of=datetime.fromtimestamp(start + 30, tz=timezone.utc),
    )
    assert len(candles) == 1


def test_does_not_invent_empty_candles_for_no_tick_periods():
    start = 1_798_000_020
    candles = aggregate_exness_ticks(
        [tick(start, 4300, 4300.2), tick(start + 180, 4301, 4301.2)],
        interval="1m",
        as_of=datetime.fromtimestamp(start + 300, tz=timezone.utc),
    )
    assert len(candles) == 2
    assert candles[1].timestamp.timestamp() - candles[0].timestamp.timestamp() == 180


def test_rejects_duplicate_or_unordered_ticks():
    start = 1_798_000_020
    with pytest.raises(MarketDataError, match="chronological"):
        aggregate_exness_ticks([
            tick(start, 4300, 4300.2), tick(start, 4300, 4300.2)
        ], include_incomplete=True)


def test_rejects_naive_as_of():
    with pytest.raises(ValueError, match="timezone-aware"):
        aggregate_exness_ticks([], as_of=datetime(2026, 12, 22))


def test_rejects_invalid_bid_ask():
    start = 1_798_000_020
    with pytest.raises(MarketDataError, match="invalid"):
        aggregate_exness_ticks([tick(start, 4300.2, 4300.1)],
                               include_incomplete=True)
