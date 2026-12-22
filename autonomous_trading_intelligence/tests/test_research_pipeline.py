from datetime import datetime, timedelta, timezone

import pytest

from autonomous_trading.market_data import Candle
from autonomous_trading.research_pipeline import run_research_pipeline


def candles(count=100, minutes=15, drift=0.02):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = []
    price = 2000.0
    for index in range(count):
        previous = price
        price += drift + (0.15 if index % 7 == 0 else -0.03)
        rows.append(Candle(
            start + timedelta(minutes=minutes * index),
            previous, max(previous, price) + 0.25,
            min(previous, price) - 0.25, price, 100 + index,
        ))
    return tuple(rows)


def test_pipeline_returns_one_auditable_frame_per_primary_bar():
    primary = candles()
    higher = candles(30, minutes=60, drift=0.08)
    result = run_research_pipeline(
        {"M15": primary, "H1": higher},
        primary_timeframe="M15",
        structure_lookback=10,
        feature_options={"breakout_lookback": 10},
    )
    assert result.rows_processed == len(primary)
    assert len(result.frames) == len(primary)
    assert result.selected_count + result.blocked_count == result.rows_processed
    assert all(frame.timestamp == primary[i].timestamp for i, frame in enumerate(result.frames))


def test_pipeline_does_not_use_future_timeframe_snapshot():
    primary = candles(80)
    higher = candles(10, minutes=60)
    result = run_research_pipeline(
        {"M15": primary, "H1": higher}, primary_timeframe="M15",
        structure_lookback=8, feature_options={"breakout_lookback": 8},
    )
    for frame in result.frames:
        assert frame.timeframe.timestamp <= frame.timestamp


def test_pipeline_rejects_missing_primary_or_bad_order():
    with pytest.raises(ValueError, match="primary_timeframe"):
        run_research_pipeline({"M15": candles(30)}, primary_timeframe="H1")
    bad = list(candles(30))
    bad[5], bad[6] = bad[6], bad[5]
    with pytest.raises(ValueError, match="chronological"):
        run_research_pipeline({"M15": bad}, primary_timeframe="M15")


def test_pipeline_rejects_naive_timestamps_and_invalid_threshold():
    rows = list(candles(30))
    c = rows[0]
    rows[0] = Candle(c.timestamp.replace(tzinfo=None), c.open, c.high, c.low, c.close, c.volume)
    with pytest.raises(ValueError, match="naive"):
        run_research_pipeline({"M15": rows}, primary_timeframe="M15")
    with pytest.raises(ValueError, match="minimum_confluence_score"):
        run_research_pipeline({"M15": candles(30)}, primary_timeframe="M15",
                              minimum_confluence_score=2)
