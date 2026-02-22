"""CLI entrypoint for Polymarket 15min crypto bot."""

from __future__ import annotations

import asyncio
import logging
import os
import sys

import click
from dotenv import load_dotenv

from src.engine.router import validate_slug_allowlist

load_dotenv()

DASHBOARD_PORT = int(os.getenv("DASHBOARD_PORT", "8000"))

# Show bot activity in terminal
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)

from src.data.coinbase_client import is_configured as coinbase_configured

logger = logging.getLogger(__name__)
if coinbase_configured():
    logger.info("Coinbase CDP configured — using as primary price source")
else:
    logger.info(
        "Coinbase CDP not configured — using Kraken as primary. "
        "Set COINBASE_API_KEY + COINBASE_API_SECRET_FILE to enable."
    )


@click.command()
@click.option(
    "--slug",
    "slug_or_url",
    default=None,
    help="Event slug or Polymarket URL. If omitted, dashboard-only mode (enter slug in the browser).",
)
@click.option(
    "--arb",
    "run_arb",
    is_flag=True,
    default=False,
    help="Run arbitrage strategy on BTC/ETH/SOL/XRP 15min Up or Down markets.",
)
@click.option(
    "--sniper",
    "run_sniper",
    is_flag=True,
    default=False,
    help="Run sniper strategy alongside arb (or use SNIPER_ENABLED=true).",
)
@click.option(
    "--dashboard/--no-dashboard",
    default=True,
    help="Start local dashboard server (only when --slug or --arb is provided)",
)
@click.option(
    "--test-trade",
    is_flag=True,
    default=False,
    help="Place one $10 paper arb + one $10 paper sniper on BTC at startup to verify execution pipeline.",
)
def main(slug_or_url: str | None, run_arb: bool, run_sniper: bool, dashboard: bool, test_trade: bool) -> None:
    """Polymarket 15min crypto Up/Down bot (paper mode by default)."""
    sniper_enabled = run_sniper or (os.getenv("SNIPER_ENABLED", "").lower() in ("true", "1", "yes"))

    if run_arb:
        click.echo("Starting arbitrage bot (4 markets: BTC, ETH, SOL, XRP)")
        if sniper_enabled:
            click.echo("Sniper strategy: ENABLED")
        if dashboard:
            click.echo(f"Dashboard: http://127.0.0.1:{DASHBOARD_PORT}  (Ctrl+C to stop)")
        from src.arb.engine import run_arb_bot
        try:
            asyncio.run(run_arb_bot(start_dashboard=dashboard, sniper_enabled=sniper_enabled, test_trade=test_trade))
        except KeyboardInterrupt:
            click.echo("\nStopping arb bot...")
        return

    if slug_or_url is None:
        # Dashboard-only mode: open localhost:8000 and enter slug in the UI
        from src.ui.dashboard import app
        import uvicorn
        click.echo(f"Dashboard-only mode. Open http://127.0.0.1:{DASHBOARD_PORT} and enter a slug to start the bot.")
        uvicorn.run(app, host="127.0.0.1", port=DASHBOARD_PORT, log_level="info")
        return

    from src.engine.router import extract_slug_from_input

    slug = extract_slug_from_input(slug_or_url)
    if slug is None:
        click.echo(
            f"ERROR: Could not extract slug from '{slug_or_url}'. "
            "Provide a slug (e.g. btc-updown-15m-1771572600) or Polymarket event URL (https://polymarket.com/event/...)",
            err=True,
        )
        sys.exit(1)

    if not validate_slug_allowlist(slug):
        click.echo(
            f"ERROR: Slug '{slug}' is not in allowlist. "
            "Only btc-updown-15m-*, eth-updown-15m-*, sol-updown-15m-*, xrp-updown-15m-* allowed.",
            err=True,
        )
        sys.exit(1)
    click.echo(f"Starting bot for slug: {slug}")
    if dashboard:
        click.echo(f"Dashboard: http://127.0.0.1:{DASHBOARD_PORT}  (Ctrl+C to stop)")
    from src.engine.runner import run_bot
    try:
        asyncio.run(run_bot(slug=slug, start_dashboard=dashboard))
    except KeyboardInterrupt:
        click.echo("\nStopping bot...")


if __name__ == "__main__":
    main()
