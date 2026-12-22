"""Unified causal strategy research pipeline for completed OHLCV candles.

This module connects features, structure, regime policy, confluence and
multi-timeframe checks. It creates research decisions only; it never places
orders or claims that heuristic scores are probabilities.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import Mapping, Sequence

from .adaptive_selection import select_adaptive_candidate
from .confluence import ScoredSignal, score_signal
from .features import FeatureRow, build_features
from .intelligence import MultiTimeframeSnapshot, StructureSnapshot, align_timeframes, analyze_structure
from .market_data import Candle
from .regime import Regime, classify_regime
from .strategy_policy import eligible_strategies_for_regime
from .strategies import evaluate_strategies


@dataclass(frozen=True)
class ResearchFrame:
    timestamp: datetime
    regime: Regime
    structure: StructureSnapshot
    timeframe: MultiTimeframeSnapshot
    candidates: tuple[ScoredSignal, ...]
    selected: ScoredSignal | None
    status: str
    reason: str


@dataclass(frozen=True)
class ResearchRun:
    primary_timeframe: str
    frames: tuple[ResearchFrame, ...]
    rows_processed: int
    selected_count: int
    blocked_count: int


def _validate_series(name: str, candles: Sequence[Candle]) -> None:
    previous = None
    for candle in candles:
        if candle.timestamp.tzinfo is None:
            raise ValueError(f"{name} contains a naive candle timestamp")
        if previous is not None and candle.timestamp <= previous:
            raise ValueError(f"{name} candles must be strictly chronological and unique")
        previous = candle.timestamp


def _latest_snapshot(
    snapshots: Sequence[MultiTimeframeSnapshot], timestamp: datetime
) -> MultiTimeframeSnapshot | None:
    # The alignment output is chronological. Never select a snapshot after this bar.
    latest = None
    for snapshot in snapshots:
        if snapshot.timestamp <= timestamp:
            latest = snapshot
        else:
            break
    return latest


def run_research_pipeline(
    candles_by_timeframe: Mapping[str, Sequence[Candle]],
    *,
    primary_timeframe: str,
    minimum_confluence_score: float = 0.65,
    minimum_adaptive_score: float = 0.65,
    feature_options: Mapping[str, int] | None = None,
    structure_lookback: int = 20,
) -> ResearchRun:
    """Run a causal research pass on caller-supplied completed candle series.

    All timestamps are expected to identify completed bars, not bar-open times
    for bars that are still forming. Higher-timeframe data must be complete-only.
    This function cannot independently verify feed finality or resampling provenance.
    """
    if primary_timeframe not in candles_by_timeframe:
        raise ValueError("primary_timeframe must exist in candles_by_timeframe")
    if not isfinite(minimum_confluence_score) or not 0 <= minimum_confluence_score <= 1:
        raise ValueError("minimum_confluence_score must be between 0 and 1")
    if not isfinite(minimum_adaptive_score) or not 0 <= minimum_adaptive_score <= 1:
        raise ValueError("minimum_adaptive_score must be between 0 and 1")
    if not isinstance(structure_lookback, int) or structure_lookback < 2:
        raise ValueError("structure_lookback must be an integer of at least 2")

    series = {name: tuple(rows) for name, rows in candles_by_timeframe.items()}
    for name, rows in series.items():
        _validate_series(name, rows)
    primary = series[primary_timeframe]
    if not primary:
        raise ValueError("primary timeframe has no candles")

    feature_rows: list[FeatureRow] = build_features(primary, **dict(feature_options or {}))
    structures = analyze_structure(primary, lookback=structure_lookback)
    mtf_rows = align_timeframes(series, lookback=structure_lookback)
    frames: list[ResearchFrame] = []

    for row, structure in zip(feature_rows, structures):
        regime = classify_regime(row)
        timeframe = _latest_snapshot(mtf_rows, row.candle.timestamp)
        if timeframe is None:
            frames.append(ResearchFrame(
                row.candle.timestamp, regime, structure,
                MultiTimeframeSnapshot(row.candle.timestamp, {}, "insufficient_data", "neutral"),
                (), None, "insufficient_data", "No multi-timeframe snapshot exists at this timestamp."
            ))
            continue

        allowed = set(eligible_strategies_for_regime(regime.label))
        if not allowed:
            frames.append(ResearchFrame(
                row.candle.timestamp, regime, structure, timeframe, (), None,
                "regime_blocked", f"No strategy is eligible in regime {regime.label}."
            ))
            continue

        scored = []
        for signal in evaluate_strategies(row):
            if signal.strategy not in allowed:
                continue
            candidate = score_signal(signal, structure, minimum_score=minimum_confluence_score)
            if candidate is not None:
                scored.append(candidate)
        scored.sort(key=lambda item: item.confluence_score, reverse=True)
        if not scored:
            frames.append(ResearchFrame(
                row.candle.timestamp, regime, structure, timeframe, (), None,
                "no_candidate", "No regime-eligible strategy passed confluence scoring."
            ))
            continue

        directional = [item for item in scored if item.signal.strategy in {"trend_breakout"}]
        if directional:
            selection = select_adaptive_candidate(
                directional, timeframe, minimum_score=minimum_adaptive_score,
                require_aligned_timeframes=True,
            )
            selected = selection.selected
            status, reason = selection.status, selection.reason
        else:
            # Countertrend/range setups must not be forced into a bullish/bearish
            # selector. They are blocked only when MTF data are missing or opposed.
            if timeframe.alignment in {"insufficient_data", "conflicted"}:
                selected = None
                status = "blocked_timeframe"
                reason = "Countertrend/range setup blocked by insufficient or conflicting timeframe context."
            else:
                selected = next(
                    (item for item in scored if item.confluence_score >= minimum_adaptive_score),
                    None,
                )
                status = "selected" if selected else "no_candidate"
                reason = ("Best regime-eligible countertrend/range candidate passed thresholds."
                          if selected else "No countertrend/range candidate met adaptive threshold.")

        frames.append(ResearchFrame(
            row.candle.timestamp, regime, structure, timeframe, tuple(scored),
            selected, status, reason
        ))

    selected_count = sum(frame.selected is not None for frame in frames)
    return ResearchRun(
        primary_timeframe, tuple(frames), len(frames), selected_count,
        len(frames) - selected_count,
    )
