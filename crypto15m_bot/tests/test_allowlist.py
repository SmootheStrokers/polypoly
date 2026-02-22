"""Slug allowlist validation tests."""

import pytest

from src.engine.router import validate_slug_allowlist


def test_valid_btc_slug():
    assert validate_slug_allowlist("btc-updown-15m-1771570800") is True
    assert validate_slug_allowlist("btc-updown-15m-12345") is True


def test_valid_eth_slug():
    assert validate_slug_allowlist("eth-updown-15m-1771570800") is True


def test_valid_sol_slug():
    assert validate_slug_allowlist("sol-updown-15m-1771570800") is True


def test_valid_xrp_slug():
    assert validate_slug_allowlist("xrp-updown-15m-1771570800") is True


def test_invalid_slug_wrong_series():
    assert validate_slug_allowlist("btc-updown-1h-1771570800") is False
    assert validate_slug_allowlist("eth-updown-1d-1771570800") is False


def test_invalid_slug_other_market():
    assert validate_slug_allowlist("fed-decision-in-october") is False
    assert validate_slug_allowlist("trump-election-2024") is False


def test_invalid_slug_missing_timestamp():
    assert validate_slug_allowlist("btc-updown-15m") is False


def test_invalid_slug_empty():
    assert validate_slug_allowlist("") is False
