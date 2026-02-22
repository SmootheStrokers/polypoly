"""WebSocket connect/subscribe, message parsing, reconnect logic."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

import websockets
from websockets.exceptions import ConnectionClosed

from src.polymarket.models import TokenBook

logger = logging.getLogger(__name__)

WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"


class WSClient:
    """Polymarket CLOB WebSocket client with reconnect and keepalive."""

    def __init__(
        self,
        token_ids: list[str],
        on_message: Callable[[dict[str, Any]], None],
        ping_interval_seconds: int = 10,
        reconnect_backoff: list[int] | None = None,
    ):
        self.token_ids = token_ids
        self.on_message = on_message
        self.ping_interval = ping_interval_seconds
        self.reconnect_backoff = reconnect_backoff or [1, 2, 5, 10, 20]
        self._ws: websockets.WebSocketClientProtocol | None = None
        self._running = False
        self._backoff_idx = 0
        self._orderbooks: dict[str, TokenBook] = {tid: TokenBook(token_id=tid, outcome="") for tid in token_ids}

    def set_outcomes(self, up_token: str, down_token: str) -> None:
        """Set outcome labels for token books."""
        if up_token in self._orderbooks:
            self._orderbooks[up_token].outcome = "Up"
        if down_token in self._orderbooks:
            self._orderbooks[down_token].outcome = "Down"

    @property
    def orderbooks(self) -> dict[str, TokenBook]:
        return self._orderbooks

    @staticmethod
    def _level_price_size(level: Any) -> tuple[float, float] | None:
        """Extract (price, size) from a bid/ask level (dict or list). Returns None if invalid."""
        try:
            if isinstance(level, dict):
                price = level.get("price")
                if price is None:
                    return None
                size = level.get("size", 0)
                return (float(price), float(size))
            if isinstance(level, (list, tuple)) and len(level) >= 2:
                return (float(level[0]), float(level[1]))
            if isinstance(level, (list, tuple)) and len(level) >= 1:
                return (float(level[0]), 0.0)
        except (TypeError, ValueError):
            pass
        return None

    def _parse_and_apply(self, msg: dict[str, Any]) -> None:
        """Parse WS message and update in-memory orderbook state."""
        if not isinstance(msg, dict):
            return
        msg_type = msg.get("event_type") or msg.get("type") or ""
        asset_id = msg.get("asset_id") or msg.get("assetId") or ""

        if asset_id not in self._orderbooks:
            return

        book = self._orderbooks[asset_id]

        if msg_type == "book":
            bids = msg.get("bids", [])
            asks = msg.get("asks", [])
            if bids:
                level = self._level_price_size(bids[0])
                if level is not None:
                    book.best_bid = level[0]
            if asks:
                level = self._level_price_size(asks[0])
                if level is not None:
                    book.best_ask = level[0]
            book.bids = []
            for b in bids[:10]:
                if not b:
                    continue
                level = self._level_price_size(b)
                if level is not None:
                    book.bids.append(level)
            book.asks = []
            for a in asks[:10]:
                if not a:
                    continue
                level = self._level_price_size(a)
                if level is not None:
                    book.asks.append(level)
            if book.best_bid is not None and book.best_ask is not None:
                book.spread = book.best_ask - book.best_bid

        elif msg_type == "price_change":
            price = float(msg.get("price", 0))
            size = float(msg.get("size", 0))
            side = str(msg.get("side", "")).lower()
            if side == "buy":
                book.best_bid = price
            elif side == "sell":
                book.best_ask = price
            if book.best_bid is not None and book.best_ask is not None:
                book.spread = book.best_ask - book.best_bid

        elif msg_type == "best_bid_ask":
            if "best_bid" in msg:
                book.best_bid = float(msg["best_bid"])
            if "best_ask" in msg:
                book.best_ask = float(msg["best_ask"])
            if book.best_bid is not None and book.best_ask is not None:
                book.spread = book.best_ask - book.best_bid

        elif msg_type == "last_trade_price":
            book.last_trade_price = float(msg.get("price", 0))
            book.last_trade_size = float(msg.get("size", 0)) if "size" in msg else None
            book.last_trade_side = str(msg.get("side", "")) if "side" in msg else None

        elif msg_type == "tick_size_change":
            book.tick_size = float(msg.get("tick_size", book.tick_size))

    async def _subscribe(self) -> None:
        """Send initial subscription message."""
        sub = {
            "type": "market",
            "assets_ids": self.token_ids,
            "custom_feature_enabled": True,
        }
        await self._ws.send(json.dumps(sub))
        logger.info("Subscribed to tokens: %s", self.token_ids[:2])

    async def _send_ping(self) -> None:
        """Send PING text frame (not protocol ping)."""
        if self._ws and self._ws.open:
            await self._ws.send("PING")

    async def _run_loop(self) -> None:
        """Main loop: connect, subscribe, receive, ping."""
        while self._running:
            try:
                async with websockets.connect(
                    WS_URL,
                    close_timeout=5,
                    ping_interval=None,
                    ping_timeout=None,
                ) as ws:
                    self._ws = ws
                    self._backoff_idx = 0
                    await self._subscribe()

                    ping_task = asyncio.create_task(self._ping_loop())
                    try:
                        async for raw in ws:
                            if isinstance(raw, str):
                                if raw == "PONG":
                                    continue
                                try:
                                    msg = json.loads(raw)
                                    for m in (msg if isinstance(msg, list) else [msg]):
                                        if isinstance(m, dict):
                                            self._parse_and_apply(m)
                                            self.on_message(m)
                                except json.JSONDecodeError:
                                    pass
                            elif isinstance(raw, bytes):
                                try:
                                    msg = json.loads(raw.decode())
                                    for m in (msg if isinstance(msg, list) else [msg]):
                                        if isinstance(m, dict):
                                            self._parse_and_apply(m)
                                            self.on_message(m)
                                except (json.JSONDecodeError, UnicodeDecodeError):
                                    pass
                    finally:
                        ping_task.cancel()
                        try:
                            await ping_task
                        except asyncio.CancelledError:
                            pass

            except (ConnectionClosed, ConnectionError, OSError) as e:
                logger.warning("WS connection lost: %s", e)
            except Exception as e:
                logger.exception("WS error: %s", e)

            if not self._running:
                break

            backoff = self.reconnect_backoff[min(self._backoff_idx, len(self.reconnect_backoff) - 1)]
            logger.info("Reconnecting in %s seconds...", backoff)
            await asyncio.sleep(backoff)
            self._backoff_idx = min(self._backoff_idx + 1, len(self.reconnect_backoff) - 1)

    async def _ping_loop(self) -> None:
        """Send PING at interval."""
        while self._running:
            await asyncio.sleep(self.ping_interval)
            await self._send_ping()

    async def start(self) -> None:
        """Start WebSocket client."""
        self._running = True
        asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        """Stop WebSocket client. Safe to call multiple times or when already closed."""
        self._running = False
        if self._ws:
            try:
                if self._ws.open:
                    await self._ws.close()
            except Exception as e:
                logger.debug("WS close on stop: %s", e)
            finally:
                self._ws = None
