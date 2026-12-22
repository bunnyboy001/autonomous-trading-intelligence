import json
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
import websocket

from autonomous_trading.binance_stream import BinanceKlineStream, WebSocketCandleCollector
from autonomous_trading.engine import PaperTradingEngine
from autonomous_trading.live_feed import CandleStore, LiveCandleCollector
from autonomous_trading.market_data import Candle
from autonomous_trading.models import Side, TradeIdea
from autonomous_trading.paper_execution import PaperBroker
from autonomous_trading.paper_runtime import PaperMarketRuntime
from autonomous_trading.portfolio_risk import InstrumentSpec
from autonomous_trading.providers import BinancePublicData, MarketDataError
from autonomous_trading.trade_store import TradeStore


class RecoveryREST:
    provider_name = BinancePublicData.provider_name

    def __init__(self, candles):
        self.candles = candles
        self.fail_symbol = None
        self.incomplete = False

    def fetch_klines(self, symbol, interval, limit, start_time_ms=None, end_time_ms=None):
        if symbol == self.fail_symbol:
            raise MarketDataError("synthetic REST outage")
        rows = self.candles[symbol]
        if start_time_ms is not None:
            rows = tuple(c for c in rows if start_time_ms <= c.timestamp.timestamp() * 1000 <= end_time_ms)
        if self.incomplete:
            rows = rows[:-1]
        return tuple(rows[-limit:])

    def fetch_last_price(self, symbol):
        return 100.0


@pytest.fixture
def setup():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "recovery.sqlite"
        now = datetime.now(timezone.utc).replace(second=5, microsecond=0)
        minute = now.replace(second=0)
        rows = tuple(Candle(minute - timedelta(minutes=101-i), 100, 101, 99, 100, 10)
                     for i in range(101))
        store = CandleStore(db)
        symbols = ("BTCUSDT", "ETHUSDT")
        rest = RecoveryREST({symbol: rows for symbol in symbols})
        specs = {symbol: InstrumentSpec(symbol, 1, .01, .001, .001, 10) for symbol in symbols}
        engine = PaperTradingEngine(PaperBroker(), TradeStore(db), instrument_specs=specs)
        rest.candles = {symbol: rows[:-1] for symbol in symbols}
        assert all(c.healthy for c in LiveCandleCollector(
            store, rest, clock=lambda: now
        ).collect_once(symbols, "1m", 100))
        rest.candles = {symbol: rows for symbol in symbols}
        for symbol in symbols:
            engine.persist_runtime_state(cursor=(symbol, "1m", rows[-3].timestamp.isoformat()))
        monotonic = [100.0]
        stream = BinanceKlineStream(symbols, store=store, clock=lambda: now,
                                    monotonic=lambda: monotonic[0])
        stream.connected = True
        stream.generation = 1
        stream.last_seen = {symbol: monotonic[0] for symbol in symbols}
        collector = WebSocketCandleCollector(store, stream, rest, clock=lambda: now, wait_seconds=0)
        runtime = PaperMarketRuntime(collector, store, engine, symbols)
        yield db, now, rows, store, rest, engine, stream, collector, runtime, monotonic


def test_missing_candles_recovered_without_live_decisions_or_duplicate_replay(setup):
    _, now, rows, store, _, _, stream, collector, runtime, _ = setup
    store.persist_stream_event("BTCUSDT", rows[-1], now)
    with patch("autonomous_trading.paper_runtime.make_decision") as decide:
        cycle = runtime.run_once()
    decide.assert_not_called()
    assert all(c.healthy for c in cycle.feed)
    assert store.get_runtime_cursor("BTCUSDT", "1m") == rows[-1].timestamp
    decisions = runtime.trade_store.list_decisions()
    assert len(decisions) == 4
    assert all(d["outcome"] == "skipped" and "historical_resynchronization" in d["reason"]
               for d in decisions)
    assert runtime.trade_store.list_orders() == []
    assert store.pending_stream_events(["BTCUSDT"]) == ()
    stream.generation += 1
    with patch("autonomous_trading.paper_runtime.make_decision") as decide:
        runtime.run_once()
    decide.assert_not_called()
    assert len(runtime.trade_store.list_decisions()) == 4


