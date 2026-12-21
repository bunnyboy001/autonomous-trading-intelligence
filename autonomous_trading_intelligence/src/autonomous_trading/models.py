"""Typed domain objects shared by strategy and risk modules."""

from dataclasses import dataclass
from enum import Enum


class Side(str, Enum):
    LONG = "long"
    SHORT = "short"


@dataclass(frozen=True)
class TradeIdea:
    symbol: str
    side: Side
    entry: float
    stop: float
    target: float
    score: float
    rationale: str = ""


@dataclass(frozen=True)
class RiskDecision:
    approved: bool
    quantity: float
    risk_amount: float
    reason: str
