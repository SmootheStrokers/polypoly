"""CoinGecko public API client for spot prices. No API key required.
Used as last-resort fallback only. Strict rate limiting: min 10s between requests,
60s backoff on 429, stale cache up to 30s."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

logger = logging.getLogger(__name__)

COINGECKO_BASE = "https://api.coingecko.com/api/v3"

ASSET_TO_ID = {
    "BTC": "bitcoin",
    "ETH": "ethereum",
    "SOL": "solana",
    "XRP": "ripple",
}

# Rate limiting: min 10s between ANY CoinGecko request
_MIN_INTERVAL_SEC = 10.0
# On 429, back off 60s before retrying
_429_BACKOFF_SEC = 60.0
# Serve stale data up to 30s old rather than hammer when rate limited
_STALE_CACHE_SEC = 30.0

_lock = asyncio.Lock()
_last_request_time: float = 0.0
_429_until: float = 0.0

# Stale cache: {cache_key: (timestamp, data)}
_ticker_cache: dict[str, tuple[float, dict[str, float | None]]] = {}
_ohlc_cache: dict[str, tuple[float, list[list[float]]]] = {}


def _coingecko_id(asset: str) -> str:
    """Map asset to CoinGecko coin id."""
    return ASSET_TO_ID.get(asset.upper(), asset.lower())


async def _acquire_rate_limit() -> None:
    """Wait until we can make a request (min interval + 429 backoff). Caller holds lock."""
    global _429_until
    now = time.monotonic()
    if now < _429_until:
        wait = _429_until - now
        logger.info("CoinGecko: backing off %.0fs after 429", wait)
        await asyncio.sleep(wait)
    elapsed = now - _last_request_time
    if elapsed < _MIN_INTERVAL_SEC:
        await asyncio.sleep(_MIN_INTERVAL_SEC - elapsed)


async def fetch_ticker_price(asset: str) -> float | None:
    """Fetch current spot price from CoinGecko. Returns price or None."""
    result = await fetch_ticker_prices([asset])
    return result.get(asset)


async def fetch_ticker_prices(assets: list[str]) -> dict[str, float | None]:
    """
    Fetch spot prices for multiple assets in one request.
    Uses shared rate limiter. Returns stale cache (up to 30s) if rate limited.
    """
    if not assets:
        return {}

    cache_key = ",".join(sorted(assets))
    now = time.monotonic()

    # Check stale cache first (no lock needed for read)
    if cache_key in _ticker_cache:
        ts, data = _ticker_cache[cache_key]
        if now - ts <= _STALE_CACHE_SEC:
            logger.debug("CoinGecko ticker cache hit (stale ok) for %s", cache_key)
            return data.copy()

    async with _lock:
        await _acquire_rate_limit()
        global _last_request_time, _429_until
        ids = [_coingecko_id(a) for a in assets]
        asset_to_id = {a: _coingecko_id(a) for a in assets}
        url = f"{COINGECKO_BASE}/simple/price"
        params = {"ids": ",".join(ids), "vs_currencies": "usd"}

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(url, params=params)
                _last_request_time = time.monotonic()

                if resp.status_code == 429:
                    _429_until = time.monotonic() + _429_BACKOFF_SEC
                    logger.warning("CoinGecko 429 rate limited, backing off %ds", int(_429_BACKOFF_SEC))
                    if cache_key in _ticker_cache:
                        ts, data = _ticker_cache[cache_key]
                        logger.info("CoinGecko: serving stale ticker cache (%.0fs old)", now - ts)
                        return data.copy()
                    return {a: None for a in assets}

                resp.raise_for_status()
                data = resp.json()
                result = {}
                for a in assets:
                    cg_id = asset_to_id[a]
                    price = data.get(cg_id, {}).get("usd") if cg_id in data else None
                    result[a] = float(price) if price is not None else None
                _ticker_cache[cache_key] = (time.monotonic(), result.copy())
                return result
        except Exception as e:
            logger.warning("CoinGecko ticker failed: %s", e)
            if cache_key in _ticker_cache:
                ts, data = _ticker_cache[cache_key]
                logger.info("CoinGecko: serving stale ticker cache on error (%.0fs old)", now - ts)
                return data.copy()
            return {a: None for a in assets}


async def fetch_ohlc(asset: str, days: str | int = "7") -> list[list[float]]:
    """
    Fetch OHLC from CoinGecko. days must be one of: 1, 7, 14, 30, 90, 180, 365, max.
    Returns list of [timestamp_ms, open, high, low, close] per candle.
    Uses shared rate limiter. Returns stale cache (up to 30s) if rate limited.
    """
    cg_id = _coingecko_id(asset)
    cache_key = f"{cg_id}:{days}"
    now = time.monotonic()

    # Check stale cache first
    if cache_key in _ohlc_cache:
        ts, data = _ohlc_cache[cache_key]
        if now - ts <= _STALE_CACHE_SEC:
            logger.debug("CoinGecko OHLC cache hit (stale ok) for %s", asset)
            return data

    async with _lock:
        await _acquire_rate_limit()
        global _last_request_time, _429_until
        url = f"{COINGECKO_BASE}/coins/{cg_id}/ohlc"
        params = {"vs_currency": "usd", "days": str(days)}

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(url, params=params)
                _last_request_time = time.monotonic()

                if resp.status_code == 429:
                    _429_until = time.monotonic() + _429_BACKOFF_SEC
                    logger.warning("CoinGecko 429 rate limited, backing off %ds", int(_429_BACKOFF_SEC))
                    if cache_key in _ohlc_cache:
                        ts, data = _ohlc_cache[cache_key]
                        logger.info("CoinGecko: serving stale OHLC cache (%.0fs old)", now - ts)
                        return data
                    return []

                resp.raise_for_status()
                data = resp.json()
                _ohlc_cache[cache_key] = (time.monotonic(), data)
                return data
        except Exception as e:
            logger.warning("CoinGecko OHLC failed for %s: %s", asset, e)
            if cache_key in _ohlc_cache:
                ts, data = _ohlc_cache[cache_key]
                logger.info("CoinGecko: serving stale OHLC cache on error (%.0fs old)", now - ts)
                return data
            return []
