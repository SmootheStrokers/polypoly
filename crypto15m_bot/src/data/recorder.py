"""Raw event recorder: ndjson + CSV + session.json."""

from __future__ import annotations

import asyncio
import csv
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

import aiofiles

logger = logging.getLogger(__name__)


class Recorder:
    """Record raw WS messages and structured summary to disk."""

    def __init__(self, run_dir: Path):
        self.run_dir = Path(run_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self._raw_path = self.run_dir / "raw.ndjson"
        self._csv_path = self.run_dir / "summary.csv"
        self._session_path = self.run_dir / "session.json"
        self._csv_headers = [
            "timestamp",
            "event_type",
            "asset_id",
            "best_bid",
            "best_ask",
            "last_trade_price",
            "last_trade_side",
        ]
        self._csv_written = False
        self._csv_lock = asyncio.Lock()

    async def write_raw(self, msg: dict[str, Any]) -> None:
        """Append raw message to raw.ndjson."""
        line = json.dumps(msg) + "\n"
        async with aiofiles.open(self._raw_path, "a") as f:
            await f.write(line)

    async def write_summary_row(
        self,
        event_type: str,
        asset_id: str = "",
        best_bid: float | None = None,
        best_ask: float | None = None,
        last_trade_price: float | None = None,
        last_trade_side: str | None = None,
    ) -> None:
        """Append structured row to summary.csv."""
        row = {
            "timestamp": datetime.utcnow().isoformat(),
            "event_type": event_type,
            "asset_id": asset_id,
            "best_bid": best_bid if best_bid is not None else "",
            "best_ask": best_ask if best_ask is not None else "",
            "last_trade_price": last_trade_price if last_trade_price is not None else "",
            "last_trade_side": last_trade_side or "",
        }
        async with self._csv_lock:
            async with aiofiles.open(self._csv_path, "a", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=self._csv_headers)
                if not self._csv_written:
                    await f.write(",".join(self._csv_headers) + "\n")
                    self._csv_written = True
                await f.write(
                    ",".join(str(row[h]) for h in self._csv_headers) + "\n"
                )

    async def write_session(
        self,
        slug: str,
        market_id: str,
        condition_id: str,
        token_ids: dict[str, str],
        config_snapshot: dict[str, Any],
    ) -> None:
        """Write session metadata to session.json."""
        data = {
            "slug": slug,
            "market_id": market_id,
            "condition_id": condition_id,
            "token_ids": token_ids,
            "start_time": datetime.utcnow().isoformat(),
            "config": config_snapshot,
        }
        async with aiofiles.open(self._session_path, "w") as f:
            await f.write(json.dumps(data, indent=2))
        logger.info("Wrote session.json to %s", self._session_path)

    async def write_settlement(self, pnl_data: dict[str, Any]) -> None:
        """Write paper settlement and PnL to settlement.json."""
        path = self.run_dir / "settlement.json"
        data = {
            "settled_at": datetime.utcnow().isoformat(),
            **pnl_data,
        }
        async with aiofiles.open(path, "w") as f:
            await f.write(json.dumps(data, indent=2))
        logger.info("Wrote settlement.json (PnL: %.2f USD) to %s", pnl_data.get("pnl_usd", 0), path)
