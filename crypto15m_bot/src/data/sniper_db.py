"""SQLite storage for sniper strategy signals and trades."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

SNIPER_DB_NAME = "sniper.db"


def get_sniper_db_path() -> Path:
    """Path to sniper SQLite DB in runs dir."""
    base = Path(__file__).resolve().parent.parent.parent
    return base / "runs" / SNIPER_DB_NAME


def init_sniper_db() -> None:
    """Initialize sniper DB schema: sniper_signals and sniper_trades. Uses WAL mode for concurrent reads."""
    db_path = get_sniper_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(db_path), timeout=15.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sniper_signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                window_id TEXT NOT NULL,
                asset TEXT NOT NULL,
                open_price REAL NOT NULL,
                rsi REAL,
                macd REAL,
                macd_signal REAL,
                macd_hist REAL,
                bb_position REAL,
                vwap_distance REAL,
                roc REAL,
                confidence REAL NOT NULL,
                signal_direction TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                UNIQUE(window_id, asset)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sniper_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                window_id TEXT NOT NULL,
                asset TEXT NOT NULL,
                direction TEXT NOT NULL,
                entry_time TEXT NOT NULL,
                entry_price REAL NOT NULL,
                exit_time TEXT,
                exit_price REAL,
                size_usdc REAL NOT NULL,
                pnl REAL,
                outcome TEXT,
                entry_token_price REAL,
                exit_token_price REAL
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


def insert_sniper_signal(signal: dict[str, Any]) -> None:
    """Insert or replace sniper signal for window/asset."""
    db_path = get_sniper_db_path()
    if not db_path.exists():
        init_sniper_db()

    conn = sqlite3.connect(str(db_path), timeout=15.0)
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO sniper_signals
            (window_id, asset, open_price, rsi, macd, macd_signal, macd_hist, bb_position,
             vwap_distance, roc, confidence, signal_direction, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                signal.get("window_id", ""),
                signal.get("asset", ""),
                signal.get("open_price", 0),
                signal.get("rsi"),
                signal.get("macd"),
                signal.get("macd_signal"),
                signal.get("macd_hist"),
                signal.get("bb_position"),
                signal.get("vwap_distance"),
                signal.get("roc"),
                signal.get("confidence", 0),
                signal.get("signal_direction", ""),
                signal.get("timestamp", ""),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def insert_sniper_trade(trade: dict[str, Any]) -> int:
    """Insert sniper trade. Returns row id."""
    db_path = get_sniper_db_path()
    if not db_path.exists():
        init_sniper_db()

    conn = sqlite3.connect(str(db_path), timeout=15.0)
    try:
        cur = conn.execute(
            """
            INSERT INTO sniper_trades
            (window_id, asset, direction, entry_time, entry_price, exit_time, exit_price,
             size_usdc, pnl, outcome, entry_token_price, exit_token_price)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                trade.get("window_id", ""),
                trade.get("asset", ""),
                trade.get("direction", ""),
                trade.get("entry_time", ""),
                trade.get("entry_price", 0),
                trade.get("exit_time"),
                trade.get("exit_price"),
                trade.get("size_usdc", 0),
                trade.get("pnl"),
                trade.get("outcome"),
                trade.get("entry_token_price"),
                trade.get("exit_token_price"),
            ),
        )
        conn.commit()
        return cur.lastrowid or 0
    finally:
        conn.close()


def update_sniper_trade_exit(
    window_id: str, asset: str, direction: str,
    exit_time: str, exit_price: float, pnl: float | None, outcome: str,
) -> None:
    """Update sniper trade with exit info."""
    db_path = get_sniper_db_path()
    if not db_path.exists():
        return

    conn = sqlite3.connect(str(db_path), timeout=15.0)
    try:
        conn.execute(
            """
            UPDATE sniper_trades
            SET exit_time = ?, exit_price = ?, pnl = ?, outcome = ?, exit_token_price = ?
            WHERE window_id = ? AND asset = ? AND direction = ? AND exit_time IS NULL
            """,
            (exit_time, exit_price, pnl, outcome, exit_price, window_id, asset, direction)
        )
        conn.commit()
    finally:
        conn.close()


def get_recent_sniper_trades(limit: int = 200) -> list[dict[str, Any]]:
    """Get recent sniper trades for dashboard. Returns list of dicts."""
    db_path = get_sniper_db_path()
    if not db_path.exists():
        return []

    conn = sqlite3.connect(str(db_path), timeout=15.0)
    try:
        cur = conn.execute(
            """
            SELECT window_id, asset, direction, entry_time, entry_price, exit_time, exit_price,
                   size_usdc, pnl, outcome, entry_token_price, exit_token_price
            FROM sniper_trades ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        )
        rows = cur.fetchall()
        cols = ["window_id", "asset", "direction", "entry_time", "entry_price", "exit_time", "exit_price",
                "size_usdc", "pnl", "outcome", "entry_token_price", "exit_token_price"]
        return [dict(zip(cols, r)) for r in rows]
    finally:
        conn.close()


def get_sniper_win_rate(asset: str | None = None, limit: int = 100) -> tuple[float, int, int]:
    """
    Get win rate from recent resolved trades for Kelly sizing.
    Returns (win_rate, wins, total).
    """
    db_path = get_sniper_db_path()
    if not db_path.exists():
        return (0.5, 0, 0)

    conn = sqlite3.connect(str(db_path), timeout=15.0)
    try:
        if asset:
            cur = conn.execute(
                """
                SELECT outcome FROM sniper_trades
                WHERE asset = ? AND outcome IS NOT NULL
                ORDER BY id DESC LIMIT ?
                """,
                (asset, limit),
            )
        else:
            cur = conn.execute(
                """
                SELECT outcome FROM sniper_trades
                WHERE outcome IS NOT NULL
                ORDER BY id DESC LIMIT ?
                """,
                (limit,),
            )
        rows = cur.fetchall()
    finally:
        conn.close()

    if not rows:
        return (0.5, 0, 0)
    wins = sum(1 for r in rows if r[0] and str(r[0]).lower() == "win")
    return (wins / len(rows) if rows else 0.5, wins, len(rows))
