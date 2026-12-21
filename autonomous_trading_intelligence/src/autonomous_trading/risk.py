"""Pre-trade risk checks. No broker or order-submission functionality exists here."""

from dataclasses import dataclass
from math import isfinite
from .config import RiskConfig
from .models import Side, TradeIdea, RiskDecision


@dataclass(frozen=True)
class PortfolioSnapshot:
    equity: float
    start_of_day_equity: float
    realized_pnl_today: float
    open_risk_amount: float
    open_positions: int


def _valid_positive(value: float) -> bool:
    return isfinite(value) and value > 0


def assess_trade(
    idea: TradeIdea,
    portfolio: PortfolioSnapshot,
    config: RiskConfig,
    point_value: float = 1.0,
) -> RiskDecision:
    """Return a sizing decision; quantity is in instrument units.

    point_value is the cash P/L for a 1.0 price move per one unit.
    Contract-specific values must be supplied by a verified market adapter.
    """
    values = (idea.entry, idea.stop, idea.target, portfolio.equity,
              portfolio.start_of_day_equity, point_value)
    if not all(_valid_positive(v) for v in values):
        return RiskDecision(False, 0.0, 0.0, "Invalid or non-positive price/equity/point value.")

    if not isfinite(idea.score) or not 0 <= idea.score <= 1:
        return RiskDecision(False, 0.0, 0.0, "Signal score must be between 0 and 1.")

    if portfolio.open_positions >= config.max_positions:
        return RiskDecision(False, 0.0, 0.0, "Maximum open positions reached.")

    if portfolio.realized_pnl_today <= -(config.max_daily_loss * portfolio.start_of_day_equity) + 1e-9:
        return RiskDecision(False, 0.0, 0.0, "Daily loss limit reached.")

    if idea.side is Side.LONG:
        if not idea.stop < idea.entry < idea.target:
            return RiskDecision(False, 0.0, 0.0, "Long trade requires stop < entry < target.")
    elif idea.side is Side.SHORT:
        if not idea.target < idea.entry < idea.stop:
            return RiskDecision(False, 0.0, 0.0, "Short trade requires target < entry < stop.")
    else:
        return RiskDecision(False, 0.0, 0.0, "Unsupported trade side.")

    stop_distance = abs(idea.entry - idea.stop)
    reward_distance = abs(idea.target - idea.entry)
    reward_risk = reward_distance / stop_distance
    if reward_risk < config.minimum_reward_risk:
        return RiskDecision(False, 0.0, 0.0, "Reward-to-risk is below configured minimum.")

    risk_budget = portfolio.equity * config.risk_per_trade
    remaining_portfolio_risk = (
        portfolio.equity * config.max_open_risk - portfolio.open_risk_amount
    )
    if remaining_portfolio_risk <= 0:
        return RiskDecision(False, 0.0, 0.0, "Portfolio open-risk budget exhausted.")

    allowed_risk = min(risk_budget, remaining_portfolio_risk)
    quantity = allowed_risk / (stop_distance * point_value)
    if not isfinite(quantity) or quantity <= 0:
        return RiskDecision(False, 0.0, 0.0, "Calculated quantity is invalid.")

    actual_risk = quantity * stop_distance * point_value
    return RiskDecision(True, quantity, actual_risk, "Risk checks passed; paper evaluation only.")
