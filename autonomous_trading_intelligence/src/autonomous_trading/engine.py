"""Integrated risk-gated paper engine with instrument and portfolio controls."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Mapping, Sequence
from math import isfinite

from .config import RiskConfig
from .models import Side, TradeIdea, RiskDecision
from .risk import PortfolioSnapshot, assess_trade
from .paper_execution import OrderStatus, PaperBroker, PaperOrder
from .trade_store import TradeStore
from .portfolio_risk import (
    InstrumentSpec, size_position, DrawdownGuard, CorrelationResult,
    correlation_matrix, assess_correlated_exposure,
)


@dataclass(frozen=True)
class EngineEvent:
    accepted: bool
    message: str
    order: PaperOrder | None = None
    risk_decision: RiskDecision | None = None


@dataclass(frozen=True)
class EngineSnapshot:
    equity: float
    start_of_day_equity: float
    realized_pnl_today: float
    open_positions: int
    open_risk_amount: float
    daily_loss_limit_reached: bool
    drawdown_locked: bool = False
    paper_only: bool = True
    marked_equity: float = 0.0
    unrealized_pnl: float = 0.0
    mark_data_stale: bool = False
    peak_equity: float = 0.0
    drawdown_fraction: float = 0.0
    daily_baseline_unavailable: bool = False


class PaperTradingEngine:
    """Paper engine; missing instrument specs fail closed before opening a position."""

    def __init__(
        self,
        broker: PaperBroker,
        store: TradeStore,
        risk_config: RiskConfig = RiskConfig(),
        instrument_specs: Mapping[str, InstrumentSpec] | None = None,
        maximum_drawdown_fraction: float = 0.10,
        correlation_threshold: float = 0.80,
        maximum_mark_age_seconds: float = 300.0,
    ):
        self.broker = broker
        self.store = store
        self.risk_config = risk_config
        self.instrument_specs = dict(instrument_specs or {})
        self.drawdown_guard = DrawdownGuard(maximum_drawdown_fraction)
        if not 0 < correlation_threshold <= 1:
            raise ValueError("correlation_threshold must be in (0, 1]")
        if not isfinite(maximum_mark_age_seconds) or maximum_mark_age_seconds <= 0:
            raise ValueError("maximum_mark_age_seconds must be positive and finite")
        self.maximum_mark_age_seconds = maximum_mark_age_seconds
        self._marks: dict[str, tuple[float, datetime]] = {}
        self.correlation_threshold = correlation_threshold
        self._correlation: CorrelationResult | None = None
        self._day = datetime.now(timezone.utc).date()
        self._start_of_day_equity = broker.equity
        self._realized_pnl_today = 0.0
        self._daily_loss_locked = False
        self._daily_baseline_unavailable = False
        self._restore_persisted_state()
        self.persist_runtime_state()

    def _configuration(self) -> dict:
        def specification(spec: InstrumentSpec) -> dict:
            values = asdict(spec)
            if values["minimum_notional"] == 0:
                del values["minimum_notional"]
            return values

        return {
            "risk": asdict(self.risk_config),
            "instrument_specs": {
                symbol: specification(spec)
                for symbol, spec in sorted(self.instrument_specs.items())
            },
            "maximum_drawdown_fraction": self.drawdown_guard.maximum_drawdown_fraction,
            "correlation_threshold": self.correlation_threshold,
            "maximum_mark_age_seconds": self.maximum_mark_age_seconds,
        }

    def _runtime_state(self) -> dict:
        return {
            "version": 1,
            "configuration": self._configuration(),
            "starting_equity": self.broker.starting_equity,
            "equity": self.broker.equity,
            "day": self._day.isoformat(),
            "start_of_day_equity": self._start_of_day_equity,
            "realized_pnl_today": self._realized_pnl_today,
            "daily_loss_locked": self._daily_loss_locked,
            "daily_baseline_unavailable": self._daily_baseline_unavailable,
            "drawdown_peak_equity": self.drawdown_guard.peak_equity,
            "drawdown_locked": self.drawdown_guard.locked,
            "marks": {
                symbol: {"price": price, "timestamp": timestamp.isoformat()}
                for symbol, (price, timestamp) in sorted(self._marks.items())
            },
            "marks_trusted_after_restart": False,
        }

    def _restore_persisted_state(self) -> None:
        state = self.store.load_runtime_state()
        rows = self.store.list_orders()
        if state is None:
            if self.store.has_runtime_history():
                raise RuntimeError(
                    "Paper execution history has no recoverable engine snapshot; refusing restart."
                )
            return
        if state.get("configuration") != self._configuration():
            raise RuntimeError("Paper runtime configuration differs from persisted state.")
        if state.get("starting_equity") != self.broker.starting_equity:
            raise RuntimeError("Starting equity differs from persisted paper account.")
        try:
            orders = tuple(
                PaperOrder(
                    order_id=row["order_id"], symbol=row["symbol"],
                    side=Side(row["side"]), status=OrderStatus(row["status"]),
                    quantity=row["quantity"], entry_price=row["entry_price"],
                    stop_price=row["stop_price"], target_price=row["target_price"],
                    opened_at=row["opened_at"], closed_at=row["closed_at"],
                    exit_price=row["exit_price"], gross_pnl=row["gross_pnl"],
                    fees=row["fees"], net_pnl=row["net_pnl"],
                    exit_reason=row["exit_reason"], point_value=row["point_value"],
                    fee_rate=row["fee_rate"], slippage_rate=row["slippage_rate"],
                    strategy=row["strategy"], signal_key=row["signal_key"],
                )
                for row in rows
            )
            self.broker.restore_orders(orders)
            saved_equity = float(state["equity"])
            if not isfinite(saved_equity) or abs(saved_equity - self.broker.equity) > 1e-7:
                raise RuntimeError("Paper equity does not reconcile with the order ledger.")
            self._day = datetime.fromisoformat(state["day"]).date()
            self._start_of_day_equity = float(state["start_of_day_equity"])
            self._realized_pnl_today = float(state["realized_pnl_today"])
            self._daily_loss_locked = bool(state["daily_loss_locked"])
            self._daily_baseline_unavailable = bool(state["daily_baseline_unavailable"])
            self.drawdown_guard.peak_equity = state["drawdown_peak_equity"]
            self.drawdown_guard.locked = bool(state["drawdown_locked"])
            if (not isfinite(self._start_of_day_equity) or self._start_of_day_equity <= 0
                    or not isfinite(self._realized_pnl_today)
                    or (self.drawdown_guard.peak_equity is not None
                        and (not isfinite(self.drawdown_guard.peak_equity)
                             or self.drawdown_guard.peak_equity <= 0))):
                raise RuntimeError("Persisted paper risk state contains invalid equity.")
            realized_from_ledger = 0.0
            for order in orders:
                if order.status is not OrderStatus.CLOSED:
                    continue
                closed_at = datetime.fromisoformat(order.closed_at)
                if closed_at.tzinfo is None:
                    raise RuntimeError("Persisted closed order has a naive close timestamp.")
                if closed_at.astimezone(timezone.utc).date() == self._day:
                    realized_from_ledger += order.net_pnl
            if abs(realized_from_ledger - self._realized_pnl_today) > 1e-7:
                raise RuntimeError("Daily realized P&L does not reconcile with the paper order ledger.")
            self._marks = {}
            self._roll_day_if_needed()
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("Persisted paper state is incomplete or invalid.") from exc

    def persist_runtime_state(
        self,
        *,
        cursor: tuple[str, str, str] | None = None,
        decision: dict | None = None,
    ) -> None:
        self.store.persist_runtime(
            self.broker.orders, self._runtime_state(), cursor=cursor, decision=decision
        )

    def set_correlation_prices(self, closes: Mapping[str, Sequence[float]]) -> CorrelationResult:
        """Set aligned completed close histories; caller is responsible for timestamp alignment."""
        self._correlation = correlation_matrix(closes)
        return self._correlation

    def _roll_day_if_needed(self, timestamp: datetime | None = None) -> None:
        now = timestamp or datetime.now(timezone.utc)
        if now.tzinfo is None:
            raise ValueError("Engine timestamps must be timezone-aware")
        day = now.astimezone(timezone.utc).date()
        if day > self._day:
            self._day = day
            self._start_of_day_equity = self.broker.equity
            self._realized_pnl_today = 0.0
            self._daily_loss_locked = False
            # There is no trustworthy midnight mark for carried positions.
            self._daily_baseline_unavailable = bool(self.broker.open_orders)
            self.persist_runtime_state()

    def refresh_utc_day(self, timestamp: datetime) -> None:
        """Apply a UTC day boundary even when no new candle decision is processed."""
        self._roll_day_if_needed(timestamp)

    def _order_stop_risk(self, order: PaperOrder) -> float:
        spec = self.instrument_specs.get(order.symbol)
        if spec is None:
            return float("inf")
        stop_risk = abs(order.entry_price - order.stop_price) * order.quantity * spec.point_value
        estimated_costs = (
            (order.entry_price + order.stop_price) * order.quantity * spec.point_value
            * (spec.fee_rate + spec.slippage_rate)
        )
        return stop_risk + estimated_costs

    def _open_risk(self) -> float:
        return sum(self._order_stop_risk(order) for order in self.broker.open_orders)

    def _mark_state(self, now: datetime | None = None) -> tuple[float, float, bool]:
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            raise ValueError("Mark timestamps must be timezone-aware")
        unrealized = 0.0
        stale = False
        for order in self.broker.open_orders:
            mark = self._marks.get(order.symbol)
            if mark is None:
                stale = True
                continue
            price, observed_at = mark
            age = (now.astimezone(timezone.utc) - observed_at.astimezone(timezone.utc)).total_seconds()
            if age < -1 or age > self.maximum_mark_age_seconds:
                stale = True
            spec = self.instrument_specs.get(order.symbol)
            if spec is None:
                stale = True
                continue
            direction = 1.0 if order.side.value == "long" else -1.0
            gross = (price - order.entry_price) * direction * order.quantity * spec.point_value
            estimated_exit_cost = price * order.quantity * spec.point_value * (spec.fee_rate + spec.slippage_rate)
            unrealized += gross - estimated_exit_cost
        return self.broker.equity + unrealized, unrealized, stale

    def snapshot(self) -> EngineSnapshot:
        marked_equity, unrealized, stale = self._mark_state()
        previous_drawdown_lock = self.drawdown_guard.locked
        previous_daily_lock = self._daily_loss_locked
        # Do not update the peak with incomplete marks: that could hide drawdown.
        if not stale:
            self.drawdown_guard.update(marked_equity)
        peak = self.drawdown_guard.peak_equity or self.broker.equity
        drawdown = max(0.0, (peak - marked_equity) / peak) if peak > 0 else 1.0
        loss_limit = self.risk_config.max_daily_loss * self._start_of_day_equity
        if (self._realized_pnl_today <= -loss_limit + 1e-9
                or (not stale and marked_equity <= self._start_of_day_equity - loss_limit + 1e-9)):
            self._daily_loss_locked = True
        if self.drawdown_guard.locked != previous_drawdown_lock or self._daily_loss_locked != previous_daily_lock:
            self.persist_runtime_state()
        return EngineSnapshot(
            equity=self.broker.equity,
            start_of_day_equity=self._start_of_day_equity,
            realized_pnl_today=self._realized_pnl_today,
            open_positions=len(self.broker.open_orders),
            open_risk_amount=self._open_risk(),
            daily_loss_limit_reached=self._daily_loss_locked or self._daily_baseline_unavailable,
            drawdown_locked=self.drawdown_guard.locked,
            marked_equity=marked_equity,
            unrealized_pnl=unrealized,
            mark_data_stale=stale,
            peak_equity=peak,
            drawdown_fraction=drawdown,
            daily_baseline_unavailable=self._daily_baseline_unavailable,
        )

    def consider(
        self, idea: TradeIdea, *, strategy: str = "unknown",
        signal_key: str | None = None,
    ) -> EngineEvent:
        self._roll_day_if_needed()
        if signal_key is not None and self.store.get_order_by_signal_key(signal_key):
            denied = RiskDecision(False, 0.0, 0.0, "Duplicate signal key; no paper order created.")
            return EngineEvent(False, denied.reason, risk_decision=denied)
        snapshot = self.snapshot()
        if snapshot.mark_data_stale:
            denied = RiskDecision(False, 0.0, 0.0, "Open-position mark data is missing or stale; new trade rejected.")
            return EngineEvent(False, denied.reason, risk_decision=denied)
        if snapshot.drawdown_locked:
            denied = RiskDecision(False, 0.0, 0.0, "Portfolio drawdown circuit breaker is locked.")
            return EngineEvent(False, denied.reason, risk_decision=denied)
        if snapshot.daily_loss_limit_reached:
            denied = RiskDecision(False, 0.0, 0.0, "Daily loss limit reached or daily equity baseline unavailable.")
            return EngineEvent(False, denied.reason, risk_decision=denied)

        spec = self.instrument_specs.get(idea.symbol)
        if spec is None:
            denied = RiskDecision(False, 0.0, 0.0,
                                  "Missing verified instrument specification; trade rejected.")
            return EngineEvent(False, denied.reason, risk_decision=denied)

        portfolio = PortfolioSnapshot(
            equity=min(snapshot.equity, snapshot.marked_equity),
            start_of_day_equity=snapshot.start_of_day_equity,
            realized_pnl_today=snapshot.realized_pnl_today,
            open_risk_amount=snapshot.open_risk_amount,
            open_positions=snapshot.open_positions,
        )
        base_decision = assess_trade(idea, portfolio, self.risk_config, spec.point_value)
        if not base_decision.approved:
            return EngineEvent(False, base_decision.reason, risk_decision=base_decision)

        sized = size_position(
            equity=min(snapshot.equity, snapshot.marked_equity),
            risk_fraction=self.risk_config.risk_per_trade,
            entry=idea.entry, stop=idea.stop, spec=spec,
        )
        if not sized.approved:
            denied = RiskDecision(False, 0.0, 0.0, sized.reason)
            return EngineEvent(False, sized.reason, risk_decision=denied)

        proposed_risk = snapshot.open_risk_amount + sized.estimated_total_loss_at_stop
        total_limit = min(snapshot.equity, snapshot.marked_equity) * self.risk_config.max_open_risk
        if proposed_risk > total_limit + 1e-8:
            denied = RiskDecision(False, 0.0, 0.0, "Total portfolio risk including estimated costs exceeded.")
            return EngineEvent(False, denied.reason, risk_decision=denied)

        if self._correlation is not None:
            risks = {}
            for order in self.broker.open_orders:
                old_spec = self.instrument_specs.get(order.symbol)
                if old_spec is None:
                    denied = RiskDecision(False, 0.0, 0.0, "Open position has missing instrument metadata.")
                    return EngineEvent(False, denied.reason, risk_decision=denied)
                risks[order.symbol] = risks.get(order.symbol, 0.0) + self._order_stop_risk(order)
            risks[idea.symbol] = risks.get(idea.symbol, 0.0) + sized.estimated_total_loss_at_stop
            if not set(risks).issubset(set(self._correlation.symbols)):
                denied = RiskDecision(
                    False, 0.0, 0.0,
                    "Correlation history is missing for an open or proposed instrument."
                )
                return EngineEvent(False, denied.reason, risk_decision=denied)
            exposure = assess_correlated_exposure(
                risks, self._correlation,
                maximum_total_risk=total_limit,
                maximum_correlated_cluster_risk=total_limit,
                correlation_threshold=self.correlation_threshold,
            )
            if not exposure.approved:
                denied = RiskDecision(False, 0.0, 0.0, exposure.reason)
                return EngineEvent(False, denied.reason, risk_decision=denied)

        order = self.broker.open_position(
            idea, sized.quantity, point_value=spec.point_value,
            fee_rate=spec.fee_rate, slippage_rate=spec.slippage_rate,
            strategy=strategy, signal_key=signal_key,
        )
        self._marks[idea.symbol] = (order.entry_price, datetime.now(timezone.utc))
        self.persist_runtime_state()
        final_decision = RiskDecision(
            True, sized.quantity, sized.estimated_total_loss_at_stop,
            "Instrument-step sizing, estimated costs and portfolio risk checks passed; paper only."
        )
        return EngineEvent(True, "Paper position opened after integrated risk checks.", order, final_decision)

    def update_mark(self, symbol: str, price: float, timestamp: datetime | None = None) -> None:
        """Update a mark without processing the same OHLC bar a second time."""
        observed_at = timestamp or datetime.now(timezone.utc)
        if observed_at.tzinfo is None:
            raise ValueError("Mark timestamps must be timezone-aware")
        if not isfinite(price) or price <= 0:
            raise ValueError("Mark price must be positive and finite")
        self._marks[symbol] = (price, observed_at.astimezone(timezone.utc))
        marked_equity, _, stale = self._mark_state(observed_at)
        if not stale:
            self.drawdown_guard.update(marked_equity)
            loss_limit = self.risk_config.max_daily_loss * self._start_of_day_equity
            if marked_equity <= self._start_of_day_equity - loss_limit + 1e-9:
                self._daily_loss_locked = True
        self.persist_runtime_state()

    def invalidate_mark(self, symbol: str) -> None:
        """Immediately fail closed on missing current market data."""
        if self._marks.pop(symbol, None) is not None:
            self.persist_runtime_state()

    def on_bar(
        self, symbol: str, high: float, low: float, close: float,
        timestamp: datetime | None = None, open_price: float | None = None,
    ) -> tuple[PaperOrder, ...]:
        self._roll_day_if_needed(timestamp)
        observed_at = timestamp or datetime.now(timezone.utc)
        if observed_at.tzinfo is None:
            raise ValueError("Engine timestamps must be timezone-aware")
        open_price = close if open_price is None else open_price
        if not all(isfinite(x) and x > 0 for x in (high, low, close, open_price)) or high < low or not low <= open_price <= high:
            raise ValueError("Invalid OHLC bar")
        self._marks[symbol] = (close, observed_at.astimezone(timezone.utc))
        closed = self.broker.process_bar(
            symbol, high, low, close, open_price=open_price,
            bar_timestamp=observed_at.astimezone(timezone.utc),
        )
        for order in closed:
            self._realized_pnl_today += order.net_pnl
        marked_equity, _, stale = self._mark_state(observed_at)
        if not stale:
            self.drawdown_guard.update(marked_equity)
            loss_limit = self.risk_config.max_daily_loss * self._start_of_day_equity
            if marked_equity <= self._start_of_day_equity - loss_limit + 1e-9:
                self._daily_loss_locked = True
        self.persist_runtime_state()
        return closed
