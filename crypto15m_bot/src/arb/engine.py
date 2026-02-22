"""Arb engine: market cache, poll loop, execution, position management, pause/resume."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from src.arb.config import load_arb_config
from src.data.arb_trade_log import append_arb_trade
from src.engine.events import EVENT_ENTRY, EVENT_MISSED, EVENT_PAUSED, EVENT_RESUMED, STRATEGY_ARB, STRATEGY_SNIPER, emit_event
from src.engine.state import get_dashboard_state, get_dashboard_state_async, set_dashboard_state, set_dashboard_state_async
from src.polymarket.clob_client import best_ask_from_book, best_bid_from_book, fetch_orderbooks
from src.polymarket.gamma_client import search_markets_for_arb
from src.polymarket.models import TokenBook
from src.polymarket.order_client import OrderClient, create_order_client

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


def _seconds_until_end(end_date_str: str | None) -> float | None:
    end = _parse_end_date(end_date_str)
    if end is None:
        return None
    return (end - datetime.now(timezone.utc)).total_seconds()


@dataclass
class ArbMarketInfo:
    """Cached market info for arb."""

    condition_id: str
    slug: str
    question: str
    yes_token: str
    no_token: str
    end_date: str | None
    asset: str  # BTC, ETH, SOL, XRP


@dataclass
class ArbPosition:
    """Track an open arb position."""

    market_slug: str
    asset: str
    yes_token: str
    no_token: str
    yes_size: float
    no_size: float
    yes_price: float
    no_price: float
    combined_cost: float
    status: str  # pending_resolution | orphaned
    filled_at: datetime


@dataclass
class ArbState:
    """Mutable arb state."""

    paused: bool = False
    pause_reason: str = ""
    orphaned_markets: set[str] = field(default_factory=set)
    orphaned_details: dict[str, dict[str, Any]] = field(default_factory=dict)  # slug -> {asset, direction, size, filled_at}
    open_positions: dict[str, ArbPosition] = field(default_factory=dict)
    consecutive_errors: int = 0
    realized_losses_1h: list[tuple[float, float]] = field(default_factory=list)  # (ts, loss_usd)
    bankroll_at_start: float = 0.0


def _asset_from_question(question: str) -> str | None:
    q = question.lower()
    if "bitcoin" in q or "btc" in q:
        return "BTC"
    if "ethereum" in q or "eth" in q:
        return "ETH"
    if "solana" in q or "sol" in q:
        return "SOL"
    if "xrp" in q:
        return "XRP"
    return None


class ArbEngine:
    """Orchestrates arb: discovery, polling, execution, positions."""

    def __init__(self, order_client: OrderClient | None = None):
        self.config = load_arb_config()
        self.order_client = order_client or create_order_client(None)
        self.state = ArbState()
        self.state.bankroll_at_start = self.order_client.get_starting_balance_usd()
        self._market_cache: list[ArbMarketInfo] = []
        self._orderbooks: dict[str, TokenBook] = {}
        self._book_by_token: dict[str, dict] = {}  # token_id -> raw book from CLOB
        self._last_arb_prices: dict[str, tuple[float | None, float | None]] = {}  # slug -> (yes_ask, no_ask)
        self._last_opportunity_ts: str | None = None

    async def _refresh_market_cache(self) -> None:
        """Discover and cache arb markets. Refresh when current cycle resolved."""
        allowed = set(self.config["markets"])
        try:
            raw = await search_markets_for_arb(allowed_assets=self.config["markets"])
        except Exception as e:
            logger.warning("Arb market discovery failed: %s", e)
            self.state.consecutive_errors += 1
            return

        self.state.consecutive_errors = 0
        s = get_dashboard_state()
        s["gamma_last_ok"] = datetime.now(timezone.utc).isoformat()
        set_dashboard_state(s)
        cached: list[ArbMarketInfo] = []
        now = datetime.now(timezone.utc)

        for m in raw:
            asset = _asset_from_question(m["question"])
            if asset not in allowed:
                continue
            end = _parse_end_date(m.get("endDate"))
            if end and end <= now:
                continue  # Skip resolved markets
            ids = m["tokenIds"]
            yes_tok = ids.get("yes") or ids.get("up")
            no_tok = ids.get("no") or ids.get("down")
            if not yes_tok or not no_tok:
                continue
            cached.append(
                ArbMarketInfo(
                    condition_id=m["conditionId"],
                    slug=m.get("slug", ""),
                    question=m["question"],
                    yes_token=yes_tok,
                    no_token=no_tok,
                    end_date=m.get("endDate"),
                    asset=asset,
                )
            )

        # One market per asset
        by_asset: dict[str, ArbMarketInfo] = {}
        for info in cached:
            if info.asset not in by_asset:
                by_asset[info.asset] = info
        self._market_cache = list(by_asset.values())
        logger.info("Arb cache: %d markets", len(self._market_cache))

    def _should_refresh_cache(self) -> bool:
        """Refresh if all cached markets have passed endDate."""
        if not self._market_cache:
            return True
        now = datetime.now(timezone.utc)
        for m in self._market_cache:
            end = _parse_end_date(m.end_date)
            if end and end > now:
                return False
        return True

    async def _fetch_orderbooks_for_cache(self) -> dict[str, float]:
        """Fetch REST orderbooks, update internal books, return yes_ask/no_ask by market."""
        if not self._market_cache:
            return {}
        all_tokens = []
        for m in self._market_cache:
            all_tokens.extend([m.yes_token, m.no_token])

        try:
            books = await fetch_orderbooks(all_tokens)
        except Exception as e:
            logger.warning("Arb orderbook fetch failed: %s", e)
            self.state.consecutive_errors += 1
            raise

        self.state.consecutive_errors = 0
        from src.engine.state import get_dashboard_state, set_dashboard_state
        s = get_dashboard_state()
        s["clob_last_ok"] = datetime.now(timezone.utc).isoformat()
        set_dashboard_state(s)
        self._book_by_token.clear()
        by_asset_id = {}
        for m in books:
            if not isinstance(m, dict):
                continue
            aid = m.get("asset_id") or m.get("assetId")
            if aid:
                by_asset_id[aid] = m

        result: dict[str, tuple[float | None, float | None]] = {}
        for m in self._market_cache:
            yes_book = by_asset_id.get(m.yes_token, {})
            no_book = by_asset_id.get(m.no_token, {})
            self._book_by_token[m.yes_token] = yes_book
            self._book_by_token[m.no_token] = no_book

            yes_ask = best_ask_from_book(yes_book)
            no_ask = best_ask_from_book(no_book)
            result[m.slug] = (yes_ask, no_ask)

            # Update TokenBook for OrderClient paper fills
            key_yes = m.yes_token
            key_no = m.no_token
            if key_yes not in self._orderbooks:
                self._orderbooks[key_yes] = TokenBook(token_id=key_yes, outcome="Up")
            if key_no not in self._orderbooks:
                self._orderbooks[key_no] = TokenBook(token_id=key_no, outcome="Down")
            self._orderbooks[key_yes].best_ask = yes_ask
            self._orderbooks[key_no].best_ask = no_ask

        self.order_client.update_orderbooks(self._orderbooks)
        self._last_arb_prices = result
        # Return yes_ask, no_ask per slug (for use in poll cycle)
        return result

    def _check_pause_conditions(self) -> bool:
        """Return True if we should be paused."""
        if self.state.orphaned_markets:
            was_paused = self.state.paused
            self.state.paused = True
            self.state.pause_reason = "Orphaned position exists"
            if not was_paused:
                emit_event({"strategy": STRATEGY_ARB, "asset": "", "event_type": EVENT_PAUSED, "reason": "Orphaned position exists"})
            return True

        # Rolling 1hr loss
        now = datetime.now(timezone.utc).timestamp()
        cutoff = now - 3600
        recent_losses = [(t, l) for t, l in self.state.realized_losses_1h if t >= cutoff]
        self.state.realized_losses_1h = recent_losses
        total_loss = sum(l for _, l in recent_losses if l > 0)
        max_loss_usd = self.state.bankroll_at_start * self.config["max_loss_pct"]
        if total_loss >= max_loss_usd:
            was_paused = self.state.paused
            self.state.paused = True
            self.state.pause_reason = f"Rolling 1h losses ({total_loss:.2f}) >= {max_loss_usd:.2f}"
            if not was_paused:
                emit_event({"strategy": STRATEGY_ARB, "asset": "", "event_type": EVENT_PAUSED, "reason": self.state.pause_reason})
            return True

        # Unresolved timeout
        timeout_min = self.config["unresolved_timeout_min"]
        for slug, pos in list(self.state.open_positions.items()):
            mkt = next((m for m in self._market_cache if m.slug == slug), None)
            if not mkt:
                continue
            end = _parse_end_date(mkt.end_date)
            if end and (now - end.timestamp()) > timeout_min * 60:
                was_paused = self.state.paused
                self.state.paused = True
                self.state.pause_reason = f"Position {slug} unresolved {timeout_min}+ min after endDate"
                if not was_paused:
                    emit_event({"strategy": STRATEGY_ARB, "asset": "", "event_type": EVENT_PAUSED, "reason": self.state.pause_reason})
                return True

        # Consecutive API errors
        if self.state.consecutive_errors >= self.config["max_consecutive_errors"]:
            was_paused = self.state.paused
            self.state.paused = True
            self.state.pause_reason = f"{self.state.consecutive_errors} consecutive API errors"
            if not was_paused:
                emit_event({"strategy": STRATEGY_ARB, "asset": "", "event_type": EVENT_PAUSED, "reason": self.state.pause_reason})
            return True

        # Total exposure
        total = sum(
            p.combined_cost for p in self.state.open_positions.values() if p.status == "pending_resolution"
        )
        if total >= self.config["max_total_exposure_usdc"]:
            was_paused = self.state.paused
            self.state.paused = True
            self.state.pause_reason = f"Total exposure {total:.2f} >= {self.config['max_total_exposure_usdc']}"
            if not was_paused:
                emit_event({"strategy": STRATEGY_ARB, "asset": "", "event_type": EVENT_PAUSED, "reason": self.state.pause_reason})
            return True

        return False

    def _check_resume_conditions(self) -> None:
        """Re-evaluate pause; clear if conditions fixed."""
        if not self.state.paused:
            return
        if self.state.orphaned_markets:
            return
        if self.state.consecutive_errors >= self.config["max_consecutive_errors"]:
            return
        # Reset if manual or other triggers clear
        if self.state.pause_reason.startswith("Orphaned"):
            return
        if self.state.pause_reason.startswith("Rolling"):
            cutoff = datetime.now(timezone.utc).timestamp() - 3600
            recent = [(t, l) for t, l in self.state.realized_losses_1h if t >= cutoff]
            if not recent:
                self.state.paused = False
                self.state.pause_reason = ""
                emit_event({"strategy": STRATEGY_ARB, "asset": "", "event_type": EVENT_RESUMED, "reason": "rolling loss cleared"})
                logger.info("ARB RESUMED: rolling loss window reset")
            return
        if "unresolved" in self.state.pause_reason:
            return
        if "consecutive" in self.state.pause_reason:
            if self.state.consecutive_errors < self.config["max_consecutive_errors"]:
                self.state.paused = False
                self.state.pause_reason = ""
                emit_event({"strategy": STRATEGY_ARB, "asset": "", "event_type": EVENT_RESUMED, "reason": "API errors cleared"})
                logger.info("ARB RESUMED: API errors cleared")
            return
        if "exposure" in self.state.pause_reason:
            total = sum(p.combined_cost for p in self.state.open_positions.values())
            if total < self.config["max_total_exposure_usdc"]:
                self.state.paused = False
                self.state.pause_reason = ""
                emit_event({"strategy": STRATEGY_ARB, "asset": "", "event_type": EVENT_RESUMED, "reason": "exposure below limit"})
                logger.info("ARB RESUMED: exposure below limit")

    def _total_exposure(self) -> float:
        return sum(
            p.combined_cost for p in self.state.open_positions.values() if p.status == "pending_resolution"
        )

    def _has_open_position(self, market_slug: str) -> bool:
        return market_slug in self.state.open_positions

    async def _execute_arb(self, mkt: ArbMarketInfo, yes_ask: float, no_ask: float, spread: float) -> None:
        """Fire YES+NO buys, handle fills/orphan."""
        bal_before = self.order_client.get_balance_usd()
        size_usdc = min(
            self.config["max_trade_size_usdc"],
            self.order_client.get_balance_usd() / 2,  # Half per leg
        )
        if size_usdc < 10:
            logger.warning("ARB EXEC PATH: risk_check FAIL (insufficient balance: %.2f)", bal_before)
            return
        logger.info("ARB EXEC PATH: risk_check PASS (balance=%.2f size=%.2f)", bal_before, size_usdc)

        # Revalidate before submit
        try:
            books = await fetch_orderbooks([mkt.yes_token, mkt.no_token])
        except Exception:
            return
        by_id = {}
        for b in books:
            if not isinstance(b, dict):
                continue
            aid = b.get("asset_id") or b.get("assetId")
            if aid:
                by_id[aid] = b
        yes_ask_new = best_ask_from_book(by_id.get(mkt.yes_token, {}))
        no_ask_new = best_ask_from_book(by_id.get(mkt.no_token, {}))
        if yes_ask_new is None or no_ask_new is None:
            return
        spread_new = 1.0 - (yes_ask_new + no_ask_new)
        if spread_new < self.config["min_profit_threshold"]:
            logger.info("ARB EXEC PATH: revalidate FAIL (spread %.4f < threshold before submit)", spread_new)
            return
        logger.info("ARB EXEC PATH: revalidate PASS | order_placement ...")

        tick = 0.01
        price_yes = min(0.99, yes_ask_new + tick)
        price_no = min(0.99, no_ask_new + tick)

        order_yes = await self.order_client.place_limit_buy(
            mkt.yes_token, "Up", price_yes, size_usdc
        )
        order_no = await self.order_client.place_limit_buy(
            mkt.no_token, "Down", price_no, size_usdc
        )

        filled_yes = order_yes.status == "filled" if order_yes else False
        filled_no = order_no.status == "filled" if order_no else False

        if filled_yes and filled_no:
            cost = (order_yes.filled_size or 0) + (order_no.filled_size or 0)  # USD notional per leg
            bal_after = self.order_client.get_balance_usd()
            logger.info(
                "[PAPER TRADE] arb | %s | both | %.2f | yes=%.4f no=%.4f | balance_before=%.2f | balance_after=%.2f",
                mkt.asset, cost, price_yes, price_no, bal_before, bal_after,
            )
            self.state.open_positions[mkt.slug] = ArbPosition(
                market_slug=mkt.slug,
                asset=mkt.asset,
                yes_token=mkt.yes_token,
                no_token=mkt.no_token,
                yes_size=order_yes.filled_size or size_usdc,
                no_size=order_no.filled_size or size_usdc,
                yes_price=price_yes,
                no_price=price_no,
                combined_cost=cost,
                status="pending_resolution",
                filled_at=datetime.now(timezone.utc),
            )
            ts = datetime.now(timezone.utc).isoformat()
            append_arb_trade({
                "side": "buy", "outcome": "Up", "price": price_yes, "size": order_yes.filled_size or size_usdc,
                "pnl": None, "ts": ts, "asset": mkt.asset, "market_slug": mkt.slug, "event": "arb_fill",
            })
            append_arb_trade({
                "side": "buy", "outcome": "Down", "price": price_no, "size": order_no.filled_size or size_usdc,
                "pnl": None, "ts": ts, "asset": mkt.asset, "market_slug": mkt.slug, "event": "arb_fill",
            })
            emit_event({
                "strategy": STRATEGY_ARB,
                "asset": mkt.asset,
                "event_type": EVENT_ENTRY,
                "direction": "Up",
                "token_price": price_yes,
                "size_usd": order_yes.filled_size or size_usdc,
                "reason": "spread %.2f" % (spread * 100),
            })
            emit_event({
                "strategy": STRATEGY_ARB,
                "asset": mkt.asset,
                "event_type": EVENT_ENTRY,
                "direction": "Down",
                "token_price": price_no,
                "size_usd": order_no.filled_size or size_usdc,
                "reason": "spread %.2f" % (spread * 100),
            })
            logger.info(
                "ARB FILLED: %s yes=%.4f no=%.4f cost=%.2f spread=%.4f",
                mkt.asset, price_yes, price_no, cost, spread,
            )
            if getattr(self, "_get_dashboard_state", None) and getattr(self, "_set_dashboard_state", None):
                await self._sync_dashboard_state(self._get_dashboard_state, self._set_dashboard_state)
        elif filled_yes or filled_no:
            self.state.orphaned_markets.add(mkt.slug)
            self.state.paused = True
            self.state.pause_reason = "Orphaned position (one leg filled)"
            now_utc = datetime.now(timezone.utc)
            filled_sz = (order_yes.filled_size or size_usdc) if filled_yes else (order_no.filled_size or size_usdc)
            self.state.orphaned_details[mkt.slug] = {
                "asset": mkt.asset,
                "direction": "Up" if filled_yes else "Down",
                "size": filled_sz,
                "filled_at": now_utc.isoformat(),
                "combined_cost": filled_sz,
            }
            by_id = {}
            for b in books:
                if isinstance(b, dict):
                    aid = b.get("asset_id") or b.get("assetId")
                    if aid:
                        by_id[aid] = b
            if filled_yes:
                book = by_id.get(mkt.yes_token, self._book_by_token.get(mkt.yes_token, {}))
                best_bid = best_bid_from_book(book)
                if best_bid:
                    shares = (order_yes.filled_size or size_usdc) / price_yes
                    await self.order_client.place_limit_sell(
                        mkt.yes_token, "Up", max(0.01, best_bid - tick),
                        shares, price_yes,
                    )
            else:
                book = by_id.get(mkt.no_token, self._book_by_token.get(mkt.no_token, {}))
                best_bid = best_bid_from_book(book)
                if best_bid:
                    shares = (order_no.filled_size or size_usdc) / price_no
                    await self.order_client.place_limit_sell(
                        mkt.no_token, "Down", max(0.01, best_bid - tick),
                        shares, price_no,
                    )
            logger.warning("ARB ORPHANED: %s - reversing filled leg, auto-pause", mkt.asset)

    async def _prune_resolved_positions(self) -> None:
        """Remove positions whose market endDate has passed; log PnL."""
        now = datetime.now(timezone.utc)
        to_remove = []
        for slug, pos in self.state.open_positions.items():
            mkt = next((m for m in self._market_cache if m.slug == slug), None)
            if not mkt:
                continue
            end = _parse_end_date(mkt.end_date)
            if end and end <= now and pos.status == "pending_resolution":
                # Resolution: each share pays $1. Paired position gets $1 per share.
                if pos.yes_price > 0 and pos.no_price > 0:
                    pairs = min(
                        pos.yes_size / pos.yes_price,
                        pos.no_size / pos.no_price,
                    )
                else:
                    pairs = 0
                return_usd = pairs * 1.0
                realized = return_usd - pos.combined_cost
                if realized < 0:
                    self.state.realized_losses_1h.append((now.timestamp(), -realized))
                append_arb_trade({
                    "side": "sell",
                    "outcome": pos.asset,
                    "price": 1.0,
                    "size": pairs,
                    "pnl": round(realized, 4),
                    "ts": now.isoformat(),
                    "asset": pos.asset,
                    "market_slug": pos.market_slug,
                    "event": "resolution",
                    "combined_cost": pos.combined_cost,
                    "return_usd": return_usd,
                })
                pnl_pct = (realized / pos.combined_cost * 100) if pos.combined_cost > 0 else 0
                emit_event({
                    "strategy": STRATEGY_ARB,
                    "asset": pos.asset,
                    "event_type": "RESOLVED",
                    "token_price": 1.0,
                    "size_usd": pos.combined_cost,
                    "pnl_usd": round(realized, 4),
                    "pnl_pct": round(pnl_pct, 2),
                    "reason": "arb resolution",
                })
                self.order_client.credit_settlement_proceeds(return_usd)
                self.order_client.clear_positions_for_tokens([pos.yes_token, pos.no_token])
                if getattr(self, "_get_dashboard_state", None) and getattr(self, "_set_dashboard_state", None):
                    await self._sync_dashboard_state(self._get_dashboard_state, self._set_dashboard_state)
                logger.info(
                    "ARB RESOLUTION: %s yes=%.4f no=%.4f cost=%.2f outcome=1$ share, realized=%.2f",
                    pos.asset, pos.yes_price, pos.no_price, pos.combined_cost, realized,
                )
                to_remove.append(slug)
        for s in to_remove:
            self.state.open_positions.pop(s, None)

    async def _poll_cycle(self) -> None:
        """Single poll: fetch books, calc spreads, execute if profitable."""
        if self._should_refresh_cache():
            await self._refresh_market_cache()

        if not self._market_cache:
            return

        self._check_pause_conditions()
        self._check_resume_conditions()
        if self.state.paused:
            logger.debug("Arb paused: %s", self.state.pause_reason)
            return

        try:
            prices = await self._fetch_orderbooks_for_cache()
        except Exception:
            return
        self._check_resume_conditions()

        # When combined > this, orderbook is stale/corrupt (e.g. YES+NO both ~0.99)
        STALE_COMBINED = 1.10

        logger.info("ARB POLL: scanned %d markets (threshold=%.2f%%)", len(self._market_cache), self.config["min_profit_threshold"] * 100)

        stale_count = 0
        for mkt in self._market_cache:
            yes_ask, no_ask = prices.get(mkt.slug, (None, None))
            if yes_ask is None or no_ask is None:
                logger.info("ARB POLL: %s YES_ask=%s NO_ask=%s combined=N/A spread=N/A [SKIP: no prices]", mkt.asset, yes_ask, no_ask)
                continue
            combined = yes_ask + no_ask
            spread = 1.0 - combined
            is_stale = combined > STALE_COMBINED
            if is_stale:
                stale_count += 1

            log_level = logger.debug if is_stale else logger.info
            log_level(
                "ARB POLL: %s YES_ask=%.4f NO_ask=%.4f combined=%.4f spread=%.4f (%.2f%%)",
                mkt.asset, yes_ask, no_ask, combined, spread, spread * 100,
            )

            spread_ok = spread > self.config["min_profit_threshold"]
            has_pos = self._has_open_position(mkt.slug)
            exposure_ok = self._total_exposure() + self.config["max_trade_size_usdc"] * 2 <= self.config["max_total_exposure_usdc"]
            afford_ok = self.order_client.can_afford(self.config["max_trade_size_usdc"] * 2)

            log_level(
                "ARB EXEC PATH: %s | spread>threshold=%s (spread=%.4f) | no_position=%s | exposure_ok=%s | afford=%s",
                mkt.asset, "PASS" if spread_ok else "FAIL", spread, "PASS" if not has_pos else "FAIL", "PASS" if exposure_ok else "FAIL", "PASS" if afford_ok else "FAIL",
            )
            if not spread_ok:
                continue
            if has_pos:
                continue
            if not exposure_ok:
                continue
            if not afford_ok:
                continue

            logger.info("ARB OPPORTUNITY: %s spread=%.4f > threshold [ALL CHECKS PASS]", mkt.asset, spread)
            self._last_opportunity_ts = datetime.now(timezone.utc).isoformat()
            await self._execute_arb(mkt, yes_ask, no_ask, spread)
            return  # One execution per cycle

        if stale_count == len(self._market_cache) and self._market_cache:
            logger.info("ARB POLL: all %d markets stale (combined > %.2f) — orderbooks likely illiquid", len(self._market_cache), STALE_COMBINED)

        await self._prune_resolved_positions()

    async def _sync_dashboard_state(
        self,
        get_state: Callable[[], Any],
        set_state: Callable[[dict], Any],
    ) -> None:
        """Sync arb engine state to dashboard for API exposure. Uses async get/set when passed."""
        s = await get_state() if asyncio.iscoroutinefunction(get_state) else get_state()
        s = dict(s)  # Work on a copy when from async get
        s["arb_paused"] = self.state.paused
        s["arb_pause_reason"] = self.state.pause_reason
        s["arb_markets"] = [
            {
                "slug": m.slug,
                "asset": m.asset,
                "yes_token": m.yes_token,
                "no_token": m.no_token,
                "end_date": m.end_date,
                "question": m.question,
            }
            for m in self._market_cache
        ]
        s["arb_prices"] = {
            slug: {"yes_ask": y, "no_ask": n}
            for slug, (y, n) in self._last_arb_prices.items()
        }
        s["arb_last_opportunity_ts"] = self._last_opportunity_ts
        s["arb_positions"] = {
            slug: {
                "asset": p.asset,
                "yes_size": p.yes_size,
                "no_size": p.no_size,
                "combined_cost": p.combined_cost,
                "status": p.status,
            }
            for slug, p in self.state.open_positions.items()
        }
        s["arb_orphaned"] = [
            {"market_slug": slug, **d}
            for slug, d in self.state.orphaned_details.items()
            if slug in self.state.orphaned_markets
        ]
        if asyncio.iscoroutinefunction(set_state):
            await set_state(s)
        else:
            set_state(s)

    async def run_poll_loop(
        self,
        get_dashboard_state: Callable[[], dict] | None = None,
        set_dashboard_state: Callable[[dict], None] | None = None,
    ) -> None:
        """Dedicated arb polling loop. Optionally syncs state to dashboard."""
        self._get_dashboard_state = get_dashboard_state
        self._set_dashboard_state = set_dashboard_state
        interval_ms = self.config["poll_interval_ms"]
        interval_sec = interval_ms / 1000.0
        logger.info("Arb poll loop started, interval=%.1fs", interval_sec)

        while True:
            try:
                await self._poll_cycle()
                if get_dashboard_state and set_dashboard_state:
                    await self._sync_dashboard_state(get_dashboard_state, set_dashboard_state)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.exception("Arb poll error: %s", e)
            await asyncio.sleep(interval_sec)


async def _run_test_trades(
    engine: ArbEngine,
    order_client: OrderClient,
    sniper_engine: Any = None,
) -> None:
    """Place one $10 paper arb + one $10 paper sniper on BTC at startup to verify execution pipeline."""
    TEST_SIZE = 10.0
    btc_mkt = next((m for m in engine._market_cache if m.asset == "BTC"), None)
    if not btc_mkt:
        logger.warning("TEST TRADE: No BTC market in cache, skipping test trades")
        return

    bal_start = order_client.get_balance_usd()
    logger.info("TEST TRADE: Starting. balance=%.2f", bal_start)
    now_utc = datetime.now(timezone.utc)

    # 1. Paper arb: YES + NO on BTC
    try:
        await engine._fetch_orderbooks_for_cache()
    except Exception as e:
        logger.warning("TEST TRADE: Orderbook fetch failed: %s", e)
    yes_ask = engine._last_arb_prices.get(btc_mkt.slug, (None, None))[0]
    no_ask = engine._last_arb_prices.get(btc_mkt.slug, (None, None))[1]
    price_yes = (yes_ask or 0.5) + 0.01
    price_no = (no_ask or 0.5) + 0.01
    order_yes = await order_client.place_limit_buy(btc_mkt.yes_token, "Up", min(0.99, price_yes), TEST_SIZE)
    order_no = await order_client.place_limit_buy(btc_mkt.no_token, "Down", min(0.99, price_no), TEST_SIZE)
    filled_yes = order_yes.status == "filled" if order_yes else False
    filled_no = order_no.status == "filled" if order_no else False

    if filled_yes:
        append_arb_trade({
            "side": "buy", "outcome": "Up", "price": price_yes,
            "size": order_yes.filled_size or TEST_SIZE,
            "pnl": None, "ts": now_utc.isoformat(),
            "asset": "BTC", "market_slug": btc_mkt.slug, "event": "test_arb_fill",
        })
        emit_event({
            "strategy": STRATEGY_ARB, "asset": "BTC",
            "event_type": EVENT_ENTRY, "direction": "Up",
            "token_price": price_yes, "size_usd": TEST_SIZE,
            "reason": "test trade",
        })
    if filled_no:
        append_arb_trade({
            "side": "buy", "outcome": "Down", "price": price_no,
            "size": order_no.filled_size or TEST_SIZE,
            "pnl": None, "ts": now_utc.isoformat(),
            "asset": "BTC", "market_slug": btc_mkt.slug, "event": "test_arb_fill",
        })
        emit_event({
            "strategy": STRATEGY_ARB, "asset": "BTC",
            "event_type": EVENT_ENTRY, "direction": "Down",
            "token_price": price_no, "size_usd": TEST_SIZE,
            "reason": "test trade",
        })
    if filled_yes and filled_no:
        engine.state.open_positions[btc_mkt.slug] = ArbPosition(
            market_slug=btc_mkt.slug, asset="BTC",
            yes_token=btc_mkt.yes_token, no_token=btc_mkt.no_token,
            yes_size=order_yes.filled_size or TEST_SIZE,
            no_size=order_no.filled_size or TEST_SIZE,
            yes_price=price_yes, no_price=price_no,
            combined_cost=(order_yes.filled_size or TEST_SIZE) + (order_no.filled_size or TEST_SIZE),
            status="pending_resolution",
            filled_at=now_utc,
        )

    bal_after_arb = order_client.get_balance_usd()
    logger.info(
        "[PAPER TRADE] arb | BTC | both | %.2f | yes=%.4f no=%.4f | balance_before=%.2f | balance_after=%.2f",
        TEST_SIZE * 2 if (filled_yes and filled_no) else 0, price_yes, price_no, bal_start, bal_after_arb,
    )
    logger.info("TEST TRADE: arb orders filled_yes=%s filled_no=%s balance=%.2f", filled_yes, filled_no, bal_after_arb)

    # 2. Paper sniper: BTC UP
    bal_before_sniper = order_client.get_balance_usd()
    order_sniper = await order_client.place_limit_buy(btc_mkt.yes_token, "Up", min(0.99, price_yes), TEST_SIZE)
    filled_sniper = order_sniper.status == "filled" if order_sniper else False
    bal_after_sniper = order_client.get_balance_usd()

    if filled_sniper:
        try:
            from src.data.sniper_db import insert_sniper_trade
            insert_sniper_trade({
                "window_id": btc_mkt.slug, "asset": "BTC",
                "direction": "Up",
                "entry_time": now_utc.isoformat(),
                "entry_price": price_yes, "size_usdc": TEST_SIZE,
                "entry_token_price": price_yes,
            })
        except Exception as e:
            logger.warning("TEST TRADE: Failed to insert sniper trade: %s", e)
        emit_event({
            "strategy": STRATEGY_SNIPER, "asset": "BTC",
            "event_type": EVENT_ENTRY, "direction": "Up",
            "token_price": price_yes, "size_usd": TEST_SIZE,
            "reason": "test trade",
        })
        if sniper_engine:
            from src.sniper.engine import SniperPosition
            pos = SniperPosition(
                window_id=btc_mkt.slug, asset="BTC", direction="Up",
                token_id=btc_mkt.yes_token,
                entry_time=now_utc,
                entry_minute=3.0, entry_token_price=price_yes,
                size_usdc=TEST_SIZE, confidence=99.0, open_price=price_yes,
            )
            sniper_engine._positions[sniper_engine._position_key(btc_mkt.slug, "BTC")] = pos

    logger.info(
        "[PAPER TRADE] sniper | BTC | Up | %.2f | %.4f | balance_before=%.2f | balance_after=%.2f",
        TEST_SIZE, price_yes, bal_before_sniper, bal_after_sniper,
    )
    logger.info("TEST TRADE: sniper filled=%s balance=%.2f", filled_sniper, bal_after_sniper)
    if filled_yes and filled_no and filled_sniper:
        logger.info("TEST TRADE: Pipeline OK. All 3 paper orders filled. Balance debited correctly.")
    else:
        logger.warning("TEST TRADE: Some orders not filled - check orderbooks. filled_yes=%s filled_no=%s sniper=%s", filled_yes, filled_no, filled_sniper)

    # Force immediate dashboard sync after test trades (use async for lock safety)
    await engine._sync_dashboard_state(get_dashboard_state_async, set_dashboard_state_async)
    if sniper_engine:
        await sniper_engine._sync_dashboard_state(get_dashboard_state_async, set_dashboard_state_async)


async def run_arb_bot(start_dashboard: bool = True, sniper_enabled: bool = False, test_trade: bool = False) -> None:
    """Run arb bot: discovery, poll loop, optional dashboard. Optionally run sniper strategy."""
    config = load_arb_config()
    logger.info("Starting arb bot for markets: %s", config["markets"])

    settings = None
    try:
        from pathlib import Path
        import yaml
        from src.polymarket.models import AppSettings
        config_path = Path(__file__).resolve().parent.parent / "config" / "settings.yaml"
        with open(config_path) as f:
            settings = AppSettings.model_validate(yaml.safe_load(f))
    except Exception:
        pass

    order_client = create_order_client(settings)
    engine = ArbEngine(order_client=order_client)
    sniper_engine = None
    if sniper_enabled:
        try:
            from src.sniper.engine import SniperEngine
            sniper_engine = SniperEngine(order_client=order_client)
        except ImportError as e:
            logger.warning("Sniper strategy not available: %s", e)

    logger.info("Paper balance: %.2f USD (starting)", order_client.get_balance_usd())

    # Bootstrap market cache so dashboard has token IDs immediately
    await engine._refresh_market_cache()

    if test_trade:
        await _run_test_trades(engine, order_client, sniper_engine)

    # Fetch initial orderbooks so heatmap displays on first load
    if engine._market_cache:
        try:
            await engine._fetch_orderbooks_for_cache()
        except Exception as e:
            logger.warning("Initial arb orderbook fetch failed: %s", e)

    now_utc = datetime.now(timezone.utc)
    arb_markets = [
        {
            "slug": m.slug,
            "asset": m.asset,
            "yes_token": m.yes_token,
            "no_token": m.no_token,
            "end_date": m.end_date,
            "question": m.question,
        }
        for m in engine._market_cache
    ]
    arb_state = {
        "arb_paused": engine.state.paused,
        "arb_pause_reason": engine.state.pause_reason,
        "arb_markets": arb_markets,
        "arb_positions": {
            slug: {
                "asset": p.asset,
                "yes_size": p.yes_size,
                "no_size": p.no_size,
                "combined_cost": p.combined_cost,
                "status": p.status,
            }
            for slug, p in engine.state.open_positions.items()
        },
        "arb_prices": {
            slug: {"yes_ask": y, "no_ask": n}
            for slug, (y, n) in engine._last_arb_prices.items()
        },
        "order_client": order_client,
        "arb_engine": engine,
        "session_start_time": now_utc.isoformat(),
        "arb_last_opportunity": {},
    }
    set_dashboard_state({**get_dashboard_state(), **arb_state})

    tasks = [asyncio.create_task(engine.run_poll_loop(get_dashboard_state=get_dashboard_state_async, set_dashboard_state=set_dashboard_state_async))]

    if sniper_engine:
        tasks.append(asyncio.create_task(
            sniper_engine.run_loop(get_dashboard_state=get_dashboard_state_async, set_dashboard_state=set_dashboard_state_async)
        ))

    if start_dashboard:
        from src.ui.dashboard import start_dashboard
        tasks.append(asyncio.create_task(start_dashboard()))

    try:
        await asyncio.gather(*tasks)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
