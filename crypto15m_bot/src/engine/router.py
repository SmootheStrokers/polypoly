"""Allowlist validation, slug->token mapping, and subscription orchestration."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, TypedDict
import yaml

from src.polymarket.models import GammaMarket

# Polymarket event URL pattern: https://polymarket.com/event/<slug>
POLYMARKET_EVENT_URL_PATTERN = re.compile(
    r"https?://(?:www\.)?polymarket\.com/event/([^/?#]+)"
)


def extract_slug_from_input(input_value: str) -> str | None:
    """
    Extract event slug from either a raw slug or a full Polymarket URL.
    Returns the slug, or None if extraction fails.
    Examples:
        "btc-updown-15m-1771572600" -> "btc-updown-15m-1771572600"
        "https://polymarket.com/event/btc-updown-15m-1771572600" -> "btc-updown-15m-1771572600"
    """
    input_value = input_value.strip()
    if not input_value:
        return None
    # Check if it's a Polymarket event URL
    match = POLYMARKET_EVENT_URL_PATTERN.match(input_value)
    if match:
        return match.group(1)
    # Otherwise assume it's already a slug (no slashes, no protocol)
    if "/" not in input_value and ":" not in input_value:
        return input_value
    return None


class TokenMapping(TypedDict):
    """Mapping from outcome to token ID."""

    up: str
    down: str


def load_markets_config() -> dict[str, Any]:
    """Load markets.yaml config."""
    config_path = Path(__file__).resolve().parent.parent / "config" / "markets.yaml"
    with open(config_path) as f:
        return yaml.safe_load(f)


def validate_slug_allowlist(slug: str) -> bool:
    """Validate slug against allowlist. Returns True if valid."""
    config = load_markets_config()
    allowed_series: list[str] = config.get("allowed_series", [])

    # Slug format: btc-updown-15m-1771570800
    # Must match one of: btc-updown-15m-*, eth-updown-15m-*, sol-updown-15m-*, xrp-updown-15m-*
    for series in allowed_series:
        pattern = f"^{re.escape(series)}-[0-9]+$"
        if re.match(pattern, slug):
            return True
    return False


def get_token_mapping(market: GammaMarket) -> TokenMapping:
    """
    Extract Up/Down token mapping from market.
    outcomes order determines: first outcome -> first token, second -> second.
    """
    outcomes = market.outcomes_list()
    token_ids = market.token_ids_list()

    if len(outcomes) != 2 or len(token_ids) != 2:
        raise ValueError(
            f"Expected 2 outcomes and 2 token ids, got outcomes={outcomes}, tokens={token_ids}"
        )

    mapping: TokenMapping = {}
    for outcome, token_id in zip(outcomes, token_ids):
        outcome_lower = outcome.lower()
        if outcome_lower == "up":
            mapping["up"] = token_id
        elif outcome_lower == "down":
            mapping["down"] = token_id
        else:
            raise ValueError(f"Unknown outcome '{outcome}'; expected Up or Down")

    if "up" not in mapping or "down" not in mapping:
        raise ValueError(
            f"Could not map outcomes to Up/Down; outcomes={outcomes}"
        )

    return mapping
