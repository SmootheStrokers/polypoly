"""
Coinbase Advanced Trade API client.
Uses JWT authentication (ES256) as required by CDP API keys.
Provides spot prices, OHLCV candles, and 24h stats.
Falls back gracefully if credentials not configured.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_jwt_error_logged = False

COINBASE_API_BASE = "https://api.coinbase.com"

# Assets not on Coinbase (e.g. BNB) — skip 24h stats to avoid 404 noise
COINBASE_UNSUPPORTED: frozenset[str] = frozenset({"BNB"})

# Rate limit: Coinbase public API ~10 req/s. Each asset = 2 calls (24h stats + candles).
_COINBASE_BATCH_SIZE = 3   # Max assets per batch (~6 req)
_COINBASE_BATCH_DELAY = 0.6  # Seconds between batches

ASSET_TO_PRODUCT: dict[str, str] = {
    "BTC":   "BTC-USD",
    "ETH":   "ETH-USD",
    "SOL":   "SOL-USD",
    "XRP":   "XRP-USD",
    "DOGE":  "DOGE-USD",
    "AVAX":  "AVAX-USD",
    "LINK":  "LINK-USD",
    "MATIC": "POL-USD",   # Coinbase renamed MATIC → POL
    "BNB":   "BNB-USD",   # Not on Coinbase; fetch_24h_stats skips via COINBASE_UNSUPPORTED
    "ADA":   "ADA-USD",
    "DOT":   "DOT-USD",
    "ATOM":  "ATOM-USD",
    "UNI":   "UNI-USD",
    "LTC":   "LTC-USD",
    "XLM":   "XLM-USD",
    "ALGO":  "ALGO-USD",
    "NEAR":  "NEAR-USD",
    "FIL":   "FIL-USD",
    "ICP":   "ICP-USD",
    "AAVE":  "AAVE-USD",
    "ETC":   "ETC-USD",
    "XTZ":   "XTZ-USD",
    "SAND":  "SAND-USD",
    "MANA":  "MANA-USD",
    "CRV":   "CRV-USD",
    "APT":   "APT-USD",
    "ARB":   "ARB-USD",
    "OP":    "OP-USD",
    "INJ":   "INJ-USD",
    "SEI":   "SEI-USD",
}

GRANULARITY_SECONDS: dict[str, int] = {
    "ONE_MINUTE":     60,
    "FIVE_MINUTE":    300,
    "FIFTEEN_MINUTE": 900,
    "THIRTY_MINUTE":  1800,
    "ONE_HOUR":       3600,
    "ONE_DAY":        86400,
}


def _load_credentials() -> tuple[str, str]:
    api_key = os.getenv("COINBASE_API_KEY", "").strip()
    if not api_key:
        return "", ""

    secret_file = os.getenv("COINBASE_API_SECRET_FILE", "").strip()
    if secret_file:
        try:
            with open(secret_file) as f:
                raw = f.read()
            # Normalize: replace literal \n with real newlines
            private_key = raw.replace("\\n", "\n").strip()
            if not private_key.startswith("-----BEGIN"):
                logger.error(
                    "Coinbase private key does not start with "
                    "'-----BEGIN'. Check coinbase_secret.pem for "
                    "formatting issues — ensure it contains real "
                    "newlines, not literal \\n characters."
                )
                return "", ""
            return api_key, private_key
        except FileNotFoundError:
            logger.warning(
                "COINBASE_API_SECRET_FILE '%s' not found", secret_file
            )
            return "", ""

    private_key = os.getenv("COINBASE_API_SECRET", "").strip()
    if private_key:
        private_key = private_key.replace("\\n", "\n")
        if not private_key.startswith("-----BEGIN"):
            logger.error(
                "Coinbase private key does not start with "
                "'-----BEGIN'. Check COINBASE_API_SECRET for "
                "formatting issues — ensure it contains real "
                "newlines, not literal \\n characters."
            )
            return "", ""
        return api_key, private_key

    logger.warning(
        "COINBASE_API_KEY set but no secret found. "
        "Set COINBASE_API_SECRET_FILE or COINBASE_API_SECRET."
    )
    return "", ""


def _make_jwt(
    api_key: str, private_key_pem: str, method: str, path: str
) -> str | None:
    global _jwt_error_logged
    try:
        import jwt as pyjwt
        now = int(time.time())
        payload = {
            "sub": api_key,
            "iss": "coinbase-cloud",
            "nbf": now,
            "exp": now + 120,
            # Must include full path + query string exactly as sent
            "uri": f"{method.upper()} api.coinbase.com{path}",
        }
        headers = {"kid": api_key, "nonce": str(now)}
        token = pyjwt.encode(
            payload,
            private_key_pem,
            algorithm="ES256",
            headers=headers,
        )
        return token if isinstance(token, str) else token.decode("utf-8")
    except ImportError:
        logger.error(
            "PyJWT not installed. Run: pip install PyJWT cryptography"
        )
        return None
    except Exception as e:
        if not _jwt_error_logged:
            logger.error(
                "JWT generation failed (will not repeat): %s", e
            )
            _jwt_error_logged = True
        return None


def _get_auth_headers(method: str, path: str) -> dict[str, str]:
    """path must include query string if present e.g.
    /api/v3/brokerage/products/BTC-USD/candles?start=X&end=Y&granularity=Z
    """
    api_key, private_key = _load_credentials()
    if not api_key or not private_key:
        return {}
    token = _make_jwt(api_key, private_key, method, path)
    if not token:
        return {}
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }


def is_configured() -> bool:
    api_key, _ = _load_credentials()
    return bool(api_key)


def _update_health_ts() -> None:
    try:
        from src.engine.state import get_dashboard_state, set_dashboard_state
        s = get_dashboard_state()
        s["coinbase_last_ok"] = datetime.now(timezone.utc).isoformat()
        set_dashboard_state(s)
    except Exception:
        pass


async def fetch_spot_price(asset: str) -> float | None:
    product_id = ASSET_TO_PRODUCT.get(asset.upper())
    if not product_id:
        return None
    path = f"/api/v3/brokerage/products/{product_id}"
    headers = _get_auth_headers("GET", path)
    if not headers:
        return None
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.get(COINBASE_API_BASE + path, headers=headers)
            if r.status_code == 200:
                data = r.json()
                price = data.get("price")
                if price:
                    _update_health_ts()
                    return float(price)
            else:
                logger.warning(
                    "Coinbase spot %s: HTTP %d — %s",
                    asset, r.status_code, r.text[:200],
                )
    except Exception as e:
        logger.warning("Coinbase spot fetch failed for %s: %s", asset, e)
    return None


async def fetch_spot_prices(
    assets: list[str],
) -> dict[str, float | None]:
    results = await asyncio.gather(
        *[fetch_spot_price(a) for a in assets],
        return_exceptions=True,
    )
    return {
        asset: (r if not isinstance(r, Exception) else None)
        for asset, r in zip(assets, results)
    }


async def fetch_candles(
    asset: str,
    granularity: str = "FIFTEEN_MINUTE",
    limit: int = 60,
) -> list[dict[str, Any]] | None:
    product_id = ASSET_TO_PRODUCT.get(asset.upper())
    if not product_id:
        return None
    seconds = GRANULARITY_SECONDS.get(granularity, 900)
    end_ts = int(time.time())
    start_ts = end_ts - (seconds * min(limit, 300))
    path = (
        f"/api/v3/brokerage/market/products/{product_id}/candles"
        f"?start={start_ts}&end={end_ts}&granularity={granularity}"
    )
    for attempt in range(3):
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                r = await client.get(COINBASE_API_BASE + path)
                if r.status_code == 200:
                    candles = r.json().get("candles", [])
                    _update_health_ts()
                    return list(reversed(candles))  # oldest → newest
                if r.status_code == 429 and attempt < 2:
                    delay = int(r.headers.get("Retry-After", 5)) or 5
                    await asyncio.sleep(delay)
                    continue
                logger.warning("Coinbase candles %s: HTTP %d", asset, r.status_code)
                return None
        except Exception as e:
            logger.warning("Coinbase candles failed for %s: %s", asset, e)
            if attempt < 2:
                await asyncio.sleep(2)
    return None


def _parse_pct(val: Any) -> float:
    """Parse percentage string like '9.43%' or numeric to float."""
    if val is None:
        return 0.0
    s = str(val).strip().rstrip("%")
    try:
        return float(s)
    except (TypeError, ValueError):
        return 0.0


def candles_to_ohlcv(
    candles: list[dict],
) -> tuple[list, list, list, list, list]:
    opens   = [float(c["open"])   for c in candles]
    highs   = [float(c["high"])   for c in candles]
    lows    = [float(c["low"])    for c in candles]
    closes  = [float(c["close"])  for c in candles]
    volumes = [float(c["volume"]) for c in candles]
    return opens, highs, lows, closes, volumes


async def fetch_24h_stats(asset: str) -> dict[str, Any] | None:
    if asset.upper() in COINBASE_UNSUPPORTED:
        return None
    product_id = ASSET_TO_PRODUCT.get(asset.upper())
    if not product_id:
        return None
    path = f"/api/v3/brokerage/market/products/{product_id}"
    for attempt in range(3):
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.get(COINBASE_API_BASE + path)
                if r.status_code == 200:
                    d = r.json()
                    _update_health_ts()
                    pct_raw = d.get("price_percentage_change_24h")
                    vol_raw = d.get("volume_24h") or d.get("base_volume_24h")
                    return {
                        "price":          float(d.get("price") or 0),
                        "change_24h_pct": _parse_pct(pct_raw),
                        "volume_24h":     float(vol_raw or 0),
                        "high_24h":       float(d.get("high_24h") or 0),
                        "low_24h":        float(d.get("low_24h") or 0),
                    }
                if r.status_code == 404:
                    logger.debug("Coinbase 24h stats %s: product not found (404)", asset)
                    return None
                if r.status_code == 429 and attempt < 2:
                    delay = int(r.headers.get("Retry-After", 5)) or 5
                    await asyncio.sleep(delay)
                    continue
                logger.warning("Coinbase 24h stats %s: HTTP %d", asset, r.status_code)
                return None
        except Exception as e:
            logger.warning("Coinbase 24h stats failed for %s: %s", asset, e)
            if attempt < 2:
                await asyncio.sleep(2)
    return None


async def fetch_all_watch_data(
    assets: list[str],
) -> dict[str, dict[str, Any]]:
    from src.sniper.indicators import rsi as compute_rsi

    async def _fetch_one(asset: str) -> tuple[str, dict]:
        stats   = await fetch_24h_stats(asset)
        candles = await fetch_candles(asset, "FIFTEEN_MINUTE", 30)
        rsi_val = None
        trend   = None
        if candles:
            _, _, _, closes, _ = candles_to_ohlcv(candles)
            if len(closes) >= 14:
                try:
                    rsi_val = round(compute_rsi(closes), 1)
                except Exception:
                    pass
            if len(closes) >= 2:
                trend = "up" if closes[-1] > closes[-2] else "down"
        return asset, {
            "spot":       stats["price"]          if stats else None,
            "change_24h": stats["change_24h_pct"] if stats else None,
            "volume_24h": stats["volume_24h"]     if stats else None,
            "high_24h":   stats["high_24h"]       if stats else None,
            "low_24h":    stats["low_24h"]       if stats else None,
            "rsi":        rsi_val,
            "trend":      trend,
            "source":     "coinbase" if stats else "unavailable",
        }

    # Process in batches to avoid Coinbase 429 (public API ~10 req/s)
    result_list: list[tuple[str, dict]] = []
    for i in range(0, len(assets), _COINBASE_BATCH_SIZE):
        batch = assets[i : i + _COINBASE_BATCH_SIZE]
        pairs = await asyncio.gather(
            *[_fetch_one(a) for a in batch],
            return_exceptions=True,
        )
        for item in pairs:
            if not isinstance(item, Exception):
                result_list.append(item)
        if i + _COINBASE_BATCH_SIZE < len(assets):
            await asyncio.sleep(_COINBASE_BATCH_DELAY)

    result = {asset: data for asset, data in result_list}
    return result