def test_failed_partial_recovery_blocks_all_decisions_and_survives_restart(setup):
    db, now, rows, store, rest, _, stream, _, runtime, monotonic = setup
    rest.fail_symbol = "ETHUSDT"
    with patch("autonomous_trading.paper_runtime.make_decision") as decide:
        result = runtime.run_once()
    decide.assert_not_called()
    assert all(not c.healthy and c.state == "DEGRADED" for c in result.feed)
    assert store.get_runtime_cursor("BTCUSDT", "1m") == rows[-1].timestamp
    assert store.get_runtime_cursor("ETHUSDT", "1m") == rows[-3].timestamp
    specs = runtime.engine.instrument_specs
    restored = PaperTradingEngine(PaperBroker(), TradeStore(db), instrument_specs=specs)
    rest.fail_symbol = None
    stream.generation += 1
    collector = WebSocketCandleCollector(store, stream, rest, clock=lambda: now, wait_seconds=0)
    second = PaperMarketRuntime(collector, store, restored, ("BTCUSDT", "ETHUSDT"))
    with patch("autonomous_trading.paper_runtime.make_decision") as decide:
        result = second.run_once()
    decide.assert_not_called()
    assert all(c.healthy for c in result.feed)
    assert store.get_runtime_cursor("ETHUSDT", "1m") == rows[-1].timestamp
    assert len(second.trade_store.list_decisions()) == 4
    assert second.trade_store.list_orders() == []


def test_interrupted_recovery_write_is_idempotent_after_repeated_restart(setup):
    db, now, rows, store, rest, engine, stream, _, runtime, _ = setup
    with patch.object(engine, "persist_runtime_state", side_effect=sqlite3.OperationalError("crash")):
        with pytest.raises(sqlite3.OperationalError, match="crash"):
            runtime.run_once()
    assert store.get_runtime_cursor("BTCUSDT", "1m") == rows[-3].timestamp
    restored = PaperTradingEngine(PaperBroker(), TradeStore(db), instrument_specs=engine.instrument_specs)
    collector = WebSocketCandleCollector(store, stream, rest, clock=lambda: now, wait_seconds=0)
    resumed = PaperMarketRuntime(collector, store, restored, ("BTCUSDT", "ETHUSDT"))
    resumed.run_once()
    restored_again = PaperTradingEngine(PaperBroker(), TradeStore(db), instrument_specs=engine.instrument_specs)
    resumed_again = PaperMarketRuntime(
        WebSocketCandleCollector(store, stream, rest, clock=lambda: now, wait_seconds=0),
        store, restored_again, ("BTCUSDT", "ETHUSDT"),
    )
    resumed_again.run_once()
    assert len(resumed_again.trade_store.list_decisions()) == 4
    assert resumed_again.trade_store.list_orders() == []


def test_closed_order_beyond_cursor_blocks_recovery_without_duplicate_order(setup):
    _, _, rows, store, _, engine, _, _, runtime, _ = setup
    ts = rows[-2].timestamp.isoformat()
    key = f"BTCUSDT|1m|{ts}"
    assert engine.consider(TradeIdea("BTCUSDT", Side.LONG, 100, 95, 110, .9),
                           signal_key=key).accepted
    engine.on_bar("BTCUSDT", 120, 99, 110, open_price=100,
                  timestamp=datetime.now(timezone.utc) + timedelta(minutes=2))
    assert not engine.broker.open_orders
    with patch("autonomous_trading.paper_runtime.make_decision") as decide:
        result = runtime.run_once()
    decide.assert_not_called()
    assert all(not c.healthy for c in result.feed)
    assert "unreconciled paper order" in result.feed[0].message
    assert store.get_runtime_cursor("BTCUSDT", "1m") == rows[-3].timestamp
    assert len(runtime.trade_store.list_orders()) == 1


def test_incomplete_recovery_and_retry_backoff_fail_closed(setup):
    _, _, rows, store, rest, _, _, _, runtime, monotonic = setup
    rest.incomplete = True
    with patch("autonomous_trading.paper_runtime.make_decision") as decide:
        result = runtime.run_once()
        runtime.run_once()
    decide.assert_not_called()
    assert all(not c.healthy for c in result.feed)
    assert "resynchronization" in result.feed[0].message
    assert store.get_runtime_cursor("BTCUSDT", "1m") == rows[-3].timestamp
    assert runtime.collector.recovery_failures == 1
    monotonic[0] += 3
    rest.incomplete = False
    result = runtime.run_once()
    assert all(c.healthy for c in result.feed)


