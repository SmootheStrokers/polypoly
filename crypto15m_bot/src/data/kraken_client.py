"""Kraken public API client for spot prices and OHLCV. No API key required.
Free, no strict rate limits, no geo-blocks."""

from __future__ import annotations

import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

KRAKEN_BASE = "https://api.kraken.com/0/public"

# Asset -> Kraken pair name for requests
ASSET_TO_PAIR = {
    "BTC": "XBTUSD",
    "ETH": "ETHUSD",
    "SOL": "SOLUSD",
    "XRP": "XRPUSD",
}

# Kraken response pair name -> our asset (for parsing)
PAIR_TO_ASSET = {
    "XXBTZUSD": "BTC",
    "XETHZUSD": "ETH",
    "SOLUSD": "SOL",
    "XRPUSD": "XRP",
}


def _pair(asset: str) -> str:
    """Map asset to Kraken pair."""
    return ASSET_TO_PAIR.get(asset.upper(), f"{asset.upper()}USD")


async def fetch_ticker_prices(assets: list[str]) -> dict[str, float | None]:
    """
    Fetch spot prices for multiple assets in one request.
    Uses Ticker endpoint. Returns {asset: price} with None for failures.
    """
    if not assets:
        return {}
    pairs = [_pair(a) for a in assets]
    url = f"{KRAKEN_BASE}/Ticker"
    params = {"pair": ",".join(pairs)}

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, params=params)
            resp.raise_for_status()
            data = resp.json()
    except Exception as e:
        logger.warning("Kraken ticker failed: %s", e)
        return {a: None for a in assets}

    result = _result_from_ticker(data, assets)
    return result


def _result_from_ticker(data: dict, assets: list[str]) -> dict[str, float | None]:
    """Parse Kraken ticker response. result key varies (XXBTZUSD or pair)."""
    result: dict[str, float | None] = {a: None for a in assets}
    res = data.get("result") or {}
    if data.get("error"):
        return result

    for kraken_pair, ticker in res.items():
        asset = PAIR_TO_ASSET.get(kraken_pair)
        if asset is None:
            continue
        if asset not in result:
            continue
        # c = [last_trade_price, last_trade_volume]
        c = ticker.get("c") if isinstance(ticker, dict) else None
        if c and len(c) >= 1:
            try:
                result[asset] = float(c[0])
            except (TypeError, ValueError):
                pass
    return result


async def fetch_ticker_price(asset: str) -> float | None:
    """Fetch current spot price for one asset."""
    result = await fetch_ticker_prices([asset])
    return result.get(asset)


async def fetch_ohlc(asset: str, interval: int = 15, limit: int = 100) -> list[list[Any]]:
    """
    Fetch OHLCV from Kraken. interval=15 for 15-min candles.
    Returns list of [open_time, open, high, low, close, volume, ...] (Binance-like).
    Kraken format per candle: [time, open, high, low, close, vwap, volume, count]
    """
    pair = _pair(asset)
    url = f"{KRAKEN_BASE}/OHLC"
    params = {"pair": pair, "interval": interval}

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url, params=params)
            resp.raise_for_status()
            data = resp.json()
    except Exception as e:
        logger.warning("Kraken OHLC failed for %s: %s", asset, e)
        return []

    return _parse_ohlc_response(data, pair, limit)


def _parse_ohlc_response(data: dict, pair: str, limit: int) -> list[list[Any]]:
    """Parse Kraken OHLC. result is {pair_name: [[time, o, h, l, c, vwap, vol, count], ...]}."""
    res = data.get("result") or {}
    if data.get("error"):
        return []

    # Kraken returns pair as key; for XBTUSD request, key is often XXBTZUSD
    ohlc_arr = None
    for k, v in res.items():
        if isinstance(v, list):
            ohlc_arr = v
            break

    if not ohlc_arr:
        return []

    result: list[list[Any]] = []
    for bar in ohlc_arr[-limit:]:
        if len(bar) < 8:
            continue
        time_s, o, h, l, c, _vwap, vol, _count = bar[0], bar[1], bar[2], bar[3], bar[4], bar[5], bar[6], bar[7]
        try:
            open_time_ms = int(time_s) * 1000
            result.append([open_time_ms, str(o), str(h), str(l), str(c), str(vol)])
        except (TypeError, ValueError):
            pass
    return result
