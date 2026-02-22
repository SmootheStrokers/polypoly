"""News and insights aggregator for crypto markets.
Fetches from RSS feeds (no API key) and optionally CryptoPanic if CRYPTOPANIC_API_KEY is set."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from xml.etree import ElementTree

import httpx

logger = logging.getLogger(__name__)

# RSS feeds: (url, source_name). No API keys required.
RSS_FEEDS = [
    ("https://cointelegraph.com/rss", "Cointelegraph"),
    ("https://www.coindesk.com/arc/outboundfeeds/rss/", "CoinDesk"),
    ("https://bitcoinist.com/feed/", "Bitcoinist"),
    ("https://cryptopotato.com/feed/", "CryptoPotato"),
    ("https://www.newsbtc.com/feed/", "NewsBTC"),
    ("https://decrypt.co/feed", "Decrypt"),
]

# Cache: (timestamp, items). Refresh every 5 min.
_cache: tuple[float, list[dict]] = (0.0, [])
_CACHE_TTL_SEC = 300.0
_lock = asyncio.Lock()

# CryptoPanic base
CRYPTOPANIC_BASE = "https://cryptopanic.com/api/v1/posts/"


def _strip_html(text: str | None) -> str:
    """Remove HTML tags and decode common entities."""
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:500] if len(text) > 500 else text


def _child(parent: ElementTree.Element, local_name: str) -> ElementTree.Element | None:
    """Find direct child by local name (handles namespaced tags)."""
    for c in parent:
        if c.tag.split("}")[-1] == local_name:
            return c
    return None


def _parse_rss_item(item: ElementTree.Element) -> dict | None:
    """Parse an RSS <item> or Atom <entry> into {title, link, source, published, snippet}."""
    ns = {"dc": "http://purl.org/dc/elements/1.1/"}
    title_el = _child(item, "title")
    link_el = _child(item, "link")
    desc_el = _child(item, "description") or _child(item, "content") or _child(item, "summary")
    pub_el = _child(item, "pubDate") or item.find("dc:date", ns) or _child(item, "updated")

    title = ""
    if title_el is not None:
        title = ((title_el.text or "") + "".join(title_el.itertext())).strip()

    link = ""
    if link_el is not None:
        link = (link_el.text or "").strip() or link_el.get("href", "").strip()

    if not title or not link:
        return None

    desc = ""
    if desc_el is not None:
        desc = (desc_el.text or "").strip() or "".join(desc_el.itertext()).strip()

    published = (pub_el.text or "").strip() if pub_el is not None else ""
    return {
        "title": _strip_html(title) or title[:200],
        "link": link,
        "source": "",  # Filled by caller
        "published": published,
        "snippet": _strip_html(desc)[:300] if desc else "",
        "kind": "news",
    }


async def _fetch_rss(url: str, source: str) -> list[dict]:
    """Fetch and parse a single RSS feed."""
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            root = ElementTree.fromstring(resp.content)
    except Exception as e:
        logger.debug("RSS fetch failed %s: %s", url, e)
        return []

    items = []
    # Atom: entry; RSS 2.0: item
    atom_items = list(root.iter("{http://www.w3.org/2005/Atom}entry"))
    rss_items = list(root.iter("item"))
    for item in atom_items or rss_items:
        parsed = _parse_rss_item(item)
        if parsed:
            parsed["source"] = source
            items.append(parsed)
    return items


async def _fetch_cryptopanic(api_key: str) -> list[dict]:
    """Fetch from CryptoPanic API (requires free API key)."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                CRYPTOPANIC_BASE,
                params={"auth_token": api_key, "public": "true", "filter": "hot"},
            )
            if resp.status_code != 200:
                logger.debug("CryptoPanic API error: %d", resp.status_code)
                return []
            data = resp.json()
    except Exception as e:
        logger.debug("CryptoPanic fetch failed: %s", e)
        return []

    results = []
    for p in data.get("results", [])[:20]:
        title = p.get("title") or ""
        url = p.get("url") or ""
        if not title or not url:
            continue
        source = p.get("source", {}).get("title", "CryptoPanic")
        published = p.get("published_at") or ""
        kind = p.get("kind", "news")
        votes = p.get("votes", {})
        pos = votes.get("positive", 0)
        neg = votes.get("negative", 0)
        sentiment = "positive" if pos > neg else ("negative" if neg > pos else "neutral")
        results.append({
            "title": title[:200],
            "link": url,
            "source": source,
            "published": published,
            "snippet": "",
            "kind": kind,
            "sentiment": sentiment,
            "votes": {"positive": pos, "negative": neg},
        })
    return results


async def fetch_news(limit: int = 30, include_cryptopanic: bool = True) -> list[dict]:
    """
    Fetch crypto news from RSS feeds and optionally CryptoPanic.
    Returns list of {title, link, source, published, snippet, kind, sentiment?}.
    Cached for 5 minutes.
    """
    global _cache
    now = time.monotonic()
    if _cache[0] > 0 and (now - _cache[0]) < _CACHE_TTL_SEC:
        items = _cache[1][:limit]
        return items

    async with _lock:
        # Double-check after acquiring lock
        if _cache[0] > 0 and (now - _cache[0]) < _CACHE_TTL_SEC:
            return _cache[1][:limit]

        all_items: list[dict] = []
        import os
        api_key = os.getenv("CRYPTOPANIC_API_KEY", "").strip()

        # Fetch all sources concurrently
        tasks: list[asyncio.Task] = []
        for url, name in RSS_FEEDS:
            tasks.append(asyncio.create_task(_fetch_rss(url, name)))
        if include_cryptopanic and api_key:
            tasks.append(asyncio.create_task(_fetch_cryptopanic(api_key)))

        for task in tasks:
            try:
                batch = await task
                all_items.extend(batch)
            except Exception as e:
                logger.debug("News fetch error: %s", e)

        # Dedupe by link, sort by published (newest first)
        seen = set()
        unique = []
        for it in all_items:
            link = it.get("link", "")
            if link and link not in seen:
                seen.add(link)
                unique.append(it)

        def sort_key(x: dict) -> tuple:
            ts = x.get("published", "")
            return (0 if ts else 1, ts)

        unique.sort(key=sort_key, reverse=True)
        _cache = (time.monotonic(), unique)
        return unique[:limit]
