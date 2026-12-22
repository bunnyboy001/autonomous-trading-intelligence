"""Transactional SQLite ledger for recoverable paper execution state."""

from __future__ import annotations

import hashlib
import json
import os
import socket
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable

from .paper_execution import OrderStatus, PaperOrder


class TradeStore:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self):
        return sqlite3.connect(self.path, timeout=15)

    def _initialize(self):
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS paper_orders (
                    order_id INTEGER PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    status TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    entry_price REAL NOT NULL,
                    stop_price REAL NOT NULL,
                    target_price REAL NOT NULL,
                    opened_at TEXT NOT NULL,
                    closed_at TEXT,
                    exit_price REAL,
                    gross_pnl REAL NOT NULL,
                    fees REAL NOT NULL,
                    net_pnl REAL NOT NULL,
                    exit_reason TEXT,
                    point_value REAL NOT NULL DEFAULT 1.0,
                    fee_rate REAL NOT NULL DEFAULT 0.0,
                    slippage_rate REAL NOT NULL DEFAULT 0.0,
                    strategy TEXT NOT NULL DEFAULT 'unknown',
                    signal_key TEXT
                )
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(paper_orders)")}
            for name, declaration in (
                ("point_value", "REAL NOT NULL DEFAULT 1.0"),
                ("fee_rate", "REAL NOT NULL DEFAULT 0.0"),
                ("slippage_rate", "REAL NOT NULL DEFAULT 0.0"),
                ("strategy", "TEXT NOT NULL DEFAULT 'unknown'"),
                ("signal_key", "TEXT"),
            ):
                if name not in columns:
                    db.execute(f"ALTER TABLE paper_orders ADD COLUMN {name} {declaration}")
            db.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS paper_orders_signal_key
                ON paper_orders(signal_key) WHERE signal_key IS NOT NULL
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS engine_runtime_state (
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    payload TEXT NOT NULL,
                    sha256 TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS paper_decisions (
                    signal_key TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    interval TEXT NOT NULL,
                    candle_timestamp TEXT NOT NULL,
                    regime TEXT NOT NULL,
                    strategy TEXT,
                    side TEXT,
                    score REAL,
                    outcome TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    order_id INTEGER,
                    recorded_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS runtime_state (
                    symbol TEXT NOT NULL, interval TEXT NOT NULL,
                    last_processed_timestamp TEXT NOT NULL,
                    PRIMARY KEY(symbol, interval)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS runtime_lock (
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    hostname TEXT NOT NULL,
                    pid INTEGER NOT NULL,
                    acquired_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS paper_daily_reports (
                    report_date TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    sha256 TEXT NOT NULL
                )
            """)

    @staticmethod
    def _canonical_json(value: dict[str, Any]) -> str:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)

    @staticmethod
    def _order_values(order: PaperOrder) -> tuple:
        return (
            order.order_id, order.symbol, order.side.value, order.status.value,
            order.quantity, order.entry_price, order.stop_price, order.target_price,
            order.opened_at, order.closed_at, order.exit_price, order.gross_pnl,
            order.fees, order.net_pnl, order.exit_reason, order.point_value,
            order.fee_rate, order.slippage_rate, order.strategy, order.signal_key,
        )

    @classmethod
    def _upsert_order(cls, db: sqlite3.Connection, order: PaperOrder) -> None:
        existing = db.execute(
            "SELECT symbol, side, quantity, entry_price, stop_price, target_price, "
            "opened_at, point_value, fee_rate, slippage_rate, strategy, signal_key, status "
            "FROM paper_orders WHERE order_id=?",
            (order.order_id,),
        ).fetchone()
        identity = (
            order.symbol, order.side.value, order.quantity, order.entry_price,
            order.stop_price, order.target_price, order.opened_at, order.point_value,
            order.fee_rate, order.slippage_rate, order.strategy, order.signal_key,
        )
        if existing and tuple(existing[:12]) != identity:
            raise RuntimeError(f"Paper order {order.order_id} conflicts with its persisted identity")
        if existing and existing[12] == OrderStatus.CLOSED.value and order.status is not OrderStatus.CLOSED:
            raise RuntimeError(f"Paper order {order.order_id} cannot be reopened")
        db.execute("""
            INSERT INTO paper_orders (
                order_id, symbol, side, status, quantity, entry_price,
                stop_price, target_price, opened_at, closed_at, exit_price,
                gross_pnl, fees, net_pnl, exit_reason, point_value, fee_rate,
                slippage_rate, strategy, signal_key
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(order_id) DO UPDATE SET
                status=excluded.status, closed_at=excluded.closed_at,
                exit_price=excluded.exit_price, gross_pnl=excluded.gross_pnl,
                fees=excluded.fees, net_pnl=excluded.net_pnl,
                exit_reason=excluded.exit_reason
        """, cls._order_values(order))

    def save(self, order: PaperOrder) -> None:
        with self._connect() as db:
            self._upsert_order(db, order)

    def list_orders(self) -> list[dict]:
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(
                "SELECT * FROM paper_orders ORDER BY order_id"
            ).fetchall()]

    def load_runtime_state(self) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT payload, sha256 FROM engine_runtime_state WHERE id=1"
            ).fetchone()
        if row is None:
            return None
        payload, digest = row
        if not hashlib.sha256(payload.encode("utf-8")).hexdigest() == digest:
            raise RuntimeError("Persisted paper engine state checksum mismatch")
        try:
            state = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise RuntimeError("Persisted paper engine state is invalid JSON") from exc
        if not isinstance(state, dict) or state.get("version") != 1:
            raise RuntimeError("Unsupported or malformed persisted paper engine state")
        return state

    def has_runtime_history(self) -> bool:
        """Return whether ledger or forward-processing records exist."""
        with self._connect() as db:
            row = db.execute("""
                SELECT EXISTS(SELECT 1 FROM paper_orders)
                    OR EXISTS(SELECT 1 FROM paper_decisions)
                    OR EXISTS(SELECT 1 FROM runtime_state)
            """).fetchone()
        return bool(row[0])

    def persist_runtime(
        self,
        orders: Iterable[PaperOrder],
        state: dict[str, Any],
        *,
        cursor: tuple[str, str, str] | None = None,
        decision: dict[str, Any] | None = None,
    ) -> None:
        payload = self._canonical_json(state)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for order in orders:
                self._upsert_order(db, order)
            if decision is not None:
                db.execute("""
                    INSERT INTO paper_decisions (
                        signal_key, symbol, interval, candle_timestamp, regime,
                        strategy, side, score, outcome, reason, order_id, recorded_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    decision["signal_key"], decision["symbol"], decision["interval"],
                    decision["candle_timestamp"], decision["regime"],
                    decision.get("strategy"), decision.get("side"), decision.get("score"),
                    decision["outcome"], decision["reason"], decision.get("order_id"),
                    decision["recorded_at"],
                ))
            db.execute("""
                INSERT INTO engine_runtime_state(id, payload, sha256) VALUES (1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET payload=excluded.payload, sha256=excluded.sha256
            """, (payload, digest))
            if cursor is not None:
                symbol, interval, timestamp = cursor
                previous = db.execute(
                    "SELECT last_processed_timestamp FROM runtime_state WHERE symbol=? AND interval=?",
                    (symbol.upper(), interval),
                ).fetchone()
                if previous and timestamp <= previous[0]:
                    raise RuntimeError("Runtime cursor must advance monotonically")
                db.execute("""
                    INSERT INTO runtime_state(symbol, interval, last_processed_timestamp)
                    VALUES (?, ?, ?) ON CONFLICT(symbol, interval) DO UPDATE SET
                    last_processed_timestamp=excluded.last_processed_timestamp
                """, (symbol.upper(), interval, timestamp))

    def get_decision(self, signal_key: str) -> dict[str, Any] | None:
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT * FROM paper_decisions WHERE signal_key=?", (signal_key,)
            ).fetchone()
        return dict(row) if row else None

    def get_order_by_signal_key(self, signal_key: str) -> dict[str, Any] | None:
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT * FROM paper_orders WHERE signal_key=?", (signal_key,)
            ).fetchone()
        return dict(row) if row else None

    def list_decisions(self) -> list[dict[str, Any]]:
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(
                "SELECT * FROM paper_decisions ORDER BY candle_timestamp, symbol"
            ).fetchall()]

    def daily_activity(self, report_date: str) -> dict[str, list[dict[str, Any]]]:
        """Return persisted orders, decisions and feed evidence for a UTC date."""
        current = date.fromisoformat(report_date)
        if current.isoformat() != report_date:
            raise ValueError("report_date must be an ISO UTC date")
        start = f"{current.isoformat()}T00:00:00+00:00"
        end = f"{(current + timedelta(days=1)).isoformat()}T00:00:00+00:00"
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            orders = [dict(row) for row in db.execute("""
                SELECT order_id, symbol, strategy, status, opened_at, closed_at,
                    gross_pnl, fees, net_pnl
                FROM paper_orders
                WHERE (opened_at >= ? AND opened_at < ?)
                    OR (closed_at >= ? AND closed_at < ?)
                ORDER BY order_id
            """, (start, end, start, end)).fetchall()]
            decisions = [dict(row) for row in db.execute("""
                SELECT symbol, strategy, outcome, reason, recorded_at
                FROM paper_decisions
                WHERE recorded_at >= ? AND recorded_at < ?
                ORDER BY recorded_at, symbol
            """, (start, end)).fetchall()]
            tables = {
                row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "feed_health" in tables:
                feeds = [dict(row) for row in db.execute("""
                    SELECT symbol, healthy, provider, data_sha256, observed_at_utc,
                        fetched, inserted, latest_candle_utc, message
                    FROM feed_health
                    WHERE observed_at_utc >= ? AND observed_at_utc < ?
                    ORDER BY observed_at_utc, symbol
                """, (start, end)).fetchall()]
            else:
                feeds = []
        return {"orders": orders, "decisions": decisions, "feeds": feeds}

    def persist_daily_report(self, report: dict[str, Any]) -> None:
        report_date = report.get("report_date")
        if not isinstance(report_date, str):
            raise ValueError("Daily report must contain an ISO report_date")
        date.fromisoformat(report_date)
        payload = self._canonical_json(report)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        with self._connect() as db:
            db.execute("""
                INSERT INTO paper_daily_reports(report_date, payload, sha256)
                VALUES (?, ?, ?)
                ON CONFLICT(report_date) DO UPDATE SET
                    payload=excluded.payload, sha256=excluded.sha256
            """, (report_date, payload, digest))

    def get_daily_report(self, report_date: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT payload, sha256 FROM paper_daily_reports WHERE report_date=?",
                (report_date,),
            ).fetchone()
        return self._decode_daily_report(row) if row else None

    def get_latest_daily_report(self) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute("""
                SELECT payload, sha256 FROM paper_daily_reports
                ORDER BY report_date DESC LIMIT 1
            """).fetchone()
        return self._decode_daily_report(row) if row else None

    @staticmethod
    def _decode_daily_report(row) -> dict[str, Any]:
        payload, digest = row
        if hashlib.sha256(payload.encode("utf-8")).hexdigest() != digest:
            raise RuntimeError("Persisted daily paper report checksum mismatch")
        try:
            result = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise RuntimeError("Persisted daily paper report is invalid JSON") from exc
        if not isinstance(result, dict) or result.get("report_version") != 1:
            raise RuntimeError("Unsupported or malformed persisted daily report")
        return result

    def acquire_runtime_lock(self, now: str) -> None:
        hostname, pid = socket.gethostname(), os.getpid()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                "SELECT hostname, pid FROM runtime_lock WHERE id=1"
            ).fetchone()
            if current:
                lock_host, lock_pid = current
                alive = True
                if lock_host == hostname:
                    try:
                        os.kill(lock_pid, 0)
                    except ProcessLookupError:
                        alive = False
                    except PermissionError:
                        alive = True
                if alive:
                    raise RuntimeError(
                        f"Paper runtime already has an active owner ({lock_host}:{lock_pid})"
                    )
                db.execute("DELETE FROM runtime_lock WHERE id=1")
            db.execute(
                "INSERT INTO runtime_lock(id, hostname, pid, acquired_at) VALUES (1, ?, ?, ?)",
                (hostname, pid, now),
            )

    def release_runtime_lock(self) -> None:
        with self._connect() as db:
            db.execute(
                "DELETE FROM runtime_lock WHERE id=1 AND hostname=? AND pid=?",
                (socket.gethostname(), os.getpid()),
            )