def test_rest_conflict_with_journal_blocks_recovery(setup):
    _, now, rows, store, rest, _, _, _, runtime, _ = setup
    store.persist_stream_event("BTCUSDT", rows[-1], now)
    conflicting = Candle(rows[-1].timestamp, 100, 103, 99, 100, 10)
    rest.candles["BTCUSDT"] = rows[:-1] + (conflicting,)
    with patch("autonomous_trading.paper_runtime.make_decision") as decide:
        result = runtime.run_once()
    decide.assert_not_called()
    assert all(not c.healthy for c in result.feed)
    assert "REST and durable stream candle disagree" in result.feed[0].message
    assert store.get_runtime_cursor("BTCUSDT", "1m") == rows[-3].timestamp


def test_recovery_retries_stop_after_five_attempts(setup):
    _, _, _, _, rest, _, _, collector, runtime, monotonic = setup
    rest.fail_symbol = "BTCUSDT"
    for _ in range(7):
        runtime.run_once()
        monotonic[0] += 120
    assert collector.recovery_failures == 5
    assert collector.provider.recovery_error == "REST resynchronization retries exhausted"
    assert runtime.trade_store.list_decisions() == []


def test_feed_states_include_connection_stale_and_recovery_evidence(setup):
    _, _, _, store, _, _, stream, _, runtime, monotonic = setup
    stream.connected = False
    stream.error = "connecting or awaiting subscription"
    assert stream.feed_state("BTCUSDT") == "CONNECTING"
    stream.error = "transport disconnected"
    assert stream.feed_state("BTCUSDT") == "DISCONNECTED"
    stream.connected = True
    monotonic[0] += 91
    assert stream.feed_state("BTCUSDT") == "STALE"
    stream.last_seen = {"BTCUSDT": monotonic[0], "ETHUSDT": monotonic[0]}
    assert stream.feed_state("BTCUSDT") == "HEALTHY"
    runtime.run_once()
    with store._connect() as db:
        states = {row[0] for row in db.execute("SELECT state FROM feed_health")}
    assert {"RESYNCHRONIZING", "HEALTHY"} <= states


def test_open_position_during_missing_candles_requires_review(setup):
    _, _, rows, store, _, engine, _, _, runtime, _ = setup
    event = engine.consider(TradeIdea("BTCUSDT", Side.LONG, 100, 95, 110, .9),
                            signal_key="existing-order")
    assert event.accepted
    with patch("autonomous_trading.paper_runtime.make_decision") as decide:
        result = runtime.run_once()
    decide.assert_not_called()
    assert all(not c.healthy for c in result.feed)
    assert "open positions" in result.feed[0].message
    assert store.get_runtime_cursor("BTCUSDT", "1m") == rows[-3].timestamp
    assert len(runtime.trade_store.list_orders()) == 1


def test_gap_detected_on_connected_stream_triggers_resynchronization(setup):
    _, now, rows, store, rest, _, stream, collector, runtime, _ = setup
    runtime.run_once()
    extra = tuple(Candle(rows[-1].timestamp + timedelta(minutes=i), 100, 101, 99, 100, 10)
                  for i in range(1, 4))
    rest.candles = {symbol: rows + extra for symbol in ("BTCUSDT", "ETHUSDT")}
    later = now + timedelta(minutes=3)
    collector.clock = lambda: later
    store.persist_stream_event("BTCUSDT", extra[-1], later)
    with patch("autonomous_trading.paper_runtime.make_decision") as decide:
        interrupted = runtime.run_once()
        resumed = runtime.run_once()
    decide.assert_not_called()
    assert all(not c.healthy and c.state == "RESYNCHRONIZING" for c in interrupted.feed)
    assert all(c.healthy for c in resumed.feed)
    assert store.get_runtime_cursor("BTCUSDT", "1m") == extra[-1].timestamp
    assert len(runtime.trade_store.list_decisions()) == 10
    assert runtime.trade_store.list_orders() == []


