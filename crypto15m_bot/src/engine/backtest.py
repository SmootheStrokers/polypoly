"""Offline replay runner. Replays raw.ndjson into strategy engine."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path

# Ensure project root is on path when run as script
if __name__ == "__main__":
    _root = Path(__file__).resolve().parent.parent.parent
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))

import click

from src.data.replayer import replay_raw_ndjson

logger = logging.getLogger(__name__)


@click.command()
@click.option(
    "--run_dir",
    required=True,
    type=click.Path(exists=True, path_type=Path),
    help="Path to run directory (e.g. ./runs/btc-updown-15m-1771570800_2024-01-15T10-30-00)",
)
def main(run_dir: Path) -> None:
    """Replay recorded run and produce trades.csv + metrics.json."""
    run_dir = Path(run_dir)
    raw_path = run_dir / "raw.ndjson"
    session_path = run_dir / "session.json"

    if not raw_path.exists():
        click.echo(f"ERROR: {raw_path} not found", err=True)
        sys.exit(1)

    asyncio.run(_run_backtest(run_dir, raw_path, session_path))


async def _run_backtest(run_dir: Path, raw_path: Path, session_path: Path) -> None:
    """Execute backtest: replay events, collect fills, write outputs."""
    trades: list[dict] = []
    events_count = 0
    fills_count = 0
    total_edge = 0.0
    edge_count = 0
    max_exposure = 0.0
    position = 0.0

    # Load session for fee/tick info if available
    fee_bps = 2000  # default
    tick_size = 0.01
    if session_path.exists():
        with open(session_path) as f:
            session = json.load(f)
            cfg = session.get("config", {})
            strat = cfg.get("strategy", {})
            # Infer from market if present; use defaults
            tick_size = 0.001  # common for crypto 15m

    async for msg in replay_raw_ndjson(run_dir):
        events_count += 1
        msg_type = msg.get("event_type") or msg.get("type") or ""
        # Simulate: on last_trade_price we could record a "fill" if we had open orders
        # For minimal backtest we just count events and produce metrics
        if msg_type == "last_trade_price":
            fills_count += 1
            price = float(msg.get("price", 0))
            size = float(msg.get("size", 0))
            trades.append({"event_type": msg_type, "price": price, "size": size})
            position += size
            max_exposure = max(max_exposure, abs(position))

        if msg_type in ("best_bid_ask", "price_change") and "best_ask" in msg:
            # Could compute edge from best_ask if we had both tokens
            pass

    # Aggregate metrics
    avg_edge = total_edge / edge_count if edge_count > 0 else 0.0

    metrics = {
        "events_count": events_count,
        "fills_count": fills_count,
        "trades_count": len(trades),
        "avg_edge": avg_edge,
        "max_exposure": max_exposure,
        "fee_bps": fee_bps,
    }

    # Write trades.csv
    trades_path = run_dir / "trades.csv"
    with open(trades_path, "w") as f:
        f.write("event_type,price,size\n")
        for t in trades:
            f.write(f"{t.get('event_type', '')},{t.get('price', '')},{t.get('size', '')}\n")
    click.echo(f"Wrote {trades_path}")

    # Write metrics.json
    metrics_path = run_dir / "metrics.json"
    with open(metrics_path, "w") as f:
        json.dump(metrics, f, indent=2)
    click.echo(f"Wrote {metrics_path}")


if __name__ == "__main__":
    main()
