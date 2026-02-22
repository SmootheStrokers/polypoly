"""Paper/live order abstraction. Paper mode works without API keys."""

from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from src.polymarket.models import Order, Position

if TYPE_CHECKING:
    from src.polymarket.models import TokenBook

logger = logging.getLogger(__name__)


class OrderClient:
    """Unified interface for paper and live order placement."""

    def __init__(self, is_live: bool = False, starting_balance_usd: float = 23404.52):
        self.is_live = is_live
        self._open_orders: dict[str, Order] = {}
        self._positions: dict[str, Position] = {}
        self._orderbooks: dict[str, TokenBook] = {}  # Set by engine
        self._starting_balance_usd = starting_balance_usd
        self._balance_usd = starting_balance_usd  # Current available (paper mode)
        self._total_cost_usd = 0.0  # Total spent on fills (for PnL)
        self._total_sell_proceeds_usd = 0.0
        self._session_stats = {
            "buy_orders_placed": 0,
            "sell_orders_placed": 0,
            "buy_fills": 0,
            "sell_fills": 0,
            "trades": [],  # [{side, outcome, price, size, pnl, ts}]
            "peak_balance": starting_balance_usd,
            "min_balance": starting_balance_usd,
        }

    def set_orderbooks(self, orderbooks: dict[str, TokenBook]) -> None:
        """Inject orderbook state for paper fill simulation."""
        self._orderbooks = orderbooks

    def update_orderbooks(self, orderbooks: dict[str, TokenBook]) -> None:
        """Merge additional orderbooks for paper fill (e.g. sniper tokens)."""
        self._orderbooks.update(orderbooks)

    def can_afford(self, cost_usd: float) -> bool:
        """Check if we have enough balance for a given cost (paper mode)."""
        if self.is_live:
            return True  # Live mode: assume external balance
        return self._balance_usd >= cost_usd

    def get_balance_usd(self) -> float:
        """Current available balance (paper mode)."""
        return self._balance_usd

    def get_starting_balance_usd(self) -> float:
        """Starting balance (paper mode)."""
        return self._starting_balance_usd

    def get_cost_deployed_usd(self) -> float:
        """Total cost spent on fills so far (paper mode)."""
        return self._total_cost_usd

    def get_session_stats(self) -> dict:
        """Session statistics for end-of-run summary."""
        s = dict(self._session_stats)
        s["current_balance"] = self._balance_usd
        s["total_cost_usd"] = self._total_cost_usd
        s["total_sell_proceeds_usd"] = self._total_sell_proceeds_usd
        realized = sum(t.get("pnl") or 0 for t in s["trades"] if t.get("side") == "sell")
        s["realized_pnl_from_sells"] = round(realized, 4)
        if len(s["trades"]) > 500:  # Cap for JSON
            s["trades"] = s["trades"][-500:]
        return s

    def _deduct_on_fill(self, cost_usd: float, outcome: str = "buy") -> None:
        """Deduct cost from balance when a fill occurs (paper mode)."""
        if not self.is_live:
            self._balance_usd -= cost_usd
            logger.info("BALANCE DEBIT: %.2f for %s fill, new balance: %.2f", cost_usd, outcome, self._balance_usd)
            self._total_cost_usd += cost_usd
            self._session_stats["min_balance"] = min(
                self._session_stats["min_balance"], self._balance_usd
            )

    async def place_limit_buy(
        self,
        token_id: str,
        outcome: str,
        price: float,
        size: float,
    ) -> Order:
        """Place limit buy. Paper: simulates fill if price >= best_ask."""
        order = Order(
            order_id=str(uuid.uuid4()),
            token_id=token_id,
            outcome=outcome,
            side="buy",
            price=price,
            size=size,
        )

        if self.is_live:
            # Stub: would call Polymarket CLOB API
            logger.warning("LIVE mode: order placement not implemented")
            self._open_orders[order.order_id] = order
            return order

        # Paper: fill immediately if price >= best_ask
        cost_usd = size  # size is order_size_usd
        book = self._orderbooks.get(token_id)
        self._session_stats["buy_orders_placed"] += 1
        if book and book.best_ask is not None and price >= book.best_ask:
            order.status = "filled"
            order.filled_size = size
            order.filled_at = datetime.utcnow()
            self._update_position(token_id, outcome, size, price)
            self._deduct_on_fill(cost_usd, outcome)
            self._session_stats["buy_fills"] += 1
            self._session_stats["trades"].append({
                "side": "buy", "outcome": outcome, "price": price, "size": size,
                "pnl": None, "ts": datetime.utcnow().isoformat(),
            })
            self._session_stats["peak_balance"] = max(
                self._session_stats["peak_balance"], self._balance_usd
            )
            logger.info("PAPER FILL: %s @ %.4f size %.2f (balance: %.2f)", outcome, price, size, self._balance_usd)
        else:
            self._open_orders[order.order_id] = order
            logger.info("PAPER ORDER: %s @ %.4f size %.2f (open)", outcome, price, size)

        return order

    def _update_position(self, token_id: str, outcome: str, size: float, price: float) -> None:
        """Update position after fill (buy)."""
        key = token_id
        if key in self._positions:
            p = self._positions[key]
            total_size = p.size + size
            avg = (p.avg_price * p.size + price * size) / total_size if total_size > 0 else 0
            self._positions[key] = Position(
                token_id=token_id,
                outcome=outcome,
                size=total_size,
                avg_price=avg,
            )
        else:
            self._positions[key] = Position(
                token_id=token_id,
                outcome=outcome,
                size=size,
                avg_price=price,
            )

    def _reduce_position_on_sell(
        self, token_id: str, outcome: str, shares: float, sell_price: float
    ) -> float:
        """
        Reduce position when selling. Returns proceeds (USD) added to balance.
        Position.size is USD notional (cost basis); shares = size / avg_price.
        """
        p = self._positions.get(token_id)
        if not p or p.size <= 0:
            return 0.0
        # Cap shares to what we have
        available_shares = p.size / p.avg_price if p.avg_price > 0 else 0
        shares = min(shares, available_shares)
        if shares <= 0:
            return 0.0
        cost_basis = shares * p.avg_price
        proceeds = shares * sell_price
        new_size = p.size - cost_basis
        if new_size <= 0.0001:  # Rounding
            del self._positions[token_id]
        else:
            self._positions[token_id] = Position(
                token_id=token_id,
                outcome=outcome,
                size=new_size,
                avg_price=p.avg_price,
            )
        return proceeds

    def _add_proceeds(self, usd: float) -> None:
        """Add sale proceeds to balance (paper mode)."""
        if not self.is_live:
            self._balance_usd += usd
            self._total_sell_proceeds_usd += usd
            self._session_stats["peak_balance"] = max(
                self._session_stats["peak_balance"], self._balance_usd
            )

    def credit_settlement_proceeds(self, usd: float, count_as_sell: bool = True) -> None:
        """Credit settlement return to balance (e.g. arb resolution at $1/share)."""
        self._add_proceeds(usd)
        if count_as_sell:
            self._session_stats["sell_fills"] += 1

    def record_resolution_sell(self) -> None:
        """Record a resolution (e.g. sniper loss) as a sell for dashboard count."""
        self._session_stats["sell_fills"] += 1

    def clear_positions_for_tokens(self, token_ids: list[str]) -> None:
        """Remove positions for given token IDs (e.g. after resolution)."""
        for tid in token_ids:
            self._positions.pop(tid, None)

    async def place_limit_sell(
        self,
        token_id: str,
        outcome: str,
        price: float,
        shares: float,
        avg_cost: float,
    ) -> Order | None:
        """
        Place limit sell. Paper: simulates fill if price <= best_bid.
        Returns order, or None if no position to sell.
        """
        p = self._positions.get(token_id)
        if not p or p.size <= 0:
            return None
        available_shares = p.size / p.avg_price if p.avg_price > 0 else 0
        shares = min(shares, available_shares)
        if shares <= 0:
            return None

        order = Order(
            order_id=str(uuid.uuid4()),
            token_id=token_id,
            outcome=outcome,
            side="sell",
            price=price,
            size=shares,  # Store shares for sell
        )

        if self.is_live:
            logger.warning("LIVE mode: sell not implemented")
            return order

        self._session_stats["sell_orders_placed"] += 1
        book = self._orderbooks.get(token_id)
        if book and book.best_bid is not None and price <= book.best_bid:
            order.status = "filled"
            order.filled_size = shares
            order.filled_at = datetime.utcnow()
            proceeds = self._reduce_position_on_sell(token_id, outcome, shares, price)
            self._add_proceeds(proceeds)
            cost_basis = shares * avg_cost
            self._session_stats["sell_fills"] += 1
            self._session_stats["trades"].append({
                "side": "sell", "outcome": outcome, "price": price, "size": shares,
                "pnl": round(proceeds - cost_basis, 4), "ts": datetime.utcnow().isoformat(),
            })
            logger.info(
                "PAPER SELL: %s @ %.4f shares %.2f, proceeds $%.2f (balance: %.2f)",
                outcome, price, shares, proceeds, self._balance_usd,
            )
        else:
            self._open_orders[order.order_id] = order

        return order

    def check_paper_sell_fills(self) -> None:
        """Check open paper SELL orders against orderbook for fills."""
        to_remove = []
        for order_id, order in list(self._open_orders.items()):
            if order.side != "sell" or order.status != "open":
                continue
            book = self._orderbooks.get(order.token_id)
            if book and book.best_bid is not None and order.price <= book.best_bid:
                order.status = "filled"
                order.filled_size = order.size
                order.filled_at = datetime.utcnow()
                p = self._positions.get(order.token_id)
                avg = p.avg_price if p and p.avg_price > 0 else 0.5
                proceeds = self._reduce_position_on_sell(
                    order.token_id, order.outcome, order.size, order.price
                )
                self._add_proceeds(proceeds)
                cost_basis = order.size * avg
                self._session_stats["sell_fills"] += 1
                self._session_stats["trades"].append({
                    "side": "sell", "outcome": order.outcome, "price": order.price, "size": order.size,
                    "pnl": round(proceeds - cost_basis, 4), "ts": datetime.utcnow().isoformat(),
                })
                logger.info(
                    "PAPER SELL (on update): %s @ %.4f shares %.2f (balance: %.2f)",
                    order.outcome, order.price, order.size, self._balance_usd,
                )
                to_remove.append(order_id)

        for oid in to_remove:
            self._open_orders.pop(oid, None)

    def check_paper_fills(self) -> None:
        """Check open paper orders (buys and sells) against orderbook for fills."""
        self.check_paper_sell_fills()
        to_remove = []
        for order_id, order in list(self._open_orders.items()):
            if order.status != "open":
                to_remove.append(order_id)
                continue
            if order.side == "sell":
                continue  # Sells handled by check_paper_sell_fills
            book = self._orderbooks.get(order.token_id)
            if book and book.best_ask is not None and order.price >= book.best_ask:
                order.status = "filled"
                order.filled_size = order.size
                order.filled_at = datetime.utcnow()
                self._update_position(order.token_id, order.outcome, order.size, order.price)
                self._deduct_on_fill(order.size, order.outcome)
                self._session_stats["buy_fills"] += 1
                self._session_stats["trades"].append({
                    "side": "buy", "outcome": order.outcome, "price": order.price, "size": order.size,
                    "pnl": None, "ts": datetime.utcnow().isoformat(),
                })
                logger.info("PAPER FILL (on update): %s @ %.4f size %.2f (balance: %.2f)", order.outcome, order.price, order.size, self._balance_usd)
                to_remove.append(order_id)

        for oid in to_remove:
            self._open_orders.pop(oid, None)

    async def cancel_order(self, order_id: str) -> bool:
        """Cancel order. Paper: remove from open orders."""
        if order_id in self._open_orders:
            self._open_orders[order_id].status = "cancelled"
            del self._open_orders[order_id]
            return True
        return False

    async def get_open_orders(self) -> list[Order]:
        """Get open orders."""
        return [o for o in self._open_orders.values() if o.status == "open"]

    async def get_positions(self) -> list[Position]:
        """Get current positions."""
        return list(self._positions.values())

    def compute_paper_settlement_pnl(
        self, up_token_id: str, down_token_id: str
    ) -> dict[str, float]:
        """
        Compute paper PnL at settlement (market closed).
        Risk-neutral pairs: min(up_shares, down_shares) pairs settle at $1 each.
        Position.size is USD notional; shares = size / avg_price.
        """
        up_pos = self._positions.get(up_token_id)
        down_pos = self._positions.get(down_token_id)
        up_size_usd = up_pos.size if up_pos else 0.0
        down_size_usd = down_pos.size if down_pos else 0.0
        up_avg = up_pos.avg_price if up_pos and up_pos.avg_price > 0 else 1.0
        down_avg = down_pos.avg_price if down_pos and down_pos.avg_price > 0 else 1.0

        up_shares = up_size_usd / up_avg if up_avg > 0 else 0.0
        down_shares = down_size_usd / down_avg if down_avg > 0 else 0.0
        pairs_shares = min(up_shares, down_shares)

        paired_cost = pairs_shares * (up_avg + down_avg) if pairs_shares > 0 else 0.0
        paired_return = pairs_shares * 1.0  # Each share pays $1 at settlement
        pnl_usd = paired_return - paired_cost

        final_balance_usd = self._balance_usd + paired_return

        return {
            "paired_shares": pairs_shares,
            "paired_cost_usd": paired_cost,
            "paired_return_usd": paired_return,
            "pnl_usd": pnl_usd,
            "final_balance_usd": final_balance_usd,
            "up_unpaired_shares": up_shares - pairs_shares,
            "down_unpaired_shares": down_shares - pairs_shares,
        }


def create_order_client(settings=None) -> OrderClient:
    """Create order client. PAPER TRADING ONLY — no live orders, no Polymarket account connection.
    Reads starting_balance_usd from settings when available; else from config/settings.yaml; else 23404.52."""
    live = False  # Paper-only: live trading disabled. All orders are simulated.
    balance = 23404.52
    if settings and hasattr(settings, "mode"):
        balance = getattr(settings.mode, "starting_balance_usd", 23404.52)
    else:
        try:
            from pathlib import Path
            import yaml
            from src.polymarket.models import AppSettings
            config_path = Path(__file__).resolve().parent.parent / "config" / "settings.yaml"
            with open(config_path) as f:
                cfg = AppSettings.model_validate(yaml.safe_load(f))
            balance = getattr(cfg.mode, "starting_balance_usd", 23404.52)
        except Exception:
            pass
    return OrderClient(is_live=live, starting_balance_usd=balance)