def test_other_symbol_pending_candle_blocks_new_portfolio_risk(setup):
    from autonomous_trading.decision import Decision

    _, now, rows, store, _, _, _, collector, runtime, _ = setup
    runtime.run_once()
    later = now + timedelta(minutes=1)
    next_candle = Candle(rows[-1].timestamp + timedelta(minutes=1), 100, 101, 99, 100, 10)
    collector.clock = lambda: later
    for symbol in ("BTCUSDT", "ETHUSDT"):
        store.persist_stream_event(symbol, next_candle, later)
    idea = TradeIdea("BTCUSDT", Side.LONG, 100, 95, 110, .9)
    with patch("autonomous_trading.paper_runtime.make_decision",
               return_value=Decision(idea, "trending_up", "synthetic")):
        result = runtime.run_once()
    assert "portfolio_stream_backlog_or_unhealthy" in result.symbols[0].decision
    assert runtime.trade_store.list_orders() == []


def test_feed_failure_during_ticker_request_blocks_entry(setup):
    from autonomous_trading.decision import Decision

    _, now, rows, store, _, _, _, collector, runtime, _ = setup
    runtime.run_once()
    later = now + timedelta(minutes=1)
    next_candle = Candle(rows[-1].timestamp + timedelta(minutes=1), 100, 101, 99, 100, 10)
    collector.clock = lambda: later
    store.persist_stream_event("BTCUSDT", next_candle, later)
    idea = TradeIdea("BTCUSDT", Side.LONG, 100, 95, 110, .9)
    with patch("autonomous_trading.paper_runtime.make_decision",
               return_value=Decision(idea, "trending_up", "synthetic")), \
         patch.object(collector, "risk_ready", side_effect=[True, False]):
        result = runtime.run_once()
    assert "portfolio_stream_backlog_or_unhealthy" in result.symbols[0].decision
    assert runtime.trade_store.list_orders() == []


def test_reconnect_during_collection_blocks_decisions_until_resynchronized(setup):
    _, now, rows, store, _, _, stream, collector, runtime, _ = setup
    runtime.run_once()
    later = now + timedelta(minutes=1)
    next_candle = Candle(rows[-1].timestamp + timedelta(minutes=1), 100, 101, 99, 100, 10)
    collector.clock = lambda: later
    store.persist_stream_event("BTCUSDT", next_candle, later)
    original = collector.provider.fetch_klines

    def reconnect(*args, **kwargs):
        result = original(*args, **kwargs)
        stream.generation += 1
        return result

    with patch.object(collector.provider, "fetch_klines", side_effect=reconnect), \
         patch("autonomous_trading.paper_runtime.make_decision") as decide:
        result = runtime.run_once()
    decide.assert_not_called()
    assert all(not c.healthy and c.state == "RESYNCHRONIZING" for c in result.feed)
    assert runtime.trade_store.list_orders() == []


def test_reconnect_during_forming_candle_only_journals_closed_event(setup):
    _, now, _, store, _, _, _, _, _, _ = setup
    start = now.replace(second=0)
    start_ms = int(start.timestamp() * 1000)
    clock = [now]
    def payload(closed):
        return {
            "e": "kline", "E": int(clock[0].timestamp() * 1000), "s": "BTCUSDT",
            "k": {"t": start_ms, "T": start_ms + 59999, "s": "BTCUSDT", "i": "1m",
                  "o": "100", "h": "101", "l": "99", "c": "100", "v": "10", "x": closed},
        }

    class Socket:
        def __init__(self, second):
            self.step = 0
            self.second = second
        def settimeout(self, value): pass
        def send(self, value): pass
        def close(self): pass
        def recv_data(self, control_frame=False):
            self.step += 1
            if self.step == 1:
                return websocket.ABNF.OPCODE_TEXT, '{"id":1,"result":null}'
            if self.step == 2:
                if self.second:
                    clock[0] = now + timedelta(minutes=1)
                return websocket.ABNF.OPCODE_TEXT, json.dumps(payload(self.second))
            raise websocket.WebSocketConnectionClosedException("synthetic disconnect")

    sockets = iter((Socket(False), Socket(True)))
    stream = BinanceKlineStream(("BTCUSDT",), store=store, max_attempts=2,
                                clock=lambda: clock[0], connect=lambda *a, **k: next(sockets))
    with patch.object(stream.stop_event, "wait", return_value=False):
        stream._run()
    assert stream.generation == 2
    with store._connect() as db:
        assert db.execute("SELECT COUNT(*) FROM stream_events").fetchone()[0] == 1
    assert store.pending_stream_events(["BTCUSDT"])[0][1].timestamp == start


