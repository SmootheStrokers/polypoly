"""Offline replay of recorded events into strategy engine."""

from __future__ import annotations

import json
from pathlib import Path
from typing import AsyncIterator


async def replay_raw_ndjson(run_dir: Path) -> AsyncIterator[dict]:
    """Yield events from raw.ndjson in order."""
    raw_path = Path(run_dir) / "raw.ndjson"
    if not raw_path.exists():
        return

    with open(raw_path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue
