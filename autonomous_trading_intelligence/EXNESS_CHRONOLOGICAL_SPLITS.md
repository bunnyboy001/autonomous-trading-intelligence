# Chronological Exness dataset partitions

`split_exness_quotes_chronologically` creates non-overlapping training,
validation and untouched holdout slices from one ordered Exness quote-candle
series. The default proportions are 60%, 20% and 20%; the remainder after the
first two fractions is assigned to holdout.

Example:

```python
from autonomous_trading.exness_chronological_splits import (
    split_exness_quotes_chronologically,
)

splits = split_exness_quotes_chronologically(
    quote_candles,
    training_fraction=0.60,
    validation_fraction=0.20,
    minimum_candles_per_partition=60,
)
print(splits.counts)
```

Rules:
- Input must be strictly chronological, unique, timezone-aware and one interval.
- No shuffling or overlap is permitted.
- Each partition must meet the configured minimum size.
- The holdout slice must remain untouched until strategy and assumptions are
  frozen after development/validation.

Important: these are dataset partitions, not a complete walk-forward test.
Each slice is standalone. The current quote backtester builds indicators only
from the candles passed to it, so partition-specific warm-up history and
trade-start boundaries need to be handled explicitly by the next validation
runner. Do not compare standalone results as if this issue were solved.
