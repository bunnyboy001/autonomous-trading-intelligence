"""Leakage-resistant chronological partitions for Exness quote research."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Sequence

from .exness_quote_candles import ExnessQuoteCandle


@dataclass(frozen=True)
class ExnessChronologicalSplits:
    training: tuple[ExnessQuoteCandle, ...]
    validation: tuple[ExnessQuoteCandle, ...]
    holdout: tuple[ExnessQuoteCandle, ...]
    training_end: str
    validation_end: str
    holdout_end: str

    @property
    def counts(self) -> dict[str, int]:
        return {
            "training": len(self.training),
            "validation": len(self.validation),
            "holdout": len(self.holdout),
        }


def split_exness_quotes_chronologically(
    candles: Sequence[ExnessQuoteCandle],
    *,
    training_fraction: float = 0.60,
    validation_fraction: float = 0.20,
    minimum_candles_per_partition: int = 60,
) -> ExnessChronologicalSplits:
    """Split ordered quote candles into non-overlapping train/validation/holdout.

    The remaining fraction is assigned to holdout. No shuffle is performed.
    Each partition is a standalone slice; callers must not tune parameters on
    holdout data. This function does not itself run a backtest or add warm-up
    history across partition boundaries.
    """
    if not isfinite(training_fraction) or not isfinite(validation_fraction):
        raise ValueError("Split fractions must be finite")
    if training_fraction <= 0 or validation_fraction <= 0:
        raise ValueError("Training and validation fractions must be positive")
    if training_fraction + validation_fraction >= 1:
        raise ValueError("Training and validation fractions must leave holdout data")
    if (not isinstance(minimum_candles_per_partition, int)
            or minimum_candles_per_partition < 1):
        raise ValueError("minimum_candles_per_partition must be a positive integer")
    rows = tuple(candles)
    if any(a.timestamp >= b.timestamp for a, b in zip(rows, rows[1:])):
        raise ValueError("Quote candles must be strictly chronological and unique")
    if any(c.timestamp.tzinfo is None or c.timestamp.utcoffset() is None for c in rows):
        raise ValueError("Quote candle timestamps must be timezone-aware")
    if rows and any(c.interval != rows[0].interval for c in rows):
        raise ValueError("All quote candles must use one interval")

    n = len(rows)
    train_end = int(n * training_fraction)
    validation_end = train_end + int(n * validation_fraction)
    counts = (train_end, validation_end - train_end, n - validation_end)
    if min(counts) < minimum_candles_per_partition:
        raise ValueError(
            "Insufficient history for requested split: "
            f"partition counts are {counts}, minimum is {minimum_candles_per_partition}"
        )
    training = rows[:train_end]
    validation = rows[train_end:validation_end]
    holdout = rows[validation_end:]
    return ExnessChronologicalSplits(
        training, validation, holdout,
        training[-1].timestamp.isoformat(),
        validation[-1].timestamp.isoformat(),
        holdout[-1].timestamp.isoformat(),
    )
