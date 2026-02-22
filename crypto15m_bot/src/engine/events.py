"""Real-time event bus for dashboard. Push-based only — no polling for trade events."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

# Event types matching prompt spec
EVENT_SIGNAL = "SIGNAL"
EVENT_ENTRY = "ENTRY"
EVENT_EXIT = "EXIT"
EVENT_RESOLVED = "RESOLVED"
EVENT_PAUSED = "PAUSED"
EVENT_MISSED = "MISSED"
EVENT_RESUMED = "RESUMED"

STRATEGY_ARB = "ARB"
STRATEGY_SNIPER = "SNIPER"

# In-memory event buffer and SSE subscribers
_events: list[dict[str, Any]] = []
_event_id_counter = 0
_sse_subscribers: list[asyncio.Queue[dict | None]] = []
_MAX_EVENTS = 500


def emit_event(event: dict[str, Any]) -> None:
    """Emit event to dashboard. Appends to buffer and notifies all SSE subscribers."""
    global _event_id_counter
    _event_id_counter += 1
    ts = datetime.now(timezone.utc).isoformat()
    full: dict[str, Any] = {
        "id": _event_id_counter,
        "ts": ts,
        **event,
    }
    _events.append(full)
    if len(_events) > _MAX_EVENTS:
        _events.pop(0)
    for q in _sse_subscribers:
        try:
            q.put_nowait(full)
        except asyncio.QueueFull:
            pass


async def event_stream() -> AsyncIterator[str]:
    """SSE stream. Yields 'data: {json}\\n\\n' for each new event. Keepalive ping every 10s."""
    import json

    queue: asyncio.Queue[dict | None] = asyncio.Queue(maxsize=256)
    _sse_subscribers.append(queue)
    KEEPALIVE_INTERVAL = 10.0

    try:
        # Send all existing events first
        for e in _events[-100:]:  # Last 100 on connect
            yield f"data: {json.dumps(e)}\n\n"

        while True:
            try:
                ev = await asyncio.wait_for(queue.get(), timeout=KEEPALIVE_INTERVAL)
                if ev is None:
                    break
                yield f"data: {json.dumps(ev)}\n\n"
            except asyncio.TimeoutError:
                # Keepalive: send comment line to prevent connection timeout
                yield ": keepalive\n\n"
    finally:
        if queue in _sse_subscribers:
            _sse_subscribers.remove(queue)


def get_events_since(since_id: int = 0, limit: int = 200) -> list[dict[str, Any]]:
    """Return events with id > since_id (for initial load / reconnect)."""
    return [e for e in _events if e.get("id", 0) > since_id][-limit:]
