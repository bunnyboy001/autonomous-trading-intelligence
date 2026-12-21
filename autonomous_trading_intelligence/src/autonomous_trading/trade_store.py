"""SQLite audit store for paper trades; no credentials or live-order features."""

from __future__ import annotations
import sqlite3
from pathlib import Path
from .paper_execution import PaperOrder


class TradeStore:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self._initialize()

    def _connect(self):
        return sqlite3.connect(self.path)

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
                    slippage_rate REAL NOT NULL DEFAULT 0.0
                )
            """)
            # Safe additive migration for databases created by earlier milestones.
            columns = {row[1] for row in db.execute("PRAGMA table_info(paper_orders)")}
            for name, declaration in (
                ("point_value", "REAL NOT NULL DEFAULT 1.0"),
                ("fee_rate", "REAL NOT NULL DEFAULT 0.0"),
                ("slippage_rate", "REAL NOT NULL DEFAULT 0.0"),
            ):
                if name not in columns:
                    db.execute(f"ALTER TABLE paper_orders ADD COLUMN {name} {declaration}")

    def save(self, order: PaperOrder) -> None:
        with self._connect() as db:
            db.execute("""
                INSERT INTO paper_orders (
                    order_id, symbol, side, status, quantity, entry_price,
                    stop_price, target_price, opened_at, closed_at, exit_price,
                    gross_pnl, fees, net_pnl, exit_reason, point_value, fee_rate, slippage_rate
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(order_id) DO UPDATE SET
                    status=excluded.status,
                    closed_at=excluded.closed_at,
                    exit_price=excluded.exit_price,
                    gross_pnl=excluded.gross_pnl,
                    fees=excluded.fees,
                    net_pnl=excluded.net_pnl,
                    exit_reason=excluded.exit_reason,
                    point_value=excluded.point_value,
                    fee_rate=excluded.fee_rate,
                    slippage_rate=excluded.slippage_rate
            """, (
                order.order_id, order.symbol, order.side.value, order.status.value,
                order.quantity, order.entry_price, order.stop_price, order.target_price,
                order.opened_at, order.closed_at, order.exit_price, order.gross_pnl,
                order.fees, order.net_pnl, order.exit_reason, order.point_value,
                order.fee_rate, order.slippage_rate
            ))

    def list_orders(self) -> list[dict]:
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(
                "SELECT * FROM paper_orders ORDER BY order_id"
            ).fetchall()]
