"""Sniper strategy config loaded from environment."""

from __future__ import annotations

import os


def load_sniper_config() -> dict:
    """Load sniper config from env vars."""
    return {
        "enabled": os.getenv("SNIPER_ENABLED", "false").lower() in ("true", "1", "yes"),
        "base_size_usdc": float(os.getenv("SNIPER_BASE_SIZE_USDC", "65")),
        "max_size_usdc": float(os.getenv("SNIPER_MAX_SIZE_USDC", "280")),
        "min_confidence": int(os.getenv("SNIPER_MIN_CONFIDENCE", "45")),  # 45 temp for pipeline verification
        "slippage_pct": float(os.getenv("SNIPER_SLIPPAGE_PCT", "0.04")),
        "confidence_boost_tier": int(os.getenv("SNIPER_CONFIDENCE_BOOST_TIER", "75")),
        "early_exit_floor": float(os.getenv("SNIPER_EARLY_EXIT_FLOOR", "0.20")),
        "early_profit_lock": float(os.getenv("SNIPER_EARLY_PROFIT_LOCK", "0.85")),
        "max_entry_minute": int(os.getenv("SNIPER_MAX_ENTRY_MINUTE", "14")),
        "poll_interval_sec": int(os.getenv("SNIPER_POLL_INTERVAL_SEC", "3")),
        "bypass_checks_confidence": int(os.getenv("SNIPER_BYPASS_CHECKS_CONFIDENCE", "55")),
        "markets": [s.strip().upper() for s in os.getenv("ARB_MARKETS", "BTC,ETH,SOL,XRP").split(",") if s.strip()],
    }
