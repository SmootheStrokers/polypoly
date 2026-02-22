"""Fee computation for edge calculation."""

from __future__ import annotations


def fee_bps_to_rate(bps: int) -> float:
    """Convert basis points to decimal rate (e.g. 1000 bps -> 0.10)."""
    return bps / 10_000.0


def effective_cost(best_ask_up: float, best_ask_down: float, fee_bps: int) -> float:
    """
    Compute effective cost of buying both Up and Down at best ask.
    Returns cost per $1 payout pair (Up+Down = $1 at resolution).
    """
    fee_rate = fee_bps_to_rate(fee_bps)
    return best_ask_up + best_ask_down + fee_rate


def edge_after_fees(best_ask_up: float, best_ask_down: float, fee_bps: int) -> float:
    """
    Edge = 1.0 - effective_cost.
    Positive edge means buying both sides is profitable after fees.
    """
    cost = effective_cost(best_ask_up, best_ask_down, fee_bps)
    return 1.0 - cost
