"""Tick size rounding tests - critical for order placement."""

import pytest

from src.strategy.both_sides_discount import round_to_tick


def test_round_to_tick_basic():
    assert round_to_tick(0.501, 0.001) == 0.501
    assert round_to_tick(0.5014, 0.001) == 0.501
    assert round_to_tick(0.5016, 0.001) == 0.502


def test_round_to_tick_half():
    # Python round() uses banker's rounding (half to even)
    assert round_to_tick(0.501, 0.001) == 0.501
    assert round_to_tick(0.5005, 0.001) in (0.5, 0.501)  # implementation-dependent


def test_round_to_tick_larger_tick():
    assert round_to_tick(0.48, 0.01) == 0.48
    assert round_to_tick(0.486, 0.01) == 0.49
    assert round_to_tick(0.484, 0.01) == 0.48


def test_round_to_tick_zero_tick():
    # Zero tick: no rounding (avoid div by zero)
    assert round_to_tick(0.501, 0) == 0.501


def test_round_to_tick_negative():
    # Edge case - typically we don't use negative prices
    assert round_to_tick(-0.501, 0.001) == -0.501
