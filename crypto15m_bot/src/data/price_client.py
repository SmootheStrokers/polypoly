"""Unified price client: Binance US / Kraken / CoinGecko with fallback chain.
Single shared ticker cache (5s TTL), one background refresher, OHLCV window caching."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any

from src.data.binance_client import fetch_klines as _binance_klines
from src.data.binance_client import fetch_ticker_price as _binance_ticker
from src.data.binance_client import klines_to_ohlcv
from src.data.coingecko_client import fetch_ohlc as _coingecko_ohlc
from src.data.coingecko_client import fetch_ticker_price as _coingecko_ticker
from src.data.coingecko_client import fetch_ticker_prices as _coingecko_ticker_prices
from src.data.kraken_client import fetch_ohlc as _kraken_ohlc
from src.data.kraken_client import fetch_ticker_prices as _kraken_ticker_prices

logger = logging.getLogger(__name__)

# 15-min window in seconds
_WINDOW_SEC = 900

# Ticker cache: 5s TTL, single background task refreshes only
_TICKER_CACHE_TTL = 5.0
_TICKER_REFRESH_INTERVAL = 5.0
_TICKER_ASSETS = ["BTC", "ETH", "SOL", "XRP"]


def _get_source_order() -> list[str]:
    """Priority: PRICE_SOURCE env. Default: kraken, binance_us, coingecko (Kraken primary, no geo-blocks)."""
    src = (os.getenv("PRICE_SOURCE") or "").strip().lower()
    default_order = ["kraken", "binance_us", "coingecko"]
    if not src or src not in ("binance_us", "kraken", "coingecko"):
        return default_order
    # Put chosen source first, then others
    others = [s for s in default_order if s != src]
    return [src] + others


def _coingecko_to_binance_klines(cg_ohlc: list[list[float]]) -> list[list[Any]]:
    """Convert CoinGecko [[ts, o, h, l, c], ...] to Binance-like [open_time, o, h, l, c, volume]."""
    result: list[list[Any]] = []
    for bar in cg_ohlc:
        if len(bar) < 5:
            continue
        open_time = int(bar[0])
        o, h, l, c = float(bar[1]), float(bar[2]), float(bar[3]), float(bar[4])
        result.append([open_time, str(o), str(h), str(l), str(c), "0"])
    return result


class PriceClient:
    """
    Singleton price client with:
    - Shared ticker cache: 5s TTL, one background task calls Kraken/etc every 5s
    - All ticker reads go through cache only (no direct API calls)
    - OHLCV cache: one fetch per 15-min window per asset
    """

    _instance: "PriceClient | None" = None

    def __init__(self) -> None:
        self._source_order = _get_source_order()
        self._current_source: str | None = None
        self._ticker_cache: dict[str, tuple[float, float | None]] = {}  # asset -> (stored_ts, price)
        self._ticker_cache_lock = asyncio.Lock()
        self._ticker_refresh_task: asyncio.Task[None] | None = None
        self._ticker_first_refresh_done: asyncio.Event | None = None  # set after first refresh
        self._ohlc_cache: dict[tuple[str, int], tuple[float, list[list[Any]]]] = {}
        self._ohlc_cache_ttl = _WINDOW_SEC  # Cache for full 15-min window
        self._log_source_on_next = True

    @classmethod
    def get_instance(cls) -> "PriceClient":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def _log_source(self, source: str) -> None:
        if self._log_source_on_next or self._current_source != source:
            logger.info("Price source: %s", source)
            self._current_source = source
            self._log_source_on_next = False

    def _switch_source(self, from_src: str, to_src: str, reason: str) -> None:
        logger.info("%s failed, switching to %s: %s", from_src, to_src, reason)
        self._current_source = to_src

    async def _ticker_from_binance_us(self, assets: list[str]) -> dict[str, float | None]:
        result: dict[str, float | None] = {}
        for a in assets:
            p = await _binance_ticker(a, use_binance_us=True)
            result[a] = p
        return result

    async def _ticker_from_kraken(self, assets: list[str]) -> dict[str, float | None]:
        return await _kraken_ticker_prices(assets)

    async def _ticker_from_coingecko(self, assets: list[str]) -> dict[str, float | None]:
        return await _coingecko_ticker_prices(assets)

    async def _ticker_refresh_loop(self) -> None:
        """Single background task: refresh ticker cache every 5s. ONLY place that calls Kraken/etc."""
        first_done = self._ticker_first_refresh_done
        while True:
            try:
                result = await self._fetch_ticker_prices_impl(_TICKER_ASSETS)
                now = time.monotonic()
                async with self._ticker_cache_lock:
                    for a, p in result.items():
                        self._ticker_cache[a] = (now, p)
                if first_done:
                    first_done.set()
                    first_done = None
                logger.debug("Ticker cache refreshed: %s", {a: p for a, p in result.items() if p is not None})
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning("Ticker refresh failed: %s", e)
            await asyncio.sleep(_TICKER_REFRESH_INTERVAL)

    def _ensure_ticker_refresh_task(self) -> None:
        """Start the background refresh task if not already running."""
        if self._ticker_refresh_task is not None and not self._ticker_refresh_task.done():
            return
        self._ticker_first_refresh_done = asyncio.Event()
        self._ticker_refresh_task = asyncio.create_task(self._ticker_refresh_loop())
        logger.info("Ticker refresh task started (interval=%.0fs)", _TICKER_REFRESH_INTERVAL)

    async def fetch_ticker_prices(self, assets: list[str]) -> dict[str, float | None]:
        """Read ticker prices from shared cache only. Never calls Kraken directly."""
        if not assets:
            return {}

        self._ensure_ticker_refresh_task()

        # On cold start, wait up to 8s for first refresh
        ev = self._ticker_first_refresh_done
        if ev is not None and not ev.is_set():
            try:
                await asyncio.wait_for(ev.wait(), timeout=8.0)
            except asyncio.TimeoutError:
                pass

        now = time.monotonic()
        result: dict[str, float | None] = {}
        async with self._ticker_cache_lock:
            for a in assets:
                entry = self._ticker_cache.get(a)
                if entry:
                    ts, price = entry
                    if now - ts < _TICKER_CACHE_TTL:
                        result[a] = price
                    else:
                        result[a] = price  # stale ok, return last known
                else:
                    result[a] = None
        return result

    async def _fetch_ticker_prices_impl(self, assets: list[str]) -> dict[str, float | None]:
        """Try each source in order until success. Called ONLY by _ticker_refresh_loop."""
        from src.data.coinbase_client import (
            is_configured as coinbase_configured,
            fetch_spot_prices as coinbase_fetch_prices,
        )
        if coinbase_configured():
            try:
                prices = await coinbase_fetch_prices(assets)
                if all(v is not None for v in prices.values()):
                    return prices
                kraken_prices = await _kraken_ticker_prices(assets)
                return {a: prices.get(a) or kraken_prices.get(a) for a in assets}
            except Exception as e:
                logger.warning("Coinbase price fetch failed, falling back: %s", e)
        for src in self._source_order:
            try:
                self._log_source(src)
                if src == "binance_us":
                    result = await self._ticker_from_binance_us(assets)
                elif src == "kraken":
                    result = await _kraken_ticker_prices(assets)
                else:
                    result = await _coingecko_ticker_prices(assets)

                if any(result.get(a) is not None for a in assets):
                    try:
                        from datetime import datetime, timezone
                        from src.engine.state import get_dashboard_state, set_dashboard_state
                        st = get_dashboard_state()
                        st["kraken_last_ok"] = datetime.now(timezone.utc).isoformat()
                        set_dashboard_state(st)
                    except Exception:
                        pass
                    return result
                if src != self._source_order[-1]:
                    next_src = self._source_order[self._source_order.index(src) + 1]
                    self._switch_source(src, next_src, "no data returned")
            except Exception as e:
                if src != self._source_order[-1]:
                    next_src = self._source_order[self._source_order.index(src) + 1]
                    self._switch_source(src, next_src, str(e))
                continue
        return {a: None for a in assets}

    async def fetch_ticker_price(self, asset: str) -> float | None:
        """Read single ticker from shared cache. Never calls Kraken directly."""
        result = await self.fetch_ticker_prices([asset])
        return result.get(asset)

    def _current_15m_window_start(self) -> int:
        """Unix timestamp of current 15-min window start."""
        return int(time.time() // _WINDOW_SEC) * _WINDOW_SEC

    async def fetch_klines(
        self, asset: str, interval: str = "15m", limit: int = 100
    ) -> list[list[Any]]:
        """
        Fetch OHLCV. Cached per (asset, window_start) for full 15-min window.
        Only fetches once per window per asset.
        """
        if interval != "15m":
            return await self._fetch_klines_uncached(asset, interval, limit)

        window_start = self._current_15m_window_start()
        cache_key = (asset, window_start)
        now = time.time()

        if cache_key in self._ohlc_cache:
            ts, klines = self._ohlc_cache[cache_key]
            if now - ts < self._ohlc_cache_ttl:
                logger.debug("OHLC cache hit for %s window %d", asset, window_start)
                return klines[-limit:] if len(klines) > limit else klines

        klines = await self._fetch_klines_uncached(asset, interval, limit)
        if klines:
            self._ohlc_cache[cache_key] = (now, klines)
        return klines

    async def _fetch_klines_uncached(
        self, asset: str, interval: str, limit: int
    ) -> list[list[Any]]:
        """Try each source for OHLC until success."""
        from src.data.coinbase_client import (
            is_configured as coinbase_configured,
            fetch_candles as coinbase_fetch_candles,
            candles_to_ohlcv,
        )
        if coinbase_configured():
            try:
                candles = await coinbase_fetch_candles(asset, "FIFTEEN_MINUTE", limit)
                if candles:
                    opens, highs, lows, closes, volumes = candles_to_ohlcv(candles)
                    return [
                        [int(c["start"]), opens[i], highs[i],
                         lows[i], closes[i], volumes[i]]
                        for i, c in enumerate(candles)
                    ]
            except Exception as e:
                logger.warning("Coinbase klines failed, falling back: %s", e)
        for src in self._source_order:
            try:
                self._log_source(src)
                if src == "binance_us":
                    result = await _binance_klines(asset, interval, limit, use_binance_us=True)
                elif src == "kraken":
                    result = await _kraken_ohlc(asset, interval=15, limit=limit)
                else:
                    cg_raw = await _coingecko_ohlc(asset, days="7")
                    if not cg_raw:
                        continue
                    result = _coingecko_to_binance_klines(cg_raw)
                    result = result[-limit:] if len(result) > limit else result

                if result:
                    return result
                if src != self._source_order[-1]:
                    next_src = self._source_order[self._source_order.index(src) + 1]
                    self._switch_source(src, next_src, "no OHLC data")
            except Exception as e:
                if src != self._source_order[-1]:
                    next_src = self._source_order[self._source_order.index(src) + 1]
                    self._switch_source(src, next_src, str(e))
                continue
        return []


# Global singleton
_client: PriceClient | None = None


def _client_get() -> PriceClient:
    global _client
    if _client is None:
        _client = PriceClient.get_instance()
        order = _get_source_order()
        logger.info("Price client initialized, source order: %s", order)
    return _client


async def fetch_ticker_price(asset: str) -> float | None:
    """Fetch current spot price. Uses shared PriceClient with dedup."""
    return await _client_get().fetch_ticker_price(asset)


async def fetch_ticker_prices(assets: list[str]) -> dict[str, float | None]:
    """Batch fetch spot prices. Deduplicates, uses fallback chain."""
    return await _client_get().fetch_ticker_prices(assets)


async def fetch_klines(asset: str, interval: str = "15m", limit: int = 100) -> list[list[Any]]:
    """Fetch OHLCV. Cached per 15-min window per asset."""
    return await _client_get().fetch_klines(asset, interval, limit)


__all__ = ["fetch_ticker_price", "fetch_ticker_prices", "fetch_klines", "klines_to_ohlcv", "PriceClient"]
