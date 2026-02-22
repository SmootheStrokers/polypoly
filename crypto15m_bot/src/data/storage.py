"""Optional SQLite storage for runs. Minimal implementation for extendability."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any


def get_db_path(run_dir: Path) -> Path:
    """Path to optional sqlite DB for a run."""
    return run_dir / "data.db"


def init_run_db(run_dir: Path) -> None:
    """Initialize optional SQLite schema for a run. Stub for future use."""
    db_path = get_db_path(run_dir)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY,
                timestamp TEXT,
                token_id TEXT,
                outcome TEXT,
                side TEXT,
                price REAL,
                size REAL,
                order_id TEXT
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


def log_trade(run_dir: Path, trade: dict[str, Any]) -> None:
    """Log a trade to optional SQLite. Stub."""
    db_path = get_db_path(run_dir)
    if not db_path.exists():
        init_run_db(run_dir)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            INSERT INTO trades (timestamp, token_id, outcome, side, price, size, order_id)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                trade.get("timestamp", ""),
                trade.get("token_id", ""),
                trade.get("outcome", ""),
                trade.get("side", ""),
                trade.get("price", 0),
                trade.get("size", 0),
                trade.get("order_id", ""),
            ),
        )
        conn.commit()
    finally:
        conn.close()
