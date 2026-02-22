"""Append-only arb trade log for disk persistence across restarts."""

from __future__ import annotations

import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def get_arb_trades_path() -> Path:
    """Path to arb_trades.jsonl in runs dir."""
    base = Path(__file__).resolve().parent.parent.parent
    return base / "runs" / "arb_trades.jsonl"


def append_arb_trade(trade: dict) -> None:
    """Append a single trade to the arb log. One JSON object per line."""
    path = get_arb_trades_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(trade) + "\n"
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)
    except OSError as e:
        logger.warning("Failed to append arb trade: %s", e)


def read_arb_trades(limit: int = 500) -> list[dict]:
    """Read trades from log, newest first. Returns up to `limit` trades."""
    path = get_arb_trades_path()
    if not path.exists():
        return []
    trades = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    trades.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError as e:
        logger.warning("Failed to read arb trades: %s", e)
        return []
    trades.reverse()  # newest first
    return trades[:limit]