def test_durable_journal_survives_reopen_and_detects_conflicting_event(setup):
    db, now, rows, store, _, _, _, _, _, _ = setup
    store.persist_stream_event("BTCUSDT", rows[-1], now)
    reopened = CandleStore(db)
    assert reopened.pending_stream_events(["BTCUSDT"]) == (("BTCUSDT", rows[-1]),)
    reopened.persist_stream_event("BTCUSDT", rows[-1], now)
    changed = Candle(rows[-1].timestamp, 100, 102, 99, 100, 10)
    with pytest.raises(MarketDataError, match="Conflicting"):
        reopened.persist_stream_event("BTCUSDT", changed, now)
    with reopened._connect() as dbconn:
        dbconn.execute("UPDATE stream_events SET payload='[]'")
    with pytest.raises(MarketDataError, match="checksum"):
        reopened.pending_stream_events(["BTCUSDT"])


def test_restart_with_journaled_event_before_initial_cursor():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "restart.sqlite"
        now = datetime.now(timezone.utc).replace(second=5, microsecond=0)
        minute = now.replace(second=0)
        rows = tuple(Candle(minute - timedelta(minutes=101-i), 100, 101, 99, 100, 10)
                     for i in range(101))
        store = CandleStore(db)
        rest = RecoveryREST({"BTCUSDT": rows[:-1]})
        spec = InstrumentSpec("BTCUSDT", 1, .01, .001, .001, 10)
        engine = PaperTradingEngine(PaperBroker(), TradeStore(db),
                                    instrument_specs={"BTCUSDT": spec})
        assert LiveCandleCollector(store, rest, clock=lambda: now).collect_once(
            ["BTCUSDT"], "1m", 100
        )[0].healthy
        store.persist_stream_event("BTCUSDT", rows[-1], now)
        rest.candles["BTCUSDT"] = rows
        restored = PaperTradingEngine(PaperBroker(), TradeStore(db),
                                      instrument_specs={"BTCUSDT": spec})
        stream = BinanceKlineStream(("BTCUSDT",), store=store, monotonic=lambda: 10.0)
        stream.connected = True
        stream.generation = 1
        stream.last_seen["BTCUSDT"] = 10.0
        collector = WebSocketCandleCollector(store, stream, rest, clock=lambda: now, wait_seconds=0)
        runtime = PaperMarketRuntime(collector, store, restored, ["BTCUSDT"])
        with patch("autonomous_trading.paper_runtime.make_decision") as decide:
            result = runtime.run_once()
        decide.assert_not_called()
        assert result.feed[0].healthy
        assert store.get_runtime_cursor("BTCUSDT", "1m") == rows[-1].timestamp
        assert len(runtime.trade_store.list_decisions()) == 1
        assert runtime.trade_store.list_decisions()[0]["outcome"] == "skipped"
        assert store.pending_stream_events(["BTCUSDT"]) == ()


def test_queue_overflow_keeps_all_accepted_events_durable(setup):
    _, now, rows, store, _, _, _, _, _, _ = setup
    timestamp = int(rows[-1].timestamp.timestamp() * 1000)
    def payload(symbol):
        return {"e": "kline", "E": int(now.timestamp()*1000), "s": symbol,
                "k": {"t": timestamp, "T": timestamp + 59999, "s": symbol, "i": "1m",
                      "o": "100", "h": "101", "l": "99", "c": "100", "v": "10", "x": True}}
    messages = iter([{"id": 1, "result": None}, payload("BTCUSDT"), payload("ETHUSDT")])

    class Socket:
        def settimeout(self, value): pass
        def send(self, value): pass
        def recv_data(self, control_frame=False):
            return websocket.ABNF.OPCODE_TEXT, json.dumps(next(messages))
        def close(self): pass

    stream = BinanceKlineStream(("BTCUSDT", "ETHUSDT"), store=store, queue_size=1,
                                clock=lambda: now, connect=lambda *a, **k: Socket())
    stream._run()
    assert stream.feed_state("BTCUSDT") == "DEGRADED"
    assert {symbol for symbol, _ in store.pending_stream_events(("BTCUSDT", "ETHUSDT"))} == {
        "BTCUSDT", "ETHUSDT"
    }
    with store._connect() as db:
        assert db.execute(
            "SELECT COUNT(*) FROM feed_health WHERE state='DEGRADED' AND message LIKE '%overflow%'"
        ).fetchone()[0] == 2
