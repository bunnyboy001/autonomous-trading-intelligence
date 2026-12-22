from datetime import datetime, timezone

import pytest

from autonomous_trading.exness_tick_history import ExnessTick
from autonomous_trading.exness_quote_candles import aggregate_exness_ticks
from autonomous_trading.exness_data_quality import assess_exness_data_quality
from autonomous_trading.providers import MarketDataError


def tick(second, bid=4300.0, ask=4300.2):
    return ExnessTick(datetime.fromtimestamp(second, tz=timezone.utc), bid, ask)


def test_reports_tick_gaps_and_maximum_gap():
    start = 1_798_000_020
    ticks = [tick(start), tick(start + 2), tick(start + 30)]
    candles = aggregate_exness_ticks(
        ticks, interval="1m",
        as_of=datetime.fromtimestamp(start + 120, tz=timezone.utc),
    )
    report = assess_exness_data_quality(
        ticks, candles, max_tick_gap_seconds=5
    )
    assert report.ticks_checked == 3
    assert report.maximum_tick_gap_seconds == 28
    assert len(report.tick_gaps) == 1
    assert report.tick_gaps[0].duration_seconds == 28


def test_reports_missing_candle_intervals_without_filling_them():
    start = 1_798_000_020
    ticks = [tick(start), tick(start + 180)]
    candles = aggregate_exness_ticks(
        ticks, interval="1m",
        as_of=datetime.fromtimestamp(start + 300, tz=timezone.utc),
    )
    report = assess_exness_data_quality(ticks, candles)
    assert len(candles) == 2
    assert len(report.missing_candle_intervals) == 2


def test_marks_low_tick_count_candles_sparse():
    start = 1_798_000_020
    ticks = [tick(start), tick(start + 2), tick(start + 60)]
    candles = aggregate_exness_ticks(
        ticks, interval="1m",
        as_of=datetime.fromtimestamp(start + 180, tz=timezone.utc),
    )
    report = assess_exness_data_quality(
        ticks, candles, minimum_ticks_per_candle=2
    )
    assert [item.status for item in report.candle_quality] == ["adequate", "sparse"]


def test_rejects_unordered_ticks():
    start = 1_798_000_020
    candles = ()
    with pytest.raises(MarketDataError, match="chronological"):
        assess_exness_data_quality([tick(start + 1), tick(start)], candles)


def test_rejects_invalid_thresholds():
    with pytest.raises(ValueError, match="positive"):
        assess_exness_data_quality([], [], max_tick_gap_seconds=0)
    with pytest.raises(ValueError, match="at least 1"):
        assess_exness_data_quality([], [], minimum_ticks_per_candle=0)
