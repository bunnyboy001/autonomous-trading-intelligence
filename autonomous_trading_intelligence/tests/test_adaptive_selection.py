from datetime import datetime, timezone

from autonomous_trading.adaptive_selection import select_adaptive_candidate
from autonomous_trading.confluence import ScoredSignal
from autonomous_trading.intelligence import MultiTimeframeSnapshot
from autonomous_trading.models import Side
from autonomous_trading.strategies import StrategySignal


def candidate(side, score):
    signal = StrategySignal(side, 2, 2, 0.8, "fixture", "synthetic")
    return ScoredSignal(signal, score, (), ())


def snapshot(alignment="aligned", bias="bullish"):
    return MultiTimeframeSnapshot(
        datetime(2026, 1, 1, tzinfo=timezone.utc),
        {"M15": "up", "H1": "up", "H4": "up"},
        alignment, bias,
    )


def test_selects_highest_scoring_candidate_in_timeframe_direction():
    result = select_adaptive_candidate(
        [candidate(Side.LONG, 0.72), candidate(Side.SHORT, 0.95)],
        snapshot(),
    )
    assert result.status == "selected"
    assert result.selected.signal.side is Side.LONG
    assert result.selected.confluence_score == 0.72


def test_conflicting_timeframes_block_directional_entry():
    result = select_adaptive_candidate(
        [candidate(Side.LONG, 0.9)], snapshot("conflicted", "neutral")
    )
    assert result.status == "blocked_conflict"
    assert result.selected is None


def test_insufficient_timeframe_history_blocks_selection():
    result = select_adaptive_candidate(
        [candidate(Side.LONG, 0.9)], snapshot("insufficient_data", "neutral")
    )
    assert result.status == "insufficient_data"


def test_no_candidate_matching_bearish_bias():
    result = select_adaptive_candidate(
        [candidate(Side.LONG, 0.9)], snapshot("aligned", "bearish")
    )
    assert result.status == "no_aligned_candidate"


def test_invalid_score_threshold_rejected():
    import pytest
    with pytest.raises(ValueError, match="minimum_score"):
        select_adaptive_candidate([], snapshot(), minimum_score=2)
