"""CLOB REST API for orderbook fetching (used by arb strategy)."""

from __future__ import annotations

import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

CLOB_BASE = "https://clob.polymarket.com"


async def fetch_orderbooks(token_ids: list[str]) -> list[dict[str, Any]]:
    """
    Fetch orderbooks for multiple token IDs via POST /books.
    Returns list of OrderBookSummary dicts.
    """
    if not token_ids:
        return []

    payload = [{"token_id": tid} for tid in token_ids]
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(f"{CLOB_BASE}/books", json=payload)
            resp.raise_for_status()
            return resp.json()
    except Exception as e:
        logger.warning("CLOB fetch_orderbooks failed: %s", e)
        raise


def _price_from_level(level: Any) -> float | None:
    """Extract price from bid/ask level (dict or list)."""
    if isinstance(level, dict):
        price = level.get("price")
    elif isinstance(level, (list, tuple)) and len(level) >= 1:
        price = level[0]
    else:
        return None
    try:
        return float(price)
    except (TypeError, ValueError):
        return None


def best_ask_from_book(book: dict[str, Any]) -> float | None:
    """Extract best ask price from OrderBookSummary. Returns None if no asks."""
    asks = book.get("asks") or []
    if not asks:
        return None
    return _price_from_level(asks[0])


def best_bid_from_book(book: dict[str, Any]) -> float | None:
    """Extract best bid price from OrderBookSummary. Returns None if no bids."""
    bids = book.get("bids") or []
    if not bids:
        return None
    return _price_from_level(bids[0])
