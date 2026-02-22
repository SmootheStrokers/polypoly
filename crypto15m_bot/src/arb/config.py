"""Arbitrage config loaded from environment."""

from __future__ import annotations

import os


def load_arb_config() -> dict:
    """Load arb config from env vars."""
    markets_str = os.getenv("ARB_MARKETS", "BTC,ETH,SOL,XRP")
    markets = [s.strip().upper() for s in markets_str.split(",") if s.strip()]
    min_profit = float(os.getenv("ARB_MIN_PROFIT_THRESHOLD", "0.01"))
    # Allow limited negative spread when ARB_AGGRESSIVE_PAPER=true (max 2% loss for liquidity)
    aggressive_paper = (
        os.getenv("ARB_AGGRESSIVE_PAPER", "false").lower() in ("true", "1", "yes")
        and os.getenv("LIVE_TRADING", "false").lower() not in ("true", "1", "yes")
    )
    # Cap at -0.02 (2% max loss) when aggressive; never worse than small loss
    aggressive_cap = float(os.getenv("ARB_AGGRESSIVE_MAX_LOSS", "0.02"))

    return {
        "markets": markets,
        "poll_interval_ms": int(os.getenv("ARB_POLL_INTERVAL_MS", "2000")),
        "min_profit_threshold": max(min_profit, -aggressive_cap) if aggressive_paper else min_profit,
        "auto_reenter": os.getenv("ARB_AUTO_REENTER", "true").lower() in ("true", "1", "yes"),
        "max_trade_size_usdc": float(os.getenv("ARB_MAX_TRADE_SIZE_USDC", "600")),
        "max_loss_pct": float(os.getenv("ARB_MAX_LOSS_PCT", "0.05")),
        "max_consecutive_errors": int(os.getenv("ARB_MAX_CONSECUTIVE_ERRORS", "3")),
        "unresolved_timeout_min": int(os.getenv("ARB_UNRESOLVED_TIMEOUT_MIN", "20")),
        "max_total_exposure_usdc": float(os.getenv("MAX_TOTAL_EXPOSURE_USDC", "2500")),
    }
