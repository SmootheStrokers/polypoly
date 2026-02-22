"""Shared state for dashboard. Avoids circular imports."""

from __future__ import annotations

import asyncio
from typing import Any

_dashboard_state: dict[str, Any] = {}
_state_lock = asyncio.Lock()


def get_dashboard_state() -> dict[str, Any]:
    """Sync getter. Deprecated: use get_dashboard_state_async for concurrent safety."""
    return _dashboard_state


def set_dashboard_state(state: dict[str, Any]) -> None:
    """Sync setter. Deprecated: use set_dashboard_state_async for concurrent safety."""
    global _dashboard_state
    _dashboard_state.update(state)


async def get_dashboard_state_async() -> dict[str, Any]:
    """Thread/async-safe getter. Returns a copy of the state dict."""
    async with _state_lock:
        return dict(_dashboard_state)


async def set_dashboard_state_async(state: dict[str, Any]) -> None:
    """Thread/async-safe setter. Merges state into _dashboard_state."""
    async with _state_lock:
        _dashboard_state.update(state)
