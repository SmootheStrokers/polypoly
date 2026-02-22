"""Sniper strategy engine: signals, entry timing, exit logic, runs alongside arb."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from src.data.price_client import fetch_klines, fetch_ticker_price, fetch_ticker_prices, klines_to_ohlcv
from src.engine.events import (
    EVENT_ENTRY,
    EVENT_EXIT,
    EVENT_MISSED,
    EVENT_RESOLVED,
    EVENT_SIGNAL,
    STRATEGY_SNIPER,
    emit_event,
)
from src.data.sniper_db import (
    get_sniper_win_rate,
    init_sniper_db,
    insert_sniper_signal,
    insert_sniper_trade,
    update_sniper_trade_exit,
)
from src.polymarket.clob_client import best_ask_from_book, best_bid_from_book, fetch_orderbooks
from src.polymarket.models import TokenBook
from src.polymarket.gamma_client import search_markets_for_arb
from src.polymarket.order_client import OrderClient
from src.sniper.config import load_sniper_config
from src.sniper.signals import compute_signals, direction_confirmation, get_signal_score_breakdown

logger = logging.getLogger(__name__)


def _parse_end_date(end_date_str: str | None) -> datetime | None:
    if not end_date_str:
        return None
    try:
        dt = datetime.fromisoformat(str(end_date_str).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, TypeError):
        return None


def _minutes_into_window(window_start_ts: int) -> float:
    """Minutes elapsed since window start (UTC)."""
    now = datetime.now(timezone.utc).timestamp()
    return (now - window_start_ts) / 60.0


def _asset_from_slug(slug: str) -> str | None:
    for asset in ["BTC", "ETH", "SOL", "XRP"]:
        if slug.lower().startswith(asset.lower()):
            return asset
    return None


@dataclass
class SniperPosition:
    """Open sniper position."""

    window_id: str
    asset: str
    direction: str
    token_id: str
    entry_time: datetime
    entry_minute: float
    entry_token_price: float
    size_usdc: float
    confidence: float
    open_price: float


@dataclass
class SniperMarket:
    """Market info for sniper."""

    slug: str
    asset: str
    yes_token: str
    no_token: str
    end_date: str | None
    window_start_ts: int


class SniperEngine:
    """Runs sniper strategy independently alongside arb."""

    def __init__(self, order_client: OrderClient):
        self.config = load_sniper_config()
        self.order_client = order_client
        self._positions: dict[str, SniperPosition] = {}  # key: (window_id, asset)
        self._last_window_ids: set[str] = set()
        self._window_open_prices: dict[str, dict[str, float]] = {}  # window_id -> {asset: open_price}
        self._window_price_ticks: dict[str, dict[str, list[float]]] = {}  # window_id -> {asset: [prices]}
        self._orderbooks_by_token: dict[str, dict] = {}
        self._last_signals: dict[str, dict] = {}  # slug -> {up_signal, down_signal, yes_ask, no_ask, spot_price}
        init_sniper_db()

    def _position_key(self, window_id: str, asset: str) -> str:
        return f"{window_id}:{asset}"

    def _has_position(self, window_id: str, asset: str) -> bool:
        return self._position_key(window_id, asset) in self._positions

    def _parse_window_start(self, slug: str) -> int | None:
        """Extract window start Unix ts from slug (e.g. btc-updown-15m-1771572600)."""
        try:
            parts = slug.split("-")
            ts_str = parts[-1]
            return int(ts_str)
        except (IndexError, ValueError):
            return None

    async def _discover_markets(self) -> list[SniperMarket]:
        """Discover current 15-min markets."""
        allowed = set(self.config["markets"])
        try:
            raw = await search_markets_for_arb(allowed_assets=list(allowed))
        except Exception as e:
            logger.warning("Sniper market discovery failed: %s", e)
            return []

        result = []
        for m in raw:
            asset = _asset_from_slug(m.get("slug", ""))
            if asset not in allowed:
                continue
            end = _parse_end_date(m.get("endDate"))
            if end and end <= datetime.now(timezone.utc):
                continue
            ids = m.get("tokenIds", {})
            yes_tok = ids.get("yes") or ids.get("up")
            no_tok = ids.get("no") or ids.get("down")
            if not yes_tok or not no_tok:
                continue
            slug = m.get("slug", "")
            window_ts = self._parse_window_start(slug)
            if window_ts is None:
                window_ts = int(datetime.now(timezone.utc).timestamp() // 900) * 900
            result.append(
                SniperMarket(
                    slug=slug,
                    asset=asset,
                    yes_token=yes_tok,
                    no_token=no_tok,
                    end_date=m.get("endDate"),
                    window_start_ts=window_ts,
                )
            )
        return result

    async def _fetch_orderbooks(self, markets: list[SniperMarket]) -> dict[str, tuple[float | None, float | None]]:
        """Fetch orderbooks, return yes_ask, no_ask per slug."""
        all_tokens = []
        for m in markets:
            all_tokens.extend([m.yes_token, m.no_token])

        try:
            books = await fetch_orderbooks(all_tokens)
        except Exception as e:
            logger.warning("Sniper orderbook fetch failed: %s", e)
            return {}

        by_id = {}
        for b in books:
            if isinstance(b, dict):
                aid = b.get("asset_id") or b.get("assetId")
                if aid:
                    by_id[aid] = b

        result = {}
        token_books = {}
        for m in markets:
            yes_raw = by_id.get(m.yes_token, {})
            no_raw = by_id.get(m.no_token, {})
            self._orderbooks_by_token[m.yes_token] = yes_raw
            self._orderbooks_by_token[m.no_token] = no_raw
            yes_ask = best_ask_from_book(yes_raw)
            no_ask = best_ask_from_book(no_raw)
            result[m.slug] = (yes_ask, no_ask)
            token_books[m.yes_token] = TokenBook(token_id=m.yes_token, outcome="Up", best_ask=yes_ask, best_bid=best_bid_from_book(yes_raw))
            token_books[m.no_token] = TokenBook(token_id=m.no_token, outcome="Down", best_ask=no_ask, best_bid=best_bid_from_book(no_raw))
        self.order_client.update_orderbooks(token_books)
        return result

    async def _on_window_open(
        self, market: SniperMarket, open_price: float,
        yes_ask: float | None, no_ask: float | None
    ) -> None:
        """On new window: fetch OHLCV, compute signals, log."""
        klines = await fetch_klines(market.asset, "15m", 100)
        if not klines:
            return

        opens, highs, lows, closes, volumes = klines_to_ohlcv(klines)
        if len(closes) < 30:
            return

        # Use open from most recent candle (index 1 = open); ticker can be 0 at window open
        open_price = float(klines[-1][1])
        self._window_open_prices.setdefault(market.slug, {})[market.asset] = open_price

        up_signal, down_signal = compute_signals(
            market.asset, opens, highs, lows, closes, volumes,
            polymarket_up_ask=yes_ask, polymarket_down_ask=no_ask,
        )

        best_signal = up_signal if up_signal.confidence >= down_signal.confidence else down_signal
        ts = datetime.now(timezone.utc).isoformat()

        logger.info(
            "SNIPER WINDOW OPEN: %s open=%.2f RSI=%.1f MACD_hist=%s BB_pos=%s conf=%.1f dir=%s",
            market.asset, open_price,
            up_signal.rsi or 0,
            f"{up_signal.macd_hist:.4f}" if up_signal.macd_hist else "N/A",
            f"{up_signal.bb_position:.2f}" if up_signal.bb_position else "N/A",
            best_signal.confidence, best_signal.direction,
        )

        for sig in (up_signal, down_signal):
            insert_sniper_signal({
                "window_id": market.slug,
                "asset": market.asset,
                "open_price": open_price,
                "rsi": sig.rsi,
                "macd": None,
                "macd_signal": None,
                "macd_hist": sig.macd_hist,
                "bb_position": sig.bb_position,
                "vwap_distance": sig.vwap_dist,
                "roc": sig.roc,
                "confidence": sig.confidence,
                "signal_direction": sig.direction,
                "timestamp": ts,
            })
        best = up_signal if up_signal.confidence >= down_signal.confidence else down_signal
        self._last_signals[market.slug] = {
            "asset": market.asset,
            "up_signal": {
                "confidence": up_signal.confidence,
                "direction": up_signal.direction,
                "rsi": up_signal.rsi,
                "macd_hist": up_signal.macd_hist,
                "bb_position": up_signal.bb_position,
                "vwap_dist": up_signal.vwap_dist,
                "roc": up_signal.roc,
                "candle_bias": up_signal.candle_bias,
                "polymarket_up": yes_ask,
                "polymarket_down": no_ask,
            },
            "down_signal": {
                "confidence": down_signal.confidence,
                "direction": down_signal.direction,
                "rsi": down_signal.rsi,
                "macd_hist": down_signal.macd_hist,
                "bb_position": down_signal.bb_position,
                "vwap_dist": down_signal.vwap_dist,
                "roc": down_signal.roc,
                "candle_bias": down_signal.candle_bias,
                "polymarket_up": yes_ask,
                "polymarket_down": no_ask,
            },
            "yes_ask": yes_ask,
            "no_ask": no_ask,
            "spot_price": open_price,
        }
        emit_event({
            "strategy": STRATEGY_SNIPER,
            "asset": market.asset,
            "event_type": EVENT_SIGNAL,
            "direction": best.direction,
            "confidence": best.confidence,
            "token_price": yes_ask if best.direction == "Up" else no_ask,
            "reason": "RSI %.0f + MACD cross, score %.0f" % (best.rsi or 0, best.confidence),
        })

    def _compute_position_size(self, confidence: float) -> float:
        """Base size, scale up if conf >= confidence_boost_tier (default 75)."""
        base = self.config["base_size_usdc"]
        max_sz = self.config["max_size_usdc"]
        tier = self.config.get("confidence_boost_tier", 75)
        if confidence >= tier:
            size = base * 1.5
        else:
            size = base
        return min(size, max_sz)

    def _check_slippage(self, token_ask: float | None, fair_value: float) -> bool:
        """Enter if Polymarket ask within slippage_pct of fair value. Fair value = confidence/100."""
        if token_ask is None:
            return False
        if fair_value <= 0:
            fair_value = 0.50
        diff_pct = abs(token_ask - fair_value) / fair_value
        max_slip = self.config.get("slippage_pct", 0.02)
        return diff_pct <= max_slip

    async def _try_entry(
        self, market: SniperMarket, signal: Any,
        yes_ask: float | None, no_ask: float | None,
        minute: float
    ) -> bool:
        """Attempt entry if conditions met."""
        if signal.direction == "Up":
            token_id = market.yes_token
            token_ask = yes_ask
        else:
            token_id = market.no_token
            token_ask = no_ask

        confidence = signal.confidence
        if confidence < self.config["min_confidence"]:
            return False
        if minute < 1 or minute > self.config["max_entry_minute"]:
            return False
        if self._has_position(market.slug, market.asset):
            return False

        price_ticks = self._window_price_ticks.get(market.slug, {}).get(market.asset, [])
        dir_confirm = direction_confirmation(price_ticks, signal.direction)
        fair_value = confidence / 100.0
        slippage_ok = self._check_slippage(token_ask, fair_value)
        bypass_threshold = self.config.get("bypass_checks_confidence", 55)
        if confidence >= bypass_threshold:
            if not dir_confirm or not slippage_ok:
                logger.info("SNIPER BYPASS: confidence %.1f >= %d — skipping direction_confirmation and slippage checks", confidence, bypass_threshold)
            dir_confirm = True
            slippage_ok = True
        if not dir_confirm or not slippage_ok:
            return False

        size = self._compute_position_size(confidence)
        if not self.order_client.can_afford(size):
            return False

        tick = 0.01
        price = min(0.99, (token_ask or 0.5) + tick)

        bal_before = self.order_client.get_balance_usd()
        order = await self.order_client.place_limit_buy(token_id, signal.direction, price, size)
        if order and order.status == "filled":
            bal_after = self.order_client.get_balance_usd()
            logger.info(
                "[PAPER TRADE] sniper | %s | %s | %.2f | %.4f | balance_before=%.2f | balance_after=%.2f",
                market.asset, signal.direction, size, price, bal_before, bal_after,
            )
            if getattr(self, "_get_dashboard_state", None) and getattr(self, "_set_dashboard_state", None):
                await self._sync_dashboard_state(self._get_dashboard_state, self._set_dashboard_state)
            pos = SniperPosition(
                window_id=market.slug,
                asset=market.asset,
                direction=signal.direction,
                token_id=token_id,
                entry_time=datetime.now(timezone.utc),
                entry_minute=minute,
                entry_token_price=price,
                size_usdc=size,
                confidence=confidence,
                open_price=self._window_open_prices.get(market.slug, {}).get(market.asset, 0),
            )
            self._positions[self._position_key(market.slug, market.asset)] = pos

            insert_sniper_trade({
                "window_id": market.slug,
                "asset": market.asset,
                "direction": signal.direction,
                "entry_time": pos.entry_time.isoformat(),
                "entry_price": price,
                "size_usdc": size,
                "entry_token_price": price,
                "confidence": confidence,
            })
            emit_event({
                "strategy": STRATEGY_SNIPER,
                "asset": market.asset,
                "event_type": EVENT_ENTRY,
                "direction": signal.direction,
                "token_price": price,
                "size_usd": size,
                "confidence": confidence,
                "reason": "RSI %.0f + MACD cross, score %.0f" % (signal.rsi or 0, confidence),
            })

            logger.info(
                "SNIPER ENTRY: %s %s @ min %.1f token=%.4f size=%.2f conf=%.1f",
                market.asset, signal.direction, minute, price, size, confidence,
            )
            return True
        return False

    async def _check_exits(self, markets: list[SniperMarket]) -> None:
        """Check early exit (floor) and early profit lock."""
        for m in markets:
            key = self._position_key(m.slug, m.asset)
            pos = self._positions.get(key)
            if not pos:
                continue

            book = self._orderbooks_by_token.get(pos.token_id, {})
            token_price = best_bid_from_book(book)
            if token_price is None:
                continue

            ts = datetime.now(timezone.utc).isoformat()

            if token_price <= self.config["early_exit_floor"]:
                shares = pos.size_usdc / pos.entry_token_price if pos.entry_token_price > 0 else 0
                if shares >= 0.1:
                    sell_order = await self.order_client.place_limit_sell(
                        pos.token_id, pos.direction, max(0.01, token_price - 0.01),
                        shares, pos.entry_token_price,
                    )
                    if sell_order and sell_order.status == "filled":
                        pnl = shares * token_price - pos.size_usdc
                        update_sniper_trade_exit(
                            m.slug, m.asset, pos.direction,
                            ts, token_price, pnl, "early_exit_loss",
                        )
                        pnl_pct = (pnl / pos.size_usdc * 100) if pos.size_usdc > 0 else 0
                        emit_event({
                            "strategy": STRATEGY_SNIPER,
                            "asset": m.asset,
                            "event_type": EVENT_EXIT,
                            "direction": pos.direction,
                            "token_price": token_price,
                            "size_usd": pos.size_usdc,
                            "pnl_usd": round(pnl, 4),
                            "pnl_pct": round(pnl_pct, 2),
                            "reason": "early exit floor",
                        })
                        logger.info(
                            "SNIPER EARLY EXIT: %s %s token=%.4f PnL=%.2f",
                            m.asset, pos.direction, token_price, pnl,
                        )
                        del self._positions[key]
            elif token_price >= self.config["early_profit_lock"]:
                shares = pos.size_usdc / pos.entry_token_price if pos.entry_token_price > 0 else 0
                if shares >= 0.1:
                    sell_order = await self.order_client.place_limit_sell(
                        pos.token_id, pos.direction, token_price - 0.01,
                        shares, pos.entry_token_price,
                    )
                    if sell_order and sell_order.status == "filled":
                        pnl = shares * token_price - pos.size_usdc
                        update_sniper_trade_exit(
                            m.slug, m.asset, pos.direction,
                            ts, token_price, pnl, "early_profit_lock",
                        )
                        pnl_pct = (pnl / pos.size_usdc * 100) if pos.size_usdc > 0 else 0
                        emit_event({
                            "strategy": STRATEGY_SNIPER,
                            "asset": m.asset,
                            "event_type": EVENT_EXIT,
                            "direction": pos.direction,
                            "token_price": token_price,
                            "size_usd": pos.size_usdc,
                            "pnl_usd": round(pnl, 4),
                            "pnl_pct": round(pnl_pct, 2),
                            "reason": "early profit lock",
                        })
                        logger.info(
                            "SNIPER EARLY PROFIT: %s %s token=%.4f PnL=%.2f",
                            m.asset, pos.direction, token_price, pnl,
                        )
                        del self._positions[key]

    async def _resolve_positions(self, markets: list[SniperMarket]) -> None:
        """Handle resolution: determine outcome, credit/realize."""
        now = datetime.now(timezone.utc)
        to_remove = []

        for m in markets:
            end = _parse_end_date(m.end_date)
            if not end or end > now:
                continue

            key = self._position_key(m.slug, m.asset)
            pos = self._positions.get(key)
            if not pos:
                continue

            open_price = pos.open_price
            close_price = None
            for attempt in range(3):
                close_price = await fetch_ticker_price(m.asset)
                if close_price is not None:
                    break
                if attempt < 2:
                    await asyncio.sleep(1)
            if close_price is None:
                logger.warning(
                    "SNIPER RESOLUTION: price fetch failed after 3 retries for %s, "
                    "falling back to open_price — outcome may be incorrect",
                    m.asset,
                )
                close_price = open_price

            if pos.direction == "Up":
                won = close_price > open_price
            else:
                won = close_price <= open_price

            exit_price = 1.0 if won else 0.0
            shares = pos.size_usdc / pos.entry_token_price if pos.entry_token_price > 0 else 0
            pnl = (shares * exit_price) - pos.size_usdc if won else -pos.size_usdc

            if won:
                self.order_client.credit_settlement_proceeds(shares * 1.0)
            else:
                self.order_client.record_resolution_sell()
            self.order_client.clear_positions_for_tokens([pos.token_id])

            outcome = "win" if won else "loss"
            ts = now.isoformat()
            update_sniper_trade_exit(
                m.slug, m.asset, pos.direction,
                ts, exit_price, pnl, outcome,
            )
            pnl_pct = (pnl / pos.size_usdc * 100) if pos.size_usdc > 0 else 0
            emit_event({
                "strategy": STRATEGY_SNIPER,
                "asset": m.asset,
                "event_type": EVENT_RESOLVED,
                "direction": pos.direction,
                "token_price": exit_price,
                "size_usd": pos.size_usdc,
                "pnl_usd": round(pnl, 4),
                "pnl_pct": round(pnl_pct, 2),
                "reason": outcome,
            })

            logger.info(
                "SNIPER RESOLUTION: %s %s outcome=%s PnL=%.2f entry_token=%.4f exit=%.4f",
                m.asset, pos.direction, outcome, pnl, pos.entry_token_price, exit_price,
            )
            to_remove.append(key)

        for k in to_remove:
            self._positions.pop(k, None)

    async def _poll_cycle(self) -> None:
        """Single sniper poll cycle."""
        markets = await self._discover_markets()
        if not markets:
            return

        books = await self._fetch_orderbooks(markets)
        assets = list({m.asset for m in markets})
        prices_map = await fetch_ticker_prices(assets)
        live_prices = {a: p for a, p in prices_map.items() if p is not None}

        now_ts = datetime.now(timezone.utc).timestamp()

        for m in markets:
            window_id = m.slug
            minute = _minutes_into_window(m.window_start_ts)

            if window_id not in self._last_window_ids:
                self._last_window_ids.add(window_id)
                open_price = live_prices.get(m.asset) or prices_map.get(m.asset) or 0.0
                self._window_open_prices.setdefault(window_id, {})[m.asset] = open_price
                self._window_price_ticks.setdefault(window_id, {})[m.asset] = []
                yes_ask, no_ask = books.get(m.slug, (None, None))
                await self._on_window_open(m, open_price, yes_ask, no_ask)

            if m.asset in live_prices:
                self._window_price_ticks.setdefault(window_id, {}).setdefault(m.asset, []).append(
                    live_prices[m.asset]
                )

        await self._resolve_positions(markets)
        await self._check_exits(markets)

        for m in markets:
            if self._has_position(m.slug, m.asset):
                continue
            end = _parse_end_date(m.end_date)
            if end and end <= datetime.now(timezone.utc):
                continue

            minute = _minutes_into_window(m.window_start_ts)
            if minute > self.config["max_entry_minute"]:
                continue

            yes_ask, no_ask = books.get(m.slug, (None, None))
            klines = await fetch_klines(m.asset, "15m", 100)
            if not klines:
                continue

            opens, highs, lows, closes, volumes = klines_to_ohlcv(klines)
            if len(closes) < 30:
                continue

            up_sig, down_sig = compute_signals(
                m.asset, opens, highs, lows, closes, volumes,
                polymarket_up_ask=yes_ask, polymarket_down_ask=no_ask,
            )
            up_breakdown = get_signal_score_breakdown(
                up_sig.rsi, up_sig.macd_hist, up_sig.roc, up_sig.bb_position,
                up_sig.vwap_dist, up_sig.candle_bias, up_sig.volume_ratio,
                yes_ask, no_ask, "Up",
            )
            down_breakdown = get_signal_score_breakdown(
                down_sig.rsi, down_sig.macd_hist, down_sig.roc, down_sig.bb_position,
                down_sig.vwap_dist, down_sig.candle_bias, down_sig.volume_ratio,
                yes_ask, no_ask, "Down",
            )
            logger.info(
                "SNIPER SIGNAL BREAKDOWN %s | Up: RSI=%.1f MACD=%.2f BB=%.2f VWAP=%.2f candle=%.0f -> conf=%.1f",
                m.asset,
                up_breakdown["rsi"], up_breakdown["macd"], up_breakdown["bb"],
                up_breakdown["vwap"], up_breakdown["candle"], up_sig.confidence,
            )
            logger.info(
                "SNIPER SIGNAL BREAKDOWN %s | Down: RSI=%.1f MACD=%.2f BB=%.2f VWAP=%.2f candle=%.0f -> conf=%.1f",
                m.asset,
                down_breakdown["rsi"], down_breakdown["macd"], down_breakdown["bb"],
                down_breakdown["vwap"], down_breakdown["candle"], down_sig.confidence,
            )
            spot = live_prices.get(m.asset) or 0.0
            self._last_signals[m.slug] = {
                "asset": m.asset,
                "up_signal": {
                    "confidence": up_sig.confidence,
                    "direction": up_sig.direction,
                    "rsi": up_sig.rsi,
                    "macd_hist": up_sig.macd_hist,
                    "bb_position": up_sig.bb_position,
                    "vwap_dist": up_sig.vwap_dist,
                    "roc": up_sig.roc,
                    "candle_bias": up_sig.candle_bias,
                    "polymarket_up": yes_ask,
                    "polymarket_down": no_ask,
                },
                "down_signal": {
                    "confidence": down_sig.confidence,
                    "direction": down_sig.direction,
                    "rsi": down_sig.rsi,
                    "macd_hist": down_sig.macd_hist,
                    "bb_position": down_sig.bb_position,
                    "vwap_dist": down_sig.vwap_dist,
                    "roc": down_sig.roc,
                    "candle_bias": down_sig.candle_bias,
                    "polymarket_up": yes_ask,
                    "polymarket_down": no_ask,
                },
                "yes_ask": yes_ask,
                "no_ask": no_ask,
                "spot_price": spot,
            }

            for sig in (up_sig, down_sig):
                if await self._try_entry(m, sig, yes_ask, no_ask, minute):
                    break

        self.order_client.check_paper_fills()

    async def run_loop(
        self,
        get_dashboard_state: Callable[[], dict] | None = None,
        set_dashboard_state: Callable[[dict], None] | None = None,
    ) -> None:
        """Main sniper loop. Polls every 5 seconds."""
        self._get_dashboard_state = get_dashboard_state
        self._set_dashboard_state = set_dashboard_state
        interval = self.config["poll_interval_sec"]
        logger.info("Sniper loop started, interval=%ds", interval)

        while True:
            try:
                await self._poll_cycle()
                if get_dashboard_state and set_dashboard_state:
                    await self._sync_dashboard_state(get_dashboard_state, set_dashboard_state)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.exception("Sniper poll error: %s", e)
            await asyncio.sleep(interval)

    async def _sync_dashboard_state(
        self, get_state: Callable[[], Any], set_state: Callable[[dict], Any]
    ) -> None:
        """Sync sniper state to dashboard. Uses async get/set when passed."""
        s = await get_state() if asyncio.iscoroutinefunction(get_state) else get_state()
        s = dict(s)
        s["sniper_positions"] = {
            f"{p.window_id}:{p.asset}": {
                "window_id": p.window_id,
                "asset": p.asset,
                "direction": p.direction,
                "entry_minute": p.entry_minute,
                "entry_time": p.entry_time.isoformat(),
                "size_usdc": p.size_usdc,
                "entry_token_price": p.entry_token_price,
                "confidence": p.confidence,
                "open_price": p.open_price,
                "token_id": p.token_id,
            }
            for p in self._positions.values()
        }
        s["sniper_signals"] = dict(self._last_signals)
        if asyncio.iscoroutinefunction(set_state):
            await set_state(s)
        else:
            set_state(s)
