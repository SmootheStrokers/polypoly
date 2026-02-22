"""REST discovery: markets/events via Gamma API. No auth required."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from src.polymarket.models import GammaMarket

GAMMA_BASE = "https://gamma-api.polymarket.com"

# Cache slug→market for duration of process (slug is static within 15-min window)
_market_by_slug_cache: dict[str, GammaMarket] = {}

# Cache (window_ts, assets) → markets for search_markets_for_arb (refresh only on new window)
_arb_markets_cache: dict[tuple[int, tuple[str, ...]], list[dict[str, Any]]] = {}


def _current_window_ts() -> int:
    """Current 15-min bucket (UTC)."""
    return int(time.time() // 900) * 900


def _update_gamma_last_ok() -> None:
    """Update gamma_last_ok on every successful Gamma API call."""
    try:
        from src.engine.state import get_dashboard_state, set_dashboard_state
        s = get_dashboard_state()
        s["gamma_last_ok"] = datetime.now(timezone.utc).isoformat()
        set_dashboard_state(s)
    except Exception:
        pass


async def fetch_market_by_slug(slug: str) -> GammaMarket:
    """Fetch market metadata by slug. Cached per slug (static within 15-min window)."""
    if slug in _market_by_slug_cache:
        _update_gamma_last_ok()  # Cache hit: still a successful use of Gamma data
        return _market_by_slug_cache[slug]

    url = f"{GAMMA_BASE}/markets"
    params = {"slug": slug}

    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(url, params=params)
        resp.raise_for_status()
        data = resp.json()

    _update_gamma_last_ok()  # Successful HTTP response
    if not data:
        raise ValueError(f"No market found for slug: {slug}")

    # API returns list; take first match
    raw = data[0] if isinstance(data, list) else data
    market = GammaMarket.model_validate(raw)
    _market_by_slug_cache[slug] = market
    return market


ASSET_TO_SLUG_PREFIX = {"BTC": "btc", "ETH": "eth", "SOL": "sol", "XRP": "xrp"}


async def search_markets_for_arb(
    allowed_assets: list[str] | None = None,
) -> list[dict[str, Any]]:
    """
    Discover 15min Up/Down markets by computing current 15min interval slugs
    and fetching each from Gamma API. Cached per 15-min window; re-fetches only
    when the window changes (~1 call per 15 min per market).
    """
    ts = _current_window_ts()
    assets = tuple(sorted((allowed_assets or ["BTC", "ETH", "SOL", "XRP"])))
    cache_key = (ts, assets)

    # Cache hit: same window, same asset set
    if cache_key in _arb_markets_cache:
        _update_gamma_last_ok()  # Successful use of cached Gamma data
        return list(_arb_markets_cache[cache_key])

    # Cache miss: new window or first call — fetch from API
    # Prune stale entries from previous windows
    for key in list(_arb_markets_cache):
        if key[0] != ts:
            del _arb_markets_cache[key]
    results = []

    async with httpx.AsyncClient(timeout=15.0) as client:
        for asset in assets:
            prefix = ASSET_TO_SLUG_PREFIX.get(asset.upper(), asset.lower())
            slug = f"{prefix}-updown-15m-{ts}"
            try:
                resp = await client.get(f"{GAMMA_BASE}/markets", params={"slug": slug})
                resp.raise_for_status()
                data = resp.json()
                _update_gamma_last_ok()  # Successful HTTP response per asset
            except Exception:
                continue
            markets_raw = data if isinstance(data, list) else [data]
            for m in markets_raw:
                if not isinstance(m, dict):
                    continue
                active = m.get("active")
                if active is False:
                    continue
                closed = m.get("closed")
                if closed is True:
                    continue

                condition_id = m.get("conditionId") or m.get("condition_id")
                clob_ids = m.get("clobTokenIds") or m.get("clob_token_ids")
                if isinstance(clob_ids, str):
                    try:
                        token_ids = json.loads(clob_ids)
                    except (json.JSONDecodeError, TypeError):
                        continue
                else:
                    token_ids = clob_ids or []

                outcomes = m.get("outcomes")
                if isinstance(outcomes, str):
                    try:
                        outcomes = json.loads(outcomes)
                    except (json.JSONDecodeError, TypeError):
                        outcomes = []
                outcomes = outcomes or ["Up", "Down"]

                if len(token_ids) != 2 or len(outcomes) != 2:
                    continue

                up_token = down_token = None
                for i, o in enumerate(outcomes):
                    if str(o).lower() == "up":
                        up_token = token_ids[i] if i < len(token_ids) else None
                    elif str(o).lower() == "down":
                        down_token = token_ids[i] if i < len(token_ids) else None

                if not up_token or not down_token:
                    continue

                results.append({
                    "conditionId": condition_id,
                    "tokenIds": {"yes": up_token, "no": down_token},
                    "question": m.get("question", ""),
                    "startDate": m.get("startDate") or m.get("start_date"),
                    "endDate": m.get("endDate") or m.get("end_date"),
                    "slug": m.get("slug", ""),
                    "id": m.get("id", ""),
                })
                break  # One market per asset

    _arb_markets_cache[cache_key] = results
    # gamma_last_ok already updated per successful asset fetch above
    return results
