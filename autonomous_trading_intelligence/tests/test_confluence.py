from datetime import datetime, timezone

import pytest

from autonomous_trading.confluence import score_signal
from autonomous_trading.intelligence import StructureSnapshot
from autonomous_trading.models import Side
from autonomous_trading.strategies import StrategySignal


def signal(side=Side.LONG, score=0.8):
    return StrategySignal(side, 2.0, 2.0, score, "fixture", "synthetic test")


def structure(trend="up", breakout="bullish", sweep=None, volatility="normal"):
    return StructureSnapshot(
        datetime(2026, 1, 1, tzinfo=timezone.utc), trend,
        2300.0, 2290.0, breakout, sweep, volatility, 0.002,
    )


def test_aligned_structure_increases_candidate_rank():
    result = score_signal(signal(), structure(), minimum_score=0.65)
    assert result is not None
    assert result.confluence_score == pytest.approx(0.78)
    assert "structure_trend_aligned" in result.supporting_factors
    assert "range_breakout_aligned" in result.supporting_factors


def test_opposed_structure_rejects_candidate_at_threshold():
    result = score_signal(
        signal(), structure(trend="down", breakout=None, volatility="high"),
        minimum_score=0.65,
    )
    assert result is None


def test_sweep_is_explicitly_labelled_as_ohlc_proxy():
    result = score_signal(signal(), structure(sweep="bullish"))
    assert result is not None
    assert "liquidity_sweep_reclaim_proxy" in result.supporting_factors


def test_short_candidate_uses_bearish_structure():
    result = score_signal(
        signal(Side.SHORT), structure(trend="down", breakout="bearish")
    )
    assert result is not None
    assert result.confluence_score == pytest.approx(0.78)


def test_invalid_threshold_and_signal_score_are_rejected():
    with pytest.raises(ValueError, match="minimum_score"):
        score_signal(signal(), structure(), minimum_score=1.1)
    with pytest.raises(ValueError, match="signal score"):
        score_signal(signal(score=float("nan")), structure())
