"""Both-sides discount strategy (risk-neutral pair discount)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from src.strategy.fee_model import edge_after_fees

if TYPE_CHECKING:
    from src.polymarket.models import GammaMarket, TokenBook

logger = logging.getLogger(__name__)


def round_to_tick(price: float, tick_size: float) -> float:
    """Round price to nearest tick. Critical for order placement."""
    if tick_size <= 0:
        return price
    return round(price / tick_size) * tick_size


def should_place_paired_orders(
    best_ask_up: float | None,
    best_ask_down: float | None,
    fee_bps: int,
    min_edge: float,
    accepting_orders: bool,
) -> tuple[bool, float]:
    """
    Determine if we should place paired orders.
    Returns (should_place, edge).
    """
    if not accepting_orders:
        return False, 0.0
    if best_ask_up is None or best_ask_down is None:
        return False, 0.0

    edge = edge_after_fees(best_ask_up, best_ask_down, fee_bps)
    return edge >= min_edge, edge


def apply_slippage_bps(price: float, slippage_bps: int, side: str) -> float:
    """Apply slippage: for buys, increase price (more aggressive)."""
    adj = price * (slippage_bps / 10_000.0)
    if side == "buy":
        return price + adj
    return price - adj


def compute_order_prices(
    best_ask_up: float,
    best_ask_down: float,
    tick_size: float,
    slippage_bps: int,
) -> tuple[float, float]:
    """Compute limit prices for both legs with slippage and tick rounding."""
    price_up = apply_slippage_bps(best_ask_up, slippage_bps, "buy")
    price_down = apply_slippage_bps(best_ask_down, slippage_bps, "buy")
    return (
        round_to_tick(price_up, tick_size),
        round_to_tick(price_down, tick_size),
    )


def should_sell_paired_positions(
    best_bid_up: float | None,
    best_bid_down: float | None,
    up_avg_price: float,
    down_avg_price: float,
    fee_bps: int,
    min_profit_bps: float,
) -> tuple[bool, float]:
    """
    Should we sell paired positions for profit?
    Sell when: best_bid_up + best_bid_down - fees > cost_per_pair + min_profit
    Returns (should_sell, profit_per_pair).
    """
    if best_bid_up is None or best_bid_down is None:
        return False, 0.0
    if up_avg_price <= 0 or down_avg_price <= 0:
        return False, 0.0

    fee_rate = fee_bps / 10_000.0
    gross_proceeds = best_bid_up + best_bid_down - fee_rate
    cost_per_pair = up_avg_price + down_avg_price
    profit_per_pair = gross_proceeds - cost_per_pair
    min_profit = cost_per_pair * (min_profit_bps / 10_000.0)
    return profit_per_pair >= min_profit, profit_per_pair


def should_place_resting_bids(
    best_bid_up: float | None,
    best_bid_down: float | None,
    fee_bps: int,
    min_edge: float,
) -> tuple[bool, float]:
    """Should we place passive bid orders? Edge from bids = 1 - (bid_up + bid_down + fees)."""
    if best_bid_up is None or best_bid_down is None:
        return False, 0.0
    fee_rate = fee_bps / 10_000.0
    cost = best_bid_up + best_bid_down + fee_rate
    edge = 1.0 - cost
    return edge >= min_edge, edge


def compute_bid_prices(
    best_bid_up: float,
    best_bid_down: float,
    tick_size: float,
) -> tuple[float, float]:
    """Use best bid (join the queue) or +1 tick to improve queue position."""
    return (
        round_to_tick(best_bid_up, tick_size),
        round_to_tick(best_bid_down, tick_size),
    )


def compute_sell_prices(
    best_bid_up: float,
    best_bid_down: float,
    tick_size: float,
    slippage_bps: int,
) -> tuple[float, float]:
    """Compute limit sell prices (slightly below best bid for aggression)."""
    price_up = apply_slippage_bps(best_bid_up, slippage_bps, "sell")
    price_down = apply_slippage_bps(best_bid_down, slippage_bps, "sell")
    return (
        round_to_tick(price_up, tick_size),
        round_to_tick(price_down, tick_size),
    )
