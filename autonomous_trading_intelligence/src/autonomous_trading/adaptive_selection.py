"""Adaptive candidate selection using explicit multi-timeframe alignment.

This module selects among already-scored candidates. It does not alter signals,
learn weights, or claim statistical adaptation from unvalidated data.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Sequence

from .confluence import ScoredSignal
from .intelligence import MultiTimeframeSnapshot
from .models import Side


@dataclass(frozen=True)
class AdaptiveSelection:
    selected: ScoredSignal | None
    status: str
    timeframe_alignment: str
    directional_bias: str
    reason: str


def select_adaptive_candidate(
    candidates: Sequence[ScoredSignal],
    timeframe: MultiTimeframeSnapshot,
    *,
    minimum_score: float = 0.65,
    require_aligned_timeframes: bool = True,
) -> AdaptiveSelection:
    """Select the highest-ranked candidate consistent with timeframe context."""
    if not isfinite(minimum_score) or not 0 <= minimum_score <= 1:
        raise ValueError("minimum_score must be between 0 and 1")
    if not isinstance(require_aligned_timeframes, bool):
        raise ValueError("require_aligned_timeframes must be boolean")

    eligible = [item for item in candidates
                if isfinite(item.confluence_score)
                and minimum_score <= item.confluence_score <= 1]
    if not eligible:
        return AdaptiveSelection(None, "no_candidate", timeframe.alignment,
                                 timeframe.directional_bias, "No candidate met the score threshold.")

    if timeframe.alignment == "insufficient_data":
        return AdaptiveSelection(None, "insufficient_data", timeframe.alignment,
                                 timeframe.directional_bias, "Multi-timeframe history is insufficient.")
    if timeframe.alignment == "conflicted" and require_aligned_timeframes:
        return AdaptiveSelection(None, "blocked_conflict", timeframe.alignment,
                                 timeframe.directional_bias, "Timeframes disagree; directional entry blocked.")

    if timeframe.directional_bias == "bullish":
        matching = [item for item in eligible if item.signal.side is Side.LONG]
    elif timeframe.directional_bias == "bearish":
        matching = [item for item in eligible if item.signal.side is Side.SHORT]
    else:
        matching = eligible if not require_aligned_timeframes else []

    if not matching:
        return AdaptiveSelection(None, "no_aligned_candidate", timeframe.alignment,
                                 timeframe.directional_bias, "No candidate agrees with the available timeframe bias.")

    selected = max(matching, key=lambda item: item.confluence_score)
    return AdaptiveSelection(selected, "selected", timeframe.alignment,
                             timeframe.directional_bias,
                             "Highest confluence candidate consistent with timeframe policy.")
