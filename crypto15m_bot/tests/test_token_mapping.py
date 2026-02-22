"""Slug to token mapping and Up/Down assignment tests."""

import pytest

from src.engine.router import get_token_mapping
from src.polymarket.models import GammaMarket


def test_token_mapping_up_down_order():
    """First outcome Up -> first token; second Down -> second token."""
    market = GammaMarket(
        id="1",
        question="BTC 15m",
        slug="btc-updown-15m-123",
        conditionId="0x123",
        outcomes='["Up", "Down"]',
        clobTokenIds='["token_up_123", "token_down_456"]',
    )
    mapping = get_token_mapping(market)
    assert mapping["up"] == "token_up_123"
    assert mapping["down"] == "token_down_456"


def test_token_mapping_down_up_order():
    """If outcomes were reversed (Down, Up), mapping should still work."""
    market = GammaMarket(
        id="1",
        question="BTC 15m",
        slug="btc-updown-15m-123",
        conditionId="0x123",
        outcomes='["Down", "Up"]',
        clobTokenIds='["token_down_456", "token_up_123"]',
    )
    mapping = get_token_mapping(market)
    assert mapping["up"] == "token_up_123"
    assert mapping["down"] == "token_down_456"


def test_token_mapping_invalid_outcomes():
    """Must have exactly Up and Down."""
    market = GammaMarket(
        id="1",
        question="Invalid",
        slug="invalid-123",
        conditionId="0x123",
        outcomes='["Yes", "No"]',
        clobTokenIds='["t1", "t2"]',
    )
    with pytest.raises(ValueError):
        get_token_mapping(market)


def test_token_mapping_wrong_length():
    """Must have 2 outcomes and 2 tokens."""
    market = GammaMarket(
        id="1",
        question="Invalid",
        slug="invalid-123",
        conditionId="0x123",
        outcomes='["Up"]',
        clobTokenIds='["t1"]',
    )
    with pytest.raises(ValueError):
        get_token_mapping(market)
