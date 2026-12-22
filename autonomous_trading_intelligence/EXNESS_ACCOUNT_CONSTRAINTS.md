# Exness account constraints for XAUUSD research

`ExnessAccountConstraints` holds caller-verified account and instrument
settings. It has no assumed broker defaults.

It supports:
- Rounding calculated volume down to the verified minimum, step and maximum.
- Estimating required margin from price, contract size, lots and the supplied
  effective maximum leverage.
- Counting configured rollover-boundary crossings in a named IANA timezone,
  with a configurable triple-swap weekday and multiplier.

The XAUUSD quote backtest now requires this object. If the rounded volume is
below the minimum, no position is opened. If estimated margin exceeds current
simulated equity, the trade is rejected. This is a simple margin gate, not a
full broker margin model; tiered leverage, hedged margin, stop-out levels,
currency conversion and changing margin schedules are not modelled.

Rollover calculation uses the supplied timezone and local HH:MM boundary.
The triple-swap weekday means the weekday of the rollover boundary itself.
Verify this interpretation against the actual Exness contract specification
and rollover calendar before using results. DST transitions are handled by
the IANA timezone database. Swap amounts remain inputs from the execution
specification and are not fetched automatically.

All test values are synthetic. Do not use them as actual Exness settings.
