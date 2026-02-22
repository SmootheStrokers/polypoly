"""Fee model and edge calculation tests."""

import pytest

from src.strategy.fee_model import (
    effective_cost,
    edge_after_fees,
    fee_bps_to_rate,
)


def test_fee_bps_to_rate():
    assert fee_bps_to_rate(0) == 0.0
    assert fee_bps_to_rate(100) == 0.01
    assert fee_bps_to_rate(1000) == 0.10
    assert fee_bps_to_rate(2000) == 0.20


def test_effective_cost_no_fees():
    cost = effective_cost(0.48, 0.52, 0)
    assert cost == 1.0
    assert abs(cost - 1.0) < 1e-9


def test_effective_cost_with_fees():
    # 20% total fee (maker + taker 10% each)
    cost = effective_cost(0.48, 0.52, 2000)
    assert abs(cost - 1.20) < 1e-9


def test_edge_after_fees_positive():
    # best_ask_up + best_ask_down = 0.95, fee 1% => cost 0.96, edge 4%
    edge = edge_after_fees(0.47, 0.48, 100)
    assert edge > 0
    assert abs(edge - 0.04) < 1e-6


def test_edge_after_fees_negative():
    # cost > 1 => negative edge
    edge = edge_after_fees(0.55, 0.50, 500)
    assert edge < 0


def test_edge_at_threshold():
    # 0.49+0.50=0.99, fee 0.2% (20 bps) => cost 0.992, edge 0.8%
    cost = effective_cost(0.49, 0.50, 20)
    edge = edge_after_fees(0.49, 0.50, 20)
    assert abs(cost - 0.992) < 1e-6
    assert abs(edge - 0.008) < 1e-6
