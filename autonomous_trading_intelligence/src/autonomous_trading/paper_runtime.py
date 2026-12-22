"""Event-driven, paper-only orchestration using completed candles and live ticker snapshots.

Signals use only the newest completed candle. Paper entries use a subsequent
public ticker snapshot, never a retroactively assumed candle open. The broker
skips the partial entry candle because OHLC cannot reveal intrabar sequencing.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from typing import Iterable, Mapping

from .decision import make_decision
from .engine import EngineEvent, PaperTradingEngine
from .features import build_features
from .live_feed import CandleStore, LiveCandleCollector, FeedCycle, INTERVAL_SECONDS
from .market_data import Candle
from .models import TradeIdea
from .portfolio_risk import InstrumentSpec
from .paper_execution import PaperBroker
from .trade_store import TradeStore
from .reporting import build_daily_paper_report


@dataclass(frozen=True)
class RuntimeSymbolResult:
    symbol: str
    candle_timestamp: str | None
    decision: str
    regime: str | None = None
    event: EngineEvent | None = None
    closed_orders: tuple[int, ...] = ()


@dataclass(frozen=True)
class RuntimeCycle:
    feed: tuple[FeedCycle, ...]
    symbols: tuple[RuntimeSymbolResult, ...]
    paper_equity: float
    open_positions: int
    marked_equity: float
    drawdown_fraction: float
    daily_report: dict
    paper_only: bool = True


class PaperMarketRuntime:
    """Connect public candle collection to strategy decisions and paper execution."""

    def __init__(
        self,
        collector: LiveCandleCollector,
        candle_store: CandleStore,
        engine: PaperTradingEngine,
        symbols: Iterable[str],
        interval: str = "1m",
        history_limit: int = 500,
        minimum_history: int = 80,
        spot_long_only: bool = True,
        owns_lock: bool = False,
    ):
        self.collector = collector
        self.candle_store = candle_store
        self.engine = engine
        self.symbols = tuple(dict.fromkeys(s.upper().strip() for s in symbols if s.strip()))
        if not self.symbols:
            raise ValueError("At least one symbol is required")
        if history_limit < minimum_history or minimum_history < 40:
            raise ValueError("history_limit must be >= minimum_history and minimum_history >= 40")
        self.interval = interval
        self.history_limit = history_limit
        self.minimum_history = minimum_history
        self.spot_long_only = spot_long_only
        self.owns_lock = owns_lock
        self._last_processed: dict[str, datetime] = {
            symbol: cursor.astimezone(timezone.utc)
            for symbol in self.symbols
            if (cursor := self.candle_store.get_runtime_cursor(symbol, self.interval)) is not None
        }
        self.trade_store = self.engine.store

    def close(self) -> None:
        """Release the single-process runtime lock after a clean shutdown."""
        if self.owns_lock:
            self.trade_store.release_runtime_lock()
            self.owns_lock = False

    def _current_price(self, symbol: str) -> float:
        provider = self.collector.provider
        fetcher = getattr(provider, "fetch_last_price", None)
        if not callable(fetcher):
            raise RuntimeError("Provider does not supply a live ticker price")
        price = float(fetcher(symbol))
        if not isfinite(price) or price <= 0:
            raise ValueError("Live ticker price must be positive and finite")
        return price

    @staticmethod
    def _round_price(price: float, tick_size: float, upward: bool) -> float:
        from math import ceil, floor
        units = price / tick_size
        return (ceil(units - 1e-12) if upward else floor(units + 1e-12)) * tick_size

    def run_once(self) -> RuntimeCycle:
        prepare = getattr(self.collector, "prepare", None)
        if callable(prepare):
            prepare(self)
        feed = self.collector.collect_once(self.symbols, self.interval, limit=min(self.history_limit, 1000))
        by_symbol = {item.symbol: item for item in feed}
        results: list[RuntimeSymbolResult] = []
        all_feeds_healthy = all(
            symbol in by_symbol and by_symbol[symbol].healthy for symbol in self.symbols
        )
        histories = {
            symbol: self.candle_store.load(symbol, self.interval, self.history_limit)
            for symbol in self.symbols
            if symbol in by_symbol and by_symbol[symbol].healthy
        }
        all_symbols_ready = all_feeds_healthy
        for symbol in self.symbols:
            candles = histories.get(symbol, ())
            previous = self._last_processed.get(symbol)
            if len(candles) < self.minimum_history or previous is None:
                all_symbols_ready = False
            else:
                latest = candles[-1].timestamp.astimezone(timezone.utc)
                advance = (latest - previous).total_seconds()
                if advance not in (0, INTERVAL_SECONDS[self.interval]):
                    all_symbols_ready = False
                elif advance and self.trade_store.get_decision(
                    f"{symbol}|{self.interval}|{latest.isoformat()}"
                ) is not None:
                    all_symbols_ready = False
        mark_errors: dict[str, str] = {}
        for symbol in {order.symbol for order in self.engine.broker.open_orders}:
            status = by_symbol.get(symbol)
            if status is None or not status.healthy:
                self.engine.invalidate_mark(symbol)
                mark_errors[symbol] = "feed_unhealthy"
                continue
            try:
                price = self._current_price(symbol)
            except (OSError, ValueError, TypeError, RuntimeError) as exc:
                self.engine.invalidate_mark(symbol)
                mark_errors[symbol] = f"{type(exc).__name__}: {exc}"
            else:
                self.engine.update_mark(symbol, price, self.collector.clock())

        for symbol in self.symbols:
            status = by_symbol.get(symbol)
            if status is None or not status.healthy:
                results.append(RuntimeSymbolResult(
                    symbol, status.latest_candle_utc if status else None,
                    "feed_unhealthy; no decisions or orders",
                ))
                continue

            candles = histories[symbol]
            if len(candles) < self.minimum_history:
                results.append(RuntimeSymbolResult(
                    symbol, candles[-1].timestamp.isoformat() if candles else None,
                    f"warming_up; need {self.minimum_history} candles, have {len(candles)}",
                ))
                continue

            latest = candles[-1]
            latest_utc = latest.timestamp.astimezone(timezone.utc)
            previous = self._last_processed.get(symbol)
            open_for_symbol = [o for o in self.engine.broker.open_orders if o.symbol == symbol]

            if previous is None:
                self.engine.persist_runtime_state(
                    cursor=(symbol, self.interval, latest_utc.isoformat())
                )
                self._last_processed[symbol] = latest_utc
                results.append(RuntimeSymbolResult(symbol, latest_utc.isoformat(), "initialized; awaiting a newly completed candle"))
                continue

            if previous is not None and latest_utc <= previous:
                message = "no_new_completed_candle"
                if symbol in mark_errors:
                    message += f"; mark_unavailable: {mark_errors[symbol]}"
                results.append(RuntimeSymbolResult(symbol, latest_utc.isoformat(), message))
                continue

            if (latest_utc - previous).total_seconds() != INTERVAL_SECONDS[self.interval]:
                results.append(RuntimeSymbolResult(
                    symbol, latest_utc.isoformat(),
                    "missed_candles; processing halted for operator review",
                ))
                continue
            signal_key = f"{symbol}|{self.interval}|{latest_utc.isoformat()}"
            existing_decision = self.trade_store.get_decision(signal_key)
            if existing_decision is not None:
                results.append(RuntimeSymbolResult(
                    symbol, latest_utc.isoformat(),
                    "decision_already_persisted_without_matching_cursor; operator review required",
                ))
                continue

            # Process only bars that began after an order was opened. The broker
            # skips the partial entry candle because OHLC cannot reveal intrabar order.
            closed = self.engine.on_bar(
                symbol, latest.high, latest.low, latest.close,
                timestamp=latest.timestamp, open_price=latest.open,
            )
            features = build_features(list(candles))
            signal_row = features[-1]
            decision = make_decision(symbol, signal_row)
            event = None
            message = decision.reason
            if decision.idea is not None:
                prior_idea = decision.idea
                if open_for_symbol:
                    message = "existing_position_open; no additional position for this spot symbol"
                elif not all_feeds_healthy:
                    message = "portfolio_feed_unhealthy; new paper risk blocked"
                elif not all_symbols_ready:
                    message = "portfolio_data_not_ready; new paper risk blocked"
                elif callable(getattr(self.collector, "risk_ready", None)) and not self.collector.risk_ready(self.symbols):
                    message = "portfolio_stream_backlog_or_unhealthy; new paper risk blocked"
                elif self.spot_long_only and prior_idea.side.value != "long":
                    message = "short_signal_skipped; spot paper mode is long-only"
                else:
                    try:
                        entry = self._current_price(symbol)
                    except (OSError, ValueError, TypeError, RuntimeError) as exc:
                        entry = None
                        message = f"ticker_unavailable; no paper order: {type(exc).__name__}: {exc}"
                    if entry is not None:
                        stop_distance = abs(prior_idea.entry - prior_idea.stop)
                        target_distance = abs(prior_idea.target - prior_idea.entry)
                        spec = self.engine.instrument_specs[symbol]
                        if prior_idea.side.value == "long":
                            stop = self._round_price(entry - stop_distance, spec.tick_size, upward=False)
                            target = self._round_price(entry + target_distance, spec.tick_size, upward=True)
                            valid = 0 < stop < entry < target
                        else:
                            stop = self._round_price(entry + stop_distance, spec.tick_size, upward=True)
                            target = self._round_price(entry - target_distance, spec.tick_size, upward=False)
                            valid = 0 < target < entry < stop
                        if not valid:
                            message = "signal_invalidated_at_live_ticker; no paper order"
                        elif callable(getattr(self.collector, "risk_ready", None)) and not self.collector.risk_ready(self.symbols):
                            message = "portfolio_stream_backlog_or_unhealthy; new paper risk blocked"
                        else:
                            idea = TradeIdea(
                                symbol=symbol, side=prior_idea.side, entry=entry,
                                stop=stop, target=target, score=prior_idea.score,
                                rationale=(prior_idea.rationale +
                                           " Signal used completed candle; paper fill uses subsequent live ticker snapshot."),
                            )
                            event = self.engine.consider(
                                idea, strategy=decision.selected_strategy or "unknown",
                                signal_key=signal_key,
                            )
                            message = event.message
                            self.engine.update_mark(symbol, entry, self.collector.clock())
            # on_bar marks the completed candle close; refresh again to the
            # latest ticker so open-position equity is not left on a stale close.
            if any(o.symbol == symbol for o in self.engine.broker.open_orders):
                try:
                    current_mark = self._current_price(symbol)
                except (OSError, ValueError, TypeError, RuntimeError) as exc:
                    self.engine.invalidate_mark(symbol)
                    message += f"; mark_unavailable: {type(exc).__name__}: {exc}"
                else:
                    self.engine.update_mark(symbol, current_mark, self.collector.clock())

            order_id = event.order.order_id if event and event.order else None
            outcome = (
                "accepted" if event and event.accepted else
                "rejected" if event else
                "no_signal" if decision.idea is None else "skipped"
            )
            decision_record = {
                "signal_key": signal_key,
                "symbol": symbol,
                "interval": self.interval,
                "candle_timestamp": latest_utc.isoformat(),
                "regime": decision.regime,
                "strategy": decision.selected_strategy,
                "side": decision.idea.side.value if decision.idea else None,
                "score": decision.quality_score if decision.idea else None,
                "outcome": outcome,
                "reason": message,
                "order_id": order_id,
                "recorded_at": self.collector.clock().astimezone(timezone.utc).isoformat(),
            }
            self.engine.persist_runtime_state(
                cursor=(symbol, self.interval, latest_utc.isoformat()),
                decision=decision_record,
            )
            self._last_processed[symbol] = latest_utc
            results.append(RuntimeSymbolResult(
                symbol, latest_utc.isoformat(), message, decision.regime,
                event, tuple(order.order_id for order in closed),
            ))

        generated_at = self.collector.clock()
        if generated_at.tzinfo is None:
            raise ValueError("Runtime report timestamp must be timezone-aware")
        generated_at = generated_at.astimezone(timezone.utc)
        self.engine.refresh_utc_day(generated_at)
        snapshot = self.engine.snapshot()
        report_date = generated_at.date().isoformat()
        daily_report = build_daily_paper_report(
            report_date=report_date,
            generated_at_utc=generated_at.isoformat(),
            snapshot=snapshot,
            activity=self.trade_store.daily_activity(report_date),
        )
        self.trade_store.persist_daily_report(daily_report)
        return RuntimeCycle(
            feed=feed, symbols=tuple(results), paper_equity=snapshot.equity,
            open_positions=snapshot.open_positions, marked_equity=snapshot.marked_equity,
            drawdown_fraction=snapshot.drawdown_fraction, daily_report=daily_report,
        )


def build_paper_runtime(
    database_path: str,
    symbols: Iterable[str],
    instrument_specs: Mapping[str, InstrumentSpec],
    starting_equity: float = 10_000.0,
    interval: str = "1m",
    provider=None,
) -> PaperMarketRuntime:
    """Construct a paper runtime; explicit instrument specs are mandatory."""
    symbols = tuple(s.upper().strip() for s in symbols)
    missing = set(symbols) - set(instrument_specs)
    if missing:
        raise ValueError(f"Explicit instrument specifications required for: {', '.join(sorted(missing))}")
    candle_store = CandleStore(database_path)
    trade_store = TradeStore(database_path)
    trade_store.acquire_runtime_lock(datetime.now(timezone.utc).isoformat())
    try:
        broker = PaperBroker(starting_equity=starting_equity)
        engine = PaperTradingEngine(broker, trade_store, instrument_specs=instrument_specs)
        collector = LiveCandleCollector(candle_store, provider=provider)
        return PaperMarketRuntime(
            collector, candle_store, engine, symbols, interval=interval, owns_lock=True
        )
    except Exception:
        trade_store.release_runtime_lock()
        raise


def build_binance_paper_runtime(
    database_path: str,
    symbols: Iterable[str],
    starting_equity: float = 10_000.0,
    interval: str = "1m",
    fee_rate: float = 0.001,
    slippage_rate: float = 0.0005,
    provider=None,
) -> PaperMarketRuntime:
    """Resolve live Binance spot filters, then construct a long-only paper runtime."""
    from .providers import BinancePublicData
    data_provider = provider or BinancePublicData()
    normalized = tuple(dict.fromkeys(s.upper().strip() for s in symbols if s.strip()))
    specs = {
        symbol: data_provider.fetch_instrument_spec(symbol, fee_rate, slippage_rate)
        for symbol in normalized
    }
    return build_paper_runtime(
        database_path, normalized, specs, starting_equity, interval, provider=data_provider,
    )


def build_bybit_paper_runtime(
    database_path: str,
    symbols: Iterable[str],
    starting_equity: float = 10_000.0,
    interval: str = "1m",
    fee_rate: float = 0.001,
    slippage_rate: float = 0.0005,
    provider=None,
) -> PaperMarketRuntime:
    """Resolve Bybit public spot filters for simulated execution only."""
    from .providers import BybitPublicData
    data_provider = provider or BybitPublicData()
    normalized = tuple(dict.fromkeys(s.upper().strip() for s in symbols if s.strip()))
    if not normalized:
        raise ValueError("At least one symbol is required")
    specs = {
        symbol: data_provider.fetch_instrument_spec(symbol, fee_rate, slippage_rate)
        for symbol in normalized
    }
    return build_paper_runtime(
        database_path, normalized, specs, starting_equity, interval, provider=data_provider,
    )
