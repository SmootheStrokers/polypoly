"""Risk caps, kill switch, exposure checks."""

from __future__ import annotations

import time
from collections import deque
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.polymarket.models import Order


class RiskLimits:
    """Enforce risk limits — aggressive configuration."""

    def __init__(
        self,
        max_notional_per_market_usd: float = 2000.0,   # was 500
        max_total_notional_usd: float = 8000.0,         # was 1000
        max_orders_per_minute: int = 60,                # was 20
        max_loss_pct: float = 0.15,                     # 15% drawdown kill switch
        starting_balance: float = 23404.52,             # your current balance
    ):
        self.max_notional_per_market = max_notional_per_market_usd
        self.max_total_notional = max_total_notional_usd
        self.max_orders_per_minute = max_orders_per_minute
        self.max_loss_pct = max_loss_pct
        self.starting_balance = starting_balance
        self.realized_pnl = 0.0

        self._order_timestamps: deque[float] = deque(maxlen=1000)
        self._market_exposure: dict[str, float] = {}
        self._total_exposure = 0.0
        self._kill_switch = False
        self._kill_switch_reason: str = ""

    def trigger_kill_switch(self, reason: str = "manual") -> None:
        """Halt all new orders."""
        self._kill_switch = True
        self._kill_switch_reason = reason

    def reset_kill_switch(self) -> None:
        """Re-enable orders."""
        self._kill_switch = False
        self._kill_switch_reason = ""

    @property
    def kill_switch_active(self) -> bool:
        return self._kill_switch

    @property
    def kill_switch_reason(self) -> str:
        return self._kill_switch_reason

    def record_fill(self, market_id: str, notional_usd: float, pnl: float = 0.0) -> None:
        """Record a filled order and update PnL."""
        self._order_timestamps.append(time.time())
        self._market_exposure[market_id] = (
            self._market_exposure.get(market_id, 0) + notional_usd
        )
        self._total_exposure += notional_usd
        self.realized_pnl += pnl

        # Auto kill switch on drawdown breach
        loss_pct = abs(min(self.realized_pnl, 0)) / self.starting_balance
        if loss_pct >= self.max_loss_pct:
            self.trigger_kill_switch(
                reason=f"Max loss breached: {loss_pct:.1%} drawdown"
            )

    def release_exposure(self, market_id: str, notional_usd: float) -> None:
        """Release exposure when a position resolves."""
        current = self._market_exposure.get(market_id, 0)
        released = min(current, notional_usd)
        self._market_exposure[market_id] = current - released
        self._total_exposure = max(0.0, self._total_exposure - released)

    def can_place_order(
        self,
        market_id: str,
        notional_usd: float,
    ) -> tuple[bool, str]:
        """
        Check if placing order would exceed limits.
        Returns (allowed, reason) for better logging.
        """
        if self._kill_switch:
            return False, f"Kill switch active: {self._kill_switch_reason}"

        now = time.time()
        # Prune timestamps older than 60s
        while self._order_timestamps and self._order_timestamps[0] < now - 60:
            self._order_timestamps.popleft()

        if len(self._order_timestamps) >= self.max_orders_per_minute:
            return False, f"Order rate limit: {self.max_orders_per_minute}/min"

        market_exposure = self._market_exposure.get(market_id, 0)
        if market_exposure + notional_usd > self.max_notional_per_market:
            return False, (
                f"Market exposure limit: ${market_exposure:.2f} + "
                f"${notional_usd:.2f} > ${self.max_notional_per_market:.2f}"
            )

        if self._total_exposure + notional_usd > self.max_total_notional:
            return False, (
                f"Total exposure limit: ${self._total_exposure:.2f} + "
                f"${notional_usd:.2f} > ${self.max_total_notional:.2f}"
            )

        return True, "ok"

    def status(self) -> dict:
        """Return current risk state for dashboard."""
        return {
            "kill_switch": self._kill_switch,
            "kill_switch_reason": self._kill_switch_reason,
            "total_exposure": self._total_exposure,
            "max_total_exposure": self.max_total_notional,
            "realized_pnl": self.realized_pnl,
            "drawdown_pct": abs(min(self.realized_pnl, 0)) / self.starting_balance,
            "orders_last_minute": len(self._order_timestamps),
            "market_exposure": dict(self._market_exposure),
        }
