"""Typed models for Polymarket API and internal data structures."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


# --- Gamma API models ---


class GammaMarket(BaseModel):
    """Market metadata from Gamma API."""

    id: str
    question: str
    slug: str
    conditionId: str
    outcomes: str  # JSON string like '["Up", "Down"]'
    clobTokenIds: str  # JSON string with [token_up, token_down]
    makerBaseFee: int = 0  # bps
    takerBaseFee: int = 0  # bps
    orderPriceMinTickSize: float = 0.01
    orderMinSize: float = 1.0
    feesEnabled: bool = True
    feeType: str | None = None
    startDate: str | None = None
    endDate: str | None = None
    acceptingOrders: bool = True
    enableOrderBook: bool = True

    def outcomes_list(self) -> list[str]:
        """Parse outcomes JSON string."""
        import json
        try:
            return json.loads(self.outcomes)
        except (json.JSONDecodeError, TypeError):
            return []

    def token_ids_list(self) -> list[str]:
        """Parse clobTokenIds JSON string."""
        import json
        try:
            return json.loads(self.clobTokenIds)
        except (json.JSONDecodeError, TypeError):
            return []

    @property
    def fee_bps(self) -> int:
        """Total fee in basis points (maker + taker)."""
        return self.makerBaseFee + self.takerBaseFee


# --- Token / orderbook models ---


class TokenBook(BaseModel):
    """In-memory orderbook for a single token."""

    token_id: str
    outcome: str  # "Up" or "Down"
    best_bid: float | None = None
    best_ask: float | None = None
    spread: float | None = None
    last_trade_price: float | None = None
    last_trade_side: str | None = None
    last_trade_size: float | None = None
    tick_size: float = 0.01
    bids: list[tuple[float, float]] = Field(default_factory=list)
    asks: list[tuple[float, float]] = Field(default_factory=list)


# --- Order / position models ---


class Order(BaseModel):
    """Order (paper or live)."""

    order_id: str
    token_id: str
    outcome: str
    side: str  # "buy" | "sell"
    price: float
    size: float
    filled_size: float = 0.0
    status: str = "open"  # open | filled | cancelled
    created_at: datetime = Field(default_factory=datetime.utcnow)
    filled_at: datetime | None = None


class Position(BaseModel):
    """Position in a token."""

    token_id: str
    outcome: str
    size: float
    avg_price: float = 0.0


# --- WebSocket event models ---


class WSBookEvent(BaseModel):
    """Book snapshot event."""

    type: str = "book"
    asset_id: str
    bids: list[list[float]] = Field(default_factory=list)
    asks: list[list[float]] = Field(default_factory=list)


class WSPriceChangeEvent(BaseModel):
    """Price change incremental update."""

    type: str = "price_change"
    asset_id: str
    price: float
    size: float
    side: str  # "buy" | "sell"


class WSBestBidAskEvent(BaseModel):
    """Best bid/ask update (custom feature)."""

    type: str = "best_bid_ask"
    asset_id: str
    best_bid: float | None = None
    best_ask: float | None = None


class WSLastTradeEvent(BaseModel):
    """Last trade price event."""

    type: str = "last_trade_price"
    asset_id: str
    price: float
    size: float | None = None
    side: str | None = None


class WSTickSizeEvent(BaseModel):
    """Tick size change event."""

    type: str = "tick_size_change"
    asset_id: str
    tick_size: float


# --- Config models ---


class ModeConfig(BaseModel):
    """Mode settings (paper/live, balance)."""

    paper_default: bool = True
    starting_balance_usd: float = 23404.52


class StrategyConfig(BaseModel):
    """Strategy settings."""

    min_edge: float = 0.0001
    min_edge_near: float = 0.00002
    slippage_bps: int = 35
    order_size_usd: float = 35.0
    rebalance_step_usd: float = 10.0
    max_open_orders: int = 16
    min_seconds_before_close: int = 4
    opportunistic_edge_multiplier: float = 0.2
    min_sell_profit_bps: int = 0
    min_edge_bid: float = 0.00005
    near_edge_size_ratio: float = 0.8


class RiskConfig(BaseModel):
    """Risk limits."""

    max_notional_per_market_usd: float = 500.0
    max_total_notional_usd: float = 1000.0
    max_orders_per_minute: int = 20
    max_loss_pct: float = 0.15  # 15% drawdown kill switch
    leg_timeout_seconds: float = 2.0


class SystemConfig(BaseModel):
    """System settings."""

    ws_ping_seconds: int = 10
    ws_reconnect_backoff_seconds: list[int] = Field(default_factory=lambda: [1, 2, 5, 10, 20])
    market_refresh_seconds: int = 30


class RecordingConfig(BaseModel):
    """Recording settings."""

    enabled: bool = True
    dir: str = "./runs"


class AppSettings(BaseModel):
    """Full application settings."""

    mode: ModeConfig = Field(default_factory=ModeConfig)
    strategy: StrategyConfig = Field(default_factory=StrategyConfig)
    risk: RiskConfig = Field(default_factory=RiskConfig)
    system: SystemConfig = Field(default_factory=SystemConfig)
    recording: RecordingConfig = Field(default_factory=RecordingConfig)
