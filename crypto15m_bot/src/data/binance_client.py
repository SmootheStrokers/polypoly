"""Binance public API client for OHLCV and spot prices. No API key required."""

from __future__ import annotations

import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

BINANCE_BASE = "https://api.binance.com/api/v3"
BINANCE_US_BASE = "https://api.binance.us/api/v3"

ASSET_TO_SYMBOL = {
    "BTC": "BTCUSDT",
    "ETH": "ETHUSDT",
    "SOL": "SOLUSDT",
    "XRP": "XRPUSDT",
}


def _symbol(asset: str) -> str:
    """Map asset to Binance symbol."""
    return ASSET_TO_SYMBOL.get(asset.upper(), f"{asset.upper()}USDT")


def _base(use_binance_us: bool) -> str:
    return BINANCE_US_BASE if use_binance_us else BINANCE_BASE


async def fetch_klines(
    asset: str, interval: str = "15m", limit: int = 100, use_binance_us: bool = False
) -> list[list[Any]]:
    """
    Fetch OHLCV klines from Binance (or Binance US when use_binance_us=True).
    Returns list of [open_time, open, high, low, close, volume, ...]
    All prices as strings; convert to float as needed.
    """
    symbol = _symbol(asset)
    base = _base(use_binance_us)
    url = f"{base}/klines"
    params = {"symbol": symbol, "interval": interval, "limit": limit}

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url, params=params)
            resp.raise_for_status()
            return resp.json()
    except Exception as e:
        logger.warning("Binance klines failed for %s: %s", asset, e)
        return []


async def fetch_ticker_price(asset: str, use_binance_us: bool = False) -> float | None:
    """Fetch current spot price from Binance ticker. Returns price or None."""
    symbol = _symbol(asset)
    base = _base(use_binance_us)
    url = f"{base}/ticker/price"
    params = {"symbol": symbol}

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, params=params)
            resp.raise_for_status()
            data = resp.json()
            return float(data.get("price", 0))
    except Exception as e:
        logger.warning("Binance ticker failed for %s: %s", asset, e)
        return None


def klines_to_ohlcv(klines: list[list[Any]]) -> tuple[list[float], list[float], list[float], list[float], list[float]]:
    """
    Convert Binance klines to separate OHLCV lists.
    Binance format: [open_time, open, high, low, close, volume, close_time, ...]
    """
    opens, highs, lows, closes, volumes = [], [], [], [], []
    for k in klines:
        if len(k) >= 6:
            try:
                opens.append(float(k[1]))
                highs.append(float(k[2]))
                lows.append(float(k[3]))
                closes.append(float(k[4]))
                volumes.append(float(k[5]))
            except (TypeError, ValueError):
                pass
    return (opens, highs, lows, closes, volumes)
