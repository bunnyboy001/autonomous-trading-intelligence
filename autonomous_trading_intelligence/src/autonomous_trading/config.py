"""Central configuration. Defaults are conservative research assumptions."""

from dataclasses import dataclass


@dataclass(frozen=True)
class RiskConfig:
    starting_equity: float = 10_000.0
    risk_per_trade: float = 0.0025       # 0.25% of equity
    max_daily_loss: float = 0.01         # 1.00% of start-of-day equity
    max_open_risk: float = 0.005         # 0.50% of current equity
    max_positions: int = 3
    minimum_reward_risk: float = 2.0


@dataclass(frozen=True)
class EngineConfig:
    paper_only: bool = True
    live_execution_enabled: bool = False
    markets: tuple[str, ...] = (
        "BTC", "ETH", "SOL", "xyz:GOLD", "xyz:SP500"
    )
    timeframes: tuple[str, ...] = ("15m", "1h", "4h")
    risk: RiskConfig = RiskConfig()


DEFAULT_CONFIG = EngineConfig()
