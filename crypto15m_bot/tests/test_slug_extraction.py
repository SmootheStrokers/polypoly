"""Test slug extraction from URLs and raw slugs."""

import pytest

from src.engine.router import extract_slug_from_input


def test_extract_slug_from_raw_slug():
    assert extract_slug_from_input("btc-updown-15m-1771572600") == "btc-updown-15m-1771572600"
    assert extract_slug_from_input("eth-updown-15m-1771570800") == "eth-updown-15m-1771570800"


def test_extract_slug_from_full_url():
    assert (
        extract_slug_from_input("https://polymarket.com/event/btc-updown-15m-1771572600")
        == "btc-updown-15m-1771572600"
    )
    assert (
        extract_slug_from_input("https://www.polymarket.com/event/btc-updown-15m-1771572600")
        == "btc-updown-15m-1771572600"
    )


def test_extract_slug_strips_whitespace():
    assert extract_slug_from_input("  btc-updown-15m-1771572600  ") == "btc-updown-15m-1771572600"
    assert (
        extract_slug_from_input("  https://polymarket.com/event/btc-updown-15m-1771572600  ")
        == "btc-updown-15m-1771572600"
    )


def test_extract_slug_url_with_query_or_hash():
    # Our regex captures everything before /?# - so trailing junk would be in the slug
    # For clean URLs we're fine. If URL has ?foo=bar, the slug would be "btc-updown-15m-1771572600" 
    # since we match [^/?#]+ (non-greedy stop at ?, #, /)
    url = "https://polymarket.com/event/btc-updown-15m-1771572600?ref=something"
    result = extract_slug_from_input(url)
    assert result == "btc-updown-15m-1771572600"


def test_extract_slug_empty_returns_none():
    assert extract_slug_from_input("") is None
    assert extract_slug_from_input("   ") is None
