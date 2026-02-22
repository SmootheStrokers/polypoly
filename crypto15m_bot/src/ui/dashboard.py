"""FastAPI local dashboard - HTML UI + JSON API."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

app = FastAPI(title="Polymarket 15m Bot Dashboard")

# Serve static assets (dashboard.css)
_static_dir = Path(__file__).resolve().parent / "static"
if _static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(_static_dir)), name="static")


@app.get("/favicon.ico")
async def favicon() -> Response:
    """Avoid 404 for favicon requests."""
    return Response(status_code=204)


def get_state() -> dict[str, Any]:
    """Get shared dashboard state."""
    from src.engine.state import get_dashboard_state
    return get_dashboard_state()


@app.get("/status")
async def status() -> dict[str, Any]:
    """WS connected, slug, last tick time, window end, balance, market_closed, metrics."""
    s = get_state()
    client = s.get("order_client")
    balance = None
    starting_balance = None
    cost_deployed = None
    if client and hasattr(client, "get_balance_usd"):
        balance = client.get_balance_usd()
        starting_balance = client.get_starting_balance_usd()
        cost_deployed = client.get_cost_deployed_usd() if hasattr(client, "get_cost_deployed_usd") else None
    return {
        "ws_connected": s.get("ws_connected", False),
        "slug": s.get("slug", ""),
        "last_tick_time": s.get("last_tick_time"),
        "window_end_utc": s.get("window_end_utc"),
        "balance_usd": balance,
        "starting_balance_usd": starting_balance,
        "cost_deployed_usd": cost_deployed,
        "market_closed": s.get("market_closed", False),
        "settlement_data": s.get("settlement_data"),
        "token_mapping": s.get("token_mapping"),
        "session_start_time": s.get("session_start_time"),
        "arb_mode": bool(s.get("arb_engine")),
        "arb_last_opportunity_ts": s.get("arb_last_opportunity_ts"),
    }


@app.get("/debug-balance")
async def debug_balance() -> dict[str, Any]:
    """Debug endpoint: verify order_client identity and balance values."""
    s = get_state()
    client = s.get("order_client")
    if not client:
        return {"error": "no order_client in dashboard state"}
    return {
        "balance": client.get_balance_usd(),
        "starting": client.get_starting_balance_usd(),
        "cost_deployed": client.get_cost_deployed_usd() if hasattr(client, "get_cost_deployed_usd") else None,
        "client_id": id(client),
    }


@app.get("/market")
async def market() -> dict[str, Any]:
    """Best bid/ask for Up/Down, effective_cost, edge, fee_bps."""
    s = get_state()
    mkt = s.get("market")
    fee_bps = getattr(mkt, "fee_bps", 100) if mkt else 100
    return {
        "best_bid_up": s.get("best_bid_up"),
        "best_ask_up": s.get("best_ask_up"),
        "best_bid_down": s.get("best_bid_down"),
        "best_ask_down": s.get("best_ask_down"),
        "effective_cost": s.get("effective_cost"),
        "edge": s.get("edge"),
        "fee_bps": fee_bps,
    }


@app.get("/positions")
async def positions() -> dict[str, Any]:
    """Current position sizes and exposure."""
    s = get_state()
    client = s.get("order_client")
    if not client:
        return {"positions": []}
    positions_list = await client.get_positions()
    return {
        "positions": [
            {"token_id": p.token_id, "outcome": p.outcome, "size": p.size, "avg_price": p.avg_price}
            for p in positions_list
        ],
    }


@app.get("/orders")
async def orders() -> dict[str, Any]:
    """Open orders."""
    s = get_state()
    client = s.get("order_client")
    if not client:
        return {"orders": []}
    orders_list = await client.get_open_orders()
    return {
        "orders": [
            {
                "order_id": o.order_id,
                "token_id": o.token_id,
                "outcome": o.outcome,
                "side": o.side,
                "price": o.price,
                "size": o.size,
                "status": o.status,
            }
            for o in orders_list
        ],
    }


@app.get("/config")
async def config() -> dict[str, Any]:
    """Current settings snapshot."""
    try:
        from pathlib import Path
        import yaml

        config_path = Path(__file__).resolve().parent.parent / "config" / "settings.yaml"
        with open(config_path) as f:
            out = yaml.safe_load(f)
            return out if isinstance(out, dict) else {}
    except Exception:
        return {}


@app.get("/arb-markets")
async def arb_markets() -> dict[str, Any]:
    """Arb market cache: token IDs for WebSocket subscription, REST prices for heatmap. Only populated in arb mode."""
    from src.arb.config import load_arb_config
    s = get_state()
    markets = s.get("arb_markets", [])
    arb_cfg = load_arb_config()
    return {
        "markets": markets,
        "arb_prices": s.get("arb_prices", {}),
        "token_ids": [tid for m in markets for tid in (m.get("yes_token"), m.get("no_token")) if tid],
        "min_profit_threshold": arb_cfg.get("min_profit_threshold", 0.03),
    }


@app.get("/ws-tokens")
async def ws_tokens() -> dict[str, Any]:
    """Token IDs for WebSocket. Sniper: 2 tokens. Arb: 8 tokens from 4 markets."""
    s = get_state()
    if s.get("arb_markets"):
        token_ids = [tid for m in s["arb_markets"] for tid in (m.get("yes_token"), m.get("no_token")) if tid]
        return {"token_ids": token_ids, "mode": "arb"}
    mapping = s.get("token_mapping") or {}
    token_ids = [mapping.get("up"), mapping.get("down")]
    token_ids = [t for t in token_ids if t]
    return {"token_ids": token_ids, "mode": "sniper"}


@app.get("/session-stats")
async def session_stats() -> dict[str, Any]:
    """Session stats, trade history, win rate. Arb + Sniper: merged when both enabled."""
    s = get_state()
    client = s.get("order_client")
    is_arb = bool(s.get("arb_markets"))

    if not client and not is_arb:
        return {"session_stats": {}, "trades": [], "win_rate": None, "trades_today": 0,
                "arb_trades": [], "sniper_trades": [], "arb_pnl_today": 0, "sniper_pnl_today": 0}

    if not is_arb:
        stats = client.get_session_stats()
        trades = stats.get("trades", [])
        sell_trades = [t for t in trades if t.get("side") == "sell" and t.get("pnl") is not None]
        wins = sum(1 for t in sell_trades if (t.get("pnl") or 0) > 0)
        total_resolved = len(sell_trades)
        win_rate = (wins / total_resolved * 100) if total_resolved > 0 else None
        return {
            "session_stats": stats,
            "trades": trades[-100:],
            "win_rate": win_rate,
            "trades_today": total_resolved,
            "wins": wins,
            "losses": total_resolved - wins,
            "arb_trades": [],
            "sniper_trades": [],
            "arb_pnl_today": 0,
            "sniper_pnl_today": 0,
        }

    from src.data.arb_trade_log import read_arb_trades
    arb_trades = read_arb_trades(limit=200)
    sniper_trades = []
    try:
        from src.data.sniper_db import get_recent_sniper_trades
        sniper_trades = get_recent_sniper_trades(limit=200)
    except Exception:
        pass

    arb_resolved = [t for t in arb_trades if t.get("side") == "sell" and t.get("pnl") is not None]
    sniper_resolved = [t for t in sniper_trades if t.get("outcome") and t["outcome"] in ("win", "loss")]

    arb_wins = sum(1 for t in arb_resolved if (t.get("pnl") or 0) > 0)
    sniper_wins = sum(1 for t in sniper_resolved if str(t.get("outcome", "")).lower() == "win")
    arb_pnl = sum(t.get("pnl", 0) for t in arb_resolved)
    sniper_pnl = sum(t.get("pnl", 0) for t in sniper_resolved)

    arb_win_rate = (arb_wins / len(arb_resolved) * 100) if arb_resolved else (100.0 if arb_trades else None)
    sniper_win_rate = (sniper_wins / len(sniper_resolved) * 100) if sniper_resolved else None

    stats = client.get_session_stats() if client else {}
    # Use order_client buy_fills and sell_fills as canonical (live counts from all strategies)

    merged_trades = []
    for t in arb_trades:
        merged_trades.append({"strategy": "arb", "side": t.get("side"), "outcome": t.get("outcome"),
                             "price": t.get("price"), "size": t.get("size"), "pnl": t.get("pnl"),
                             "ts": t.get("ts"), "asset": t.get("asset")})
    for t in sniper_trades:
        if t.get("outcome") in ("win", "loss"):
            merged_trades.append({"strategy": "sniper", "side": "sell", "outcome": t.get("outcome"),
                                 "price": t.get("exit_price"), "size": t.get("size_usdc"), "pnl": t.get("pnl"),
                                 "ts": t.get("exit_time"), "asset": t.get("asset")})
        else:
            merged_trades.append({"strategy": "sniper", "side": "buy", "outcome": "open",
                                 "price": t.get("entry_price"), "size": t.get("size_usdc"), "pnl": None,
                                 "ts": t.get("entry_time"), "asset": t.get("asset")})
    merged_trades.sort(key=lambda x: x.get("ts") or "", reverse=True)

    total_resolved = len(arb_resolved) + len(sniper_resolved)
    combined_win_rate = ((arb_wins + sniper_wins) / total_resolved * 100) if total_resolved > 0 else None

    return {
        "session_stats": {**stats},
        "trades": merged_trades[:100],
        "arb_trades": arb_trades,
        "sniper_trades": sniper_trades,
        "arb_pnl_today": round(arb_pnl, 2),
        "sniper_pnl_today": round(sniper_pnl, 2),
        "arb_win_rate": arb_win_rate,
        "sniper_win_rate": sniper_win_rate,
        "arb_wins": arb_wins,
        "arb_resolved": len(arb_resolved),
        "sniper_wins": sniper_wins,
        "sniper_resolved": len(sniper_resolved),
        "win_rate": combined_win_rate,
        "trades_today": total_resolved,
        "wins": arb_wins + sniper_wins,
        "losses": total_resolved - arb_wins - sniper_wins,
    }


@app.get("/arb-trade-history")
async def arb_trade_history(limit: int = 200) -> dict[str, Any]:
    """Persisted arb trades from disk. Available even when bot is not running."""
    try:
        from src.data.arb_trade_log import read_arb_trades
        trades = read_arb_trades(limit=limit)
        buy_fills = sum(1 for t in trades if t.get("side") == "buy")
        sell_trades = [t for t in trades if t.get("side") == "sell" and t.get("pnl") is not None]
        sell_fills = len(sell_trades)
        return {"trades": trades, "buy_fills": buy_fills, "sell_fills": sell_fills}
    except Exception:
        return {"trades": [], "buy_fills": 0, "sell_fills": 0}


@app.get("/bot-state")
async def bot_state() -> dict[str, Any]:
    """Bot state: RUNNING, PAUSED, WAITING. Arb: pause reason, resume estimate."""
    s = get_state()
    is_arb = bool(s.get("arb_markets"))
    if is_arb:
        paused = s.get("arb_paused", False)
        reason = s.get("arb_pause_reason", "")
        return {
            "mode": "arb",
            "state": "PAUSED" if paused else "RUNNING",
            "pause_reason": reason if paused else None,
            "estimated_resume": None,
        }
    ws = s.get("ws_connected", False)
    slug = s.get("slug", "")
    return {
        "mode": "sniper",
        "state": "RUNNING" if (ws and slug) else ("WAITING" if slug else "WAITING"),
        "pause_reason": None,
        "estimated_resume": None,
    }


@app.post("/resume")
async def resume_bot() -> dict[str, Any]:
    """Manual resume after auto-pause. Arb only."""
    from src.engine.events import STRATEGY_ARB, EVENT_RESUMED, emit_event
    s = get_state()
    engine = s.get("arb_engine")
    if not engine:
        raise HTTPException(status_code=400, detail="No arb engine (sniper mode)")
    engine.state.paused = False
    engine.state.pause_reason = ""
    emit_event({"strategy": STRATEGY_ARB, "asset": "", "event_type": EVENT_RESUMED, "reason": "manual resume"})
    return {"ok": True, "state": "RUNNING"}


@app.post("/kill")
async def kill_bot() -> dict[str, Any]:
    """Manual kill switch: pause arb engine and trigger risk kill if present."""
    from src.engine.events import emit_event
    s = get_state()
    engine = s.get("arb_engine")
    risk = s.get("risk_limits")
    if risk and hasattr(risk, "trigger_kill_switch"):
        risk.trigger_kill_switch("manual")
    if engine:
        engine.state.paused = True
        engine.state.pause_reason = "Manual kill switch"
    emit_event({"strategy": "SYSTEM", "event_type": "KILLED", "reason": "manual"})
    return {"ok": True, "state": "KILLED"}


@app.get("/kill-status")
async def kill_status() -> dict[str, Any]:
    """Current kill/pause state from arb engine."""
    s = get_state()
    engine = s.get("arb_engine")
    risk = s.get("risk_limits")
    result: dict[str, Any] = {
        "paused": engine.state.paused if engine else None,
        "reason": engine.state.pause_reason if engine else None,
    }
    if risk and hasattr(risk, "kill_switch_active"):
        result["kill_switch_active"] = risk.kill_switch_active
        result["kill_switch_reason"] = getattr(risk, "kill_switch_reason", "")
    return result


@app.get("/events")
async def events_sse():
    """Server-Sent Events stream - all trade events, state changes, missed opportunities. Push-based only."""
    from src.engine.events import event_stream
    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/events-initial")
async def events_initial(since_id: int = 0, limit: int = 200) -> dict[str, Any]:
    """Initial event load / reconnect. Returns events with id > since_id."""
    from src.engine.events import get_events_since
    return {"events": get_events_since(since_id=since_id, limit=limit)}


@app.get("/sniper-signals")
async def sniper_signals() -> dict[str, Any]:
    """Current sniper signals per market. Updated every 5s by sniper poll loop."""
    s = get_state()
    signals = s.get("sniper_signals", {})
    positions = s.get("sniper_positions", {})
    return {"signals": signals, "positions": positions}


@app.get("/spot-prices")
async def spot_prices() -> dict[str, Any]:
    """Spot prices for major assets (Coinbase primary when configured, else Kraken/Binance fallback)."""
    from src.data.price_client import fetch_ticker_prices
    assets = ["BTC", "ETH", "SOL", "XRP", "DOGE", "AVAX", "LINK", "MATIC", "BNB", "ADA"]
    try:
        prices = await fetch_ticker_prices(assets)
        return {a: round(p, 6) if p is not None else None for a, p in prices.items()}
    except Exception:
        return {a: None for a in assets}


@app.get("/market-data")
async def market_data() -> dict[str, Any]:
    """Watch list market data: spot, 24h change, volume, RSI, trend (Coinbase when configured)."""
    from src.data.coinbase_client import is_configured, fetch_all_watch_data
    watch_assets = [
        "DOGE", "AVAX", "LINK", "MATIC", "BNB", "ADA",
        "DOT", "ATOM", "UNI", "LTC", "XLM", "ALGO", "NEAR", "FIL", "ICP",
        "AAVE", "ETC", "XTZ", "SAND", "MANA", "CRV", "APT", "ARB", "OP", "INJ", "SEI",
    ]
    if is_configured():
        try:
            result = await fetch_all_watch_data(watch_assets)
            return {"assets": result}
        except Exception as e:
            logger.warning("/market-data Coinbase failed: %s", e)
    from src.data.price_client import fetch_ticker_prices
    prices = await fetch_ticker_prices(watch_assets)
    return {
        "assets": {
            a: {
                "spot": prices.get(a), "change_24h": None,
                "volume_24h": None, "high_24h": None,
                "low_24h": None, "rsi": None,
                "trend": None, "source": "kraken_fallback",
            }
            for a in watch_assets
        }
    }


@app.get("/klines/{asset}")
async def klines(asset: str) -> dict[str, Any]:
    """OHLCV candles for candlestick charts. 15m interval, 60 candles."""
    from src.data.coinbase_client import is_configured, fetch_candles, candles_to_ohlcv
    from src.data.price_client import fetch_klines
    from src.data.binance_client import klines_to_ohlcv
    from src.data.kraken_client import fetch_ohlc as kraken_fetch_ohlc

    asset = asset.upper()

    # 1. Try Coinbase (when configured)
    if is_configured():
        try:
            candles = await fetch_candles(asset, "FIFTEEN_MINUTE", 60)
            if candles:
                return {
                    "candles": [
                        {"o": float(c["open"]), "h": float(c["high"]),
                         "l": float(c["low"]),  "c": float(c["close"]),
                         "v": float(c["volume"]), "t": int(c["start"])}
                        for c in candles
                    ],
                    "asset": asset,
                    "source": "coinbase",
                }
        except Exception as e:
            logger.warning("/klines Coinbase failed: %s", e)

    # 2. Try price client (Kraken/Binance/CoinGecko with fallback chain)
    data = await fetch_klines(asset, "15m", 60)
    if data:
        opens, highs, lows, closes, volumes = klines_to_ohlcv(data)
        if len(closes) >= 2:
            return {
                "candles": [
                    {"o": opens[i], "h": highs[i], "l": lows[i], "c": closes[i],
                     "v": volumes[i], "t": int(data[i][0]) if i < len(data) else 0}
                    for i in range(len(closes))
                ],
                "asset": asset,
                "source": "price_client",
            }

    # 3. Direct Kraken fallback (when price_client returns empty)
    try:
        raw = await kraken_fetch_ohlc(asset, interval=15, limit=60)
        if raw and len(raw) >= 2:
            opens, highs, lows, closes, volumes = klines_to_ohlcv(raw)
            if len(closes) >= 2:
                return {
                    "candles": [
                        {"o": opens[i], "h": highs[i], "l": lows[i], "c": closes[i],
                         "v": volumes[i], "t": int(raw[i][0]) if i < len(raw) else 0}
                        for i in range(len(closes))
                    ],
                    "asset": asset,
                    "source": "kraken_direct",
                }
    except Exception as e:
        logger.warning("/klines Kraken direct failed for %s: %s", asset, e)

    return {"candles": [], "asset": asset, "source": "none"}


@app.get("/orderbook-depth/{token_id}")
async def orderbook_depth(token_id: str) -> dict[str, Any]:
    """Orderbook depth for YES token: top 5 bids and asks."""
    try:
        from src.polymarket.clob_client import fetch_orderbooks
        books = await fetch_orderbooks([token_id])
        if not books:
            return {"bids": [], "asks": [], "token_id": token_id}
        book = books[0] if books else {}
        if isinstance(book, dict):
            bids_raw = book.get("bids") or []
            asks_raw = book.get("asks") or []
        else:
            bids_raw, asks_raw = [], []
        def parse_level(lev):
            if isinstance(lev, dict):
                try:
                    return float(lev.get("price", 0)), float(lev.get("size", 0))
                except (TypeError, ValueError):
                    return 0.0, 0.0
            if isinstance(lev, (list, tuple)) and len(lev) >= 2:
                try:
                    return float(lev[0]), float(lev[1])
                except (TypeError, ValueError):
                    pass
            return 0.0, 0.0
        bids = [{"price": p, "size": s} for p, s in [parse_level(b) for b in bids_raw[:5]] if p > 0]
        asks = [{"price": p, "size": s} for p, s in [parse_level(a) for a in asks_raw[:5]] if p > 0]
        return {"bids": bids, "asks": asks, "token_id": token_id}
    except Exception:
        return {"bids": [], "asks": [], "token_id": token_id}


@app.get("/health")
async def health() -> dict[str, Any]:
    """System health: last success timestamps for data sources."""
    from datetime import datetime, timezone
    from src.data.coinbase_client import is_configured
    s = get_state()
    return {
        "kraken_last_ok": s.get("kraken_last_ok"),
        "clob_last_ok": s.get("clob_last_ok"),
        "gamma_last_ok": s.get("gamma_last_ok"),
        "coinbase_last_ok": s.get("coinbase_last_ok"),
        "coinbase_enabled": is_configured(),
        "ws_last_message": s.get("ws_last_message_ts"),
        "ws_state": s.get("ws_state", "disconnected"),
        "ws_consecutive_errors": s.get("ws_consecutive_errors", 0),
        "ws_reconnect_attempt": s.get("ws_reconnect_attempt"),
        "ws_disconnected_at": s.get("ws_disconnected_at"),
        "server_time": datetime.now(timezone.utc).isoformat(),
    }


@app.post("/ws-health")
async def ws_health(body: dict[str, Any]) -> dict[str, Any]:
    """Frontend reports WebSocket state. Backend has no direct WS visibility."""
    from src.engine.state import set_dashboard_state
    s = get_state()
    s["ws_state"] = body.get("state", "unknown")
    s["ws_last_message_ts"] = body.get("last_message_ts")
    s["ws_consecutive_errors"] = body.get("consecutive_errors", 0)
    if "reconnect_attempt" in body:
        s["ws_reconnect_attempt"] = body["reconnect_attempt"]
    if "disconnected_at" in body:
        s["ws_disconnected_at"] = body["disconnected_at"]
    set_dashboard_state(s)
    return {"ok": True}


@app.get("/live-positions")
async def live_positions() -> dict[str, Any]:
    """Combined arb + sniper positions for dashboard."""
    s = get_state()
    arb_positions = s.get("arb_positions", {})
    arb_orphaned = s.get("arb_orphaned", [])
    sniper_positions = s.get("sniper_positions", {})
    client = s.get("order_client")
    order_positions = []
    if client and hasattr(client, "get_positions"):
        order_positions = await client.get_positions()
    arb_list = [{"market_slug": slug, **p} for slug, p in arb_positions.items()]
    orphaned_with_status = [{"market_slug": o.get("market_slug"), "status": "orphaned", **{k: v for k, v in o.items() if k != "market_slug"}} for o in arb_orphaned]
    return {
        "arb": arb_list + orphaned_with_status,
        "sniper": [
            {"key": k, **p} for k, p in sniper_positions.items()
        ],
        "order_client": [
            {"token_id": p.token_id, "outcome": p.outcome, "size": p.size, "avg_price": p.avg_price}
            for p in order_positions
        ],
    }


@app.get("/news")
async def news(limit: int = 25) -> dict[str, Any]:
    """Crypto news and insights from RSS feeds (Cointelegraph, CoinDesk, etc.) and optional CryptoPanic."""
    try:
        from src.data.news_client import fetch_news
        items = await fetch_news(limit=limit)
        return {"items": items}
    except Exception:
        return {"items": []}


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Polymarket 15m Bot</title>
  <link rel="stylesheet" href="/static/dashboard.css">
</head>
<body>
  <nav class="nav-bar">
    <div class="nav-brand">
      <div class="nav-logo"></div>
      <span class="nav-title">POLYMARKET TERMINAL</span>
      <span class="paper-badge" title="Simulated funds only. No live orders or real money.">PAPER</span>
    </div>
    <div class="nav-pills" id="strategyPills">
      <span class="live-badge inactive" id="liveBadge">Sniper inactive</span>
    </div>
    <div class="nav-right">
      <div class="slug-form-wrap" id="slugFormWrap">
        <form class="slug-form" id="slugForm">
          <input type="text" id="slugInput" placeholder="btc-updown-15m-1771572600">
          <button type="submit" id="startBtn">Start Bot</button>
        </form>
        <p class="arb-mode-msg" id="arbModeMsg" style="display:none">Arb mode</p>
      </div>
      <span class="ws-indicator disconnected" id="wsIndicator">
        <span class="connection-dot disconnected" id="wsDot"></span>
        <span id="wsStatus">Disconnected</span>
      </span>
      <span class="balance-display" id="balanceDisplay">$0.00</span>
    </div>
  </nav>
  <p class="header-subtitle" id="headerSubtitle" style="display:none;padding:0 24px 8px">15-min Crypto Up/Down Sniper</p>

  <div class="summary-stats-row">
    <div class="banner-slot hidden" id="orphanBannerSlot"><div class="orphan-banner" id="orphanBanner"></div></div>
    <div class="banner-slot hidden" id="pauseBannerSlot"><div class="pause-banner running" id="pauseBanner">
      <div>
        <strong>Bot:</strong> <span id="botStateText">-</span>
        <span id="pauseReasonText" style="margin-left:8px"></span>
        <span id="pauseStrategyText" style="margin-left:8px;font-size:0.85rem"></span>
        <span id="pauseDurationText" style="margin-left:8px;font-size:0.85rem;color:var(--text-muted)"></span>
      </div>
      <button class="filter-btn filter-btn-accent" id="resumeBtn" style="display:none">Resume</button>
    </div></div>

    <div class="banner-slot hidden" id="pnlBannerSlot"><div class="pnl-banner neutral" id="pnlBanner">
      <div>
        <span class="pnl-main neutral" id="pnlBannerText">-</span>
        <span style="margin-left:6px;color:var(--text-muted);font-size:0.75rem" id="pnlBannerSub">-</span>
      </div>
      <div class="trading-summary" id="tradingSummary">
        <span><strong id="buyFillsCount">0</strong> buys</span>
        <span><strong id="sellFillsCount">0</strong> sells</span>
        <span>Deployed: <strong id="deployedAmount">$0</strong></span>
      </div>
    </div></div>

    <div class="trades-executed-card" id="tradesExecutedCard">
      <div>
        <div class="trades-label">Trades executed this session</div>
        <div class="trades-total" id="tradesTotalVal">0</div>
        <div class="trades-total-sub" id="tradesTotalSub">Bot not connected yet</div>
      </div>
      <div class="trades-breakdown">
        <span><strong id="tradesExecutedBuys">0</strong> buys</span>
        <span><strong id="tradesExecutedSells">0</strong> sells</span>
      </div>
    </div>
  </div>

  <div class="summary-stats-row" style="padding-bottom:24px">
  <div class="hero-metric-bar">
    <div class="hero-metric">
      <div class="hero-metric-label">BALANCE</div>
      <div class="hero-metric-value" id="heroBalanceVal">-</div>
    </div>
    <div class="hero-metric">
      <div class="hero-metric-label">TODAY P&L</div>
      <div class="hero-metric-value" id="heroPnlVal">-</div>
    </div>
    <div class="hero-metric">
      <div class="hero-metric-label">WIN RATE</div>
      <div class="hero-metric-value" id="heroWinRateVal">-</div>
    </div>
    <div class="hero-metric">
      <div class="hero-metric-label">TOTAL TRADES</div>
      <div class="hero-metric-value" id="heroTradesVal">-</div>
    </div>
    <div class="hero-metric">
      <div class="hero-metric-label">RETURN ON CAPITAL</div>
      <div class="hero-metric-value" id="heroROCVal">-</div>
    </div>
  </div>
  </div>

  <div class="candlestick-row" id="candlestickRow">
    <div class="candlestick-grid" id="candlestickGrid"></div>
  </div>

  <div class="main-grid">
      <section class="glass-panel grid-pulse" data-panel="pulse">
        <button class="panel-expand-btn" title="Expand" aria-label="Expand panel">&#x2916;</button>
        <h2 class="panel-label">Pulse Board</h2>
        <div class="pulse-grid">
          <div class="metric" id="balanceMetric">
            <div class="metric-label">Balance</div>
            <div class="metric-value" id="balanceVal">-</div>
            <div class="metric-sub available" id="balanceSub">-</div>
          </div>
          <div class="metric">
            <div class="metric-label">Today P&L</div>
            <div class="metric-value positive" id="pnlVal">-</div>
            <div class="metric-sub" id="pnlSub">vs starting balance</div>
            <div class="metric-sub" id="arbPnlSub">Arb: $0</div>
            <div class="metric-sub" id="sniperPnlSub">Sniper: $0</div>
          </div>
          <div class="metric">
            <div class="metric-label">Equity / Final</div>
            <div class="metric-value" id="recordVal">-</div>
            <div class="metric-sub" id="recordSub">-</div>
          </div>
          <div class="metric">
            <div class="metric-label">Win Rate <span class="metric-sub" id="tradesToday">· Today: 0</span></div>
            <div class="win-rate-wrap">
              <div class="win-rate-circle" id="winRateCircle">
                <div class="win-rate-circle-inner" id="winRateVal">-</div>
              </div>
              <div>
                <div class="metric-sub" id="arbWinRateSub">Arb: 100%</div>
                <div class="metric-sub" id="sniperWinRateSub">Sniper: -</div>
                <div class="metric-sub" id="avgProfitPerTrade">-</div>
              </div>
            </div>
          </div>
          <div class="timer-card">
            <span class="pill waiting" id="timerPill">WAITING</span>
            <div class="timer-value" id="timerVal">-</div>
            <div class="timer-label" id="timerLabel">Remaining in the current 15-minute window</div>
            <div class="timer-window-closed" id="timerWindowClosed" style="display:none">Window closed</div>
            <div class="metric-sub" style="margin-top:8px"><span class="pill synced" id="syncedPill">-</span></div>
          </div>
          <div class="metric drawdown-metric" id="drawdownMetric">
            <div class="metric-label">Drawdown</div>
            <div class="drawdown-gauge-wrap">
              <svg class="drawdown-gauge" id="drawdownGauge" viewBox="0 0 120 70" pointer-events="none">
                <path class="drawdown-bg" d="M 10 60 A 50 50 0 0 1 110 60"/>
                <path class="drawdown-fill" id="drawdownFill" d="M 10 60 A 50 50 0 0 1 110 60"/>
                <text class="drawdown-text" x="60" y="48" text-anchor="middle" id="drawdownPct">0%</text>
                <text class="drawdown-sub" x="60" y="62" text-anchor="middle">from peak</text>
                <line x1="110" y1="60" x2="110" y2="55" stroke="var(--danger)" stroke-width="1"/>
                <text x="110" y="52" text-anchor="middle" class="drawdown-limit">LIMIT</text>
              </svg>
            </div>
            <div class="metric-sub" id="drawdownPeak">Peak: -</div>
          </div>
        </div>
        <div class="nested-card" style="margin-top:16px">
          <div class="panel-label">Should the Bot Buy?</div>
          <div id="marketAssets">
            <div class="asset-row">
              <div>
                <span class="asset-name" id="assetName">-</span>
                <span class="asset-status" id="assetStatus">-</span>
              </div>
              <div style="text-align:right">
                <div class="asset-price" id="assetPrice">-</div>
                <div class="asset-change" id="costExplain">-</div>
              </div>
            </div>
            <div id="arbSummary" class="arb-summary" style="display:none">
              <span id="arbSummaryText">-</span>
            </div>
          </div>
          <div class="trade-status" id="tradeStatus">
            <span class="trade-status-icon" id="tradeStatusIcon">○</span>
            <span class="trade-status-text" id="tradeStatusText">Loading…</span>
            <button class="filter-btn filter-btn-accent" id="retryPollBtn" style="display:none;margin-left:8px">Retry</button>
          </div>
        </div>
      </section>

      <section class="glass-panel grid-heatmap" id="heatmapSection" data-panel="heatmap">
        <button class="panel-expand-btn" title="Expand" aria-label="Expand panel">&#x2916;</button>
        <div class="heatmap-section-header">
          <div class="heatmap-brand">
            <div class="heatmap-icon-wrap">
              <svg class="heatmap-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 3v18h18"/><path d="m19 9-5 5-4-4-3 3"/></svg>
            </div>
            <div>
              <h2 class="heatmap-title">Arb Opportunity Heatmap</h2>
              <p class="heatmap-meta">
                <span class="heatmap-meta-ws">
                  <span class="heatmap-ws-dot" id="heatmapWsDot"></span>
                  live WebSocket
                </span>
              </p>
            </div>
          </div>
          <div class="heatmap-status-bar">Live</div>
        </div>
        <div class="heatmap-grid" id="heatmapGrid"></div>
        <div class="heatmap-divider">
          <span>MARKET WATCH</span>
          <span class="heatmap-divider-line"></span>
          <span style="color:var(--text-muted);font-size:0.7rem">Coinbase · real-time · no Polymarket market</span>
        </div>
        <div class="heatmap-grid" id="watchCardGrid"></div>
      </section>

      <section class="glass-panel grid-feed trade-feed-section" style="overflow:hidden;padding:0" data-panel="feed">
        <button class="panel-expand-btn" title="Expand" aria-label="Expand panel">&#x2916;</button>
        <div class="trade-feed-header">
          <div class="trade-feed-brand">
            <span class="trade-feed-title">Trade Feed</span>
            <span class="trade-feed-live">
              <span class="live-dot"></span>
              Arb + Sniper
            </span>
          </div>
          <div class="trade-feed-filters filter-bar" id="activityFilterBar">
            <button class="feed-filter filter-btn active" data-filter="all">All</button>
            <button class="feed-filter filter-btn" data-filter="arb">ARB</button>
            <button class="feed-filter filter-btn" data-filter="sniper">SNIPER</button>
            <button class="feed-filter filter-btn" data-filter="missed">Missed</button>
          </div>
        </div>
        <div class="activity-feed" id="activityFeed">
          <div class="activity-item">
            <span class="activity-time">-</span>
            <span class="activity-msg" id="activityPlaceholder">Connecting to event stream…</span>
          </div>
        </div>
      </section>

      <section class="glass-panel grid-sniper" id="sniperSignalSection" data-panel="sniper">
        <button class="panel-expand-btn" title="Expand" aria-label="Expand panel">&#x2916;</button>
        <h2 class="panel-label">Sniper Signal Panel</h2>
        <p class="card-desc" style="margin-bottom:16px">RSI, MACD, BB, VWAP · updated every 5s</p>
        <div id="sniperSignalGrid"></div>
      </section>

      <section class="glass-panel grid-positions">
        <h2 class="panel-label">Positions</h2>
        <p class="card-desc" style="margin-bottom:16px">Arb + Sniper open positions</p>
        <div id="positionsContainer"></div>
        <h2 class="panel-label" style="margin-top:20px">Open Orders</h2>
        <table class="orders-table">
          <thead><tr><th>Side</th><th>Outcome</th><th>Price</th><th>Size</th></tr></thead>
          <tbody id="ordersBody"><tr><td colspan="4" style="color:var(--text-muted)">No open orders</td></tr></tbody>
        </table>
      </section>

      <section class="glass-panel grid-session" id="sessionStatsSection">
        <h2 class="panel-label">Session Stats</h2>
        <div class="session-stats-grid" id="sessionStatsGrid"></div>
        <div class="rolling-winrate-wrap" id="rollingWinRateWrap">
          <div class="panel-label">Rolling Win Rate</div>
          <svg class="rolling-winrate-chart" id="rollingWinRateChart" viewBox="0 0 400 120" pointer-events="none"></svg>
          <div class="rolling-winrate-labels" id="rollingWinRateLabels"></div>
        </div>
        <div class="health-panel" id="healthPanel">
          <div class="panel-label">System Health</div>
          <div id="healthRows"></div>
        </div>
        <div class="news-section-header" style="margin-top:24px;margin-left:0;margin-right:0">
          <div class="news-brand">
            <span class="news-title">News & Insights</span>
            <span class="news-meta">RSS + CryptoPanic</span>
          </div>
        </div>
        <div class="news-feed" id="newsFeed">
          <div class="news-item"><span class="news-source">-</span><a class="news-link" href="#">Loading…</a><span class="news-time">-</span></div>
        </div>
      </section>

      <section class="glass-panel grid-market-math">
        <h2 class="panel-label">Market Math</h2>
        <p class="card-desc" style="margin-bottom:16px">Cost to buy both (Up + Down) vs $1 payout at expiry</p>
        <div class="liquidity-row"><span class="liquidity-label">Cost to buy both</span><span id="effectiveCost">-</span></div>
        <div class="liquidity-row"><span class="liquidity-label">Current Spread</span><span id="currentSpread" class="spread-val">-</span></div>
        <div class="liquidity-row"><span class="liquidity-label">Profit/loss per $1 pair</span><span id="edgeDisplay">-</span></div>
        <div class="liquidity-row"><span class="liquidity-label">Capital in use</span><span id="costDeployed">-</span></div>
        <div class="liquidity-row"><span class="liquidity-label">Last Opportunity</span><span id="lastOpportunity">-</span></div>
        <div class="orderbook-depth-wrap" id="orderbookDepthWrap" style="display:none">
          <div class="panel-label">Order Book Depth — <span id="orderbookAsset">-</span> YES</div>
          <div class="orderbook-cols">
            <div class="orderbook-side bids"><div class="orderbook-header">BIDS</div><div id="orderbookBids"></div></div>
            <div class="orderbook-mid"><div id="orderbookSpread">Spread: -</div><div id="orderbookLiquidity">Liquidity: -</div></div>
            <div class="orderbook-side asks"><div class="orderbook-header">ASKS</div><div id="orderbookAsks"></div></div>
          </div>
        </div>
        <div class="fee-tracker-wrap" id="feeTrackerWrap">
          <div class="panel-label">Fee & Cost Tracker</div>
          <div id="feeTrackerRows"></div>
        </div>
        <div id="settlementSummary" class="settlement-summary" style="display:none">
          <div class="card-title">Settlement Summary</div>
          <div class="liquidity-row"><span class="liquidity-label">Paired shares</span><span id="settlementPaired">-</span></div>
          <div class="liquidity-row"><span class="liquidity-label">Paired cost</span><span id="settlementCost">-</span></div>
          <div class="liquidity-row"><span class="liquidity-label">Paired return</span><span id="settlementReturn">-</span></div>
          <div class="liquidity-row"><span class="liquidity-label">Unpaired Up</span><span id="settlementUnpairedUp">-</span></div>
          <div class="liquidity-row"><span class="liquidity-label">Unpaired Down</span><span id="settlementUnpairedDown">-</span></div>
        </div>
      </section>
    </div>
  </div>

  <div id="toastContainer" class="toast-container"></div>

  <div class="shortcut-overlay" id="shortcutOverlay">
    <div class="shortcut-modal">
      <h3>Keyboard Shortcuts</h3>
      <div class="shortcut-row"><span>Show/hide shortcuts</span><kbd>?</kbd></div>
      <div class="shortcut-row"><span>Manual resume bot</span><kbd>R</kbd></div>
      <div class="shortcut-row"><span>Trigger kill switch</span><kbd>K</kbd></div>
      <div class="shortcut-row"><span>Toggle trade feed filter</span><kbd>F</kbd></div>
      <div class="shortcut-row"><span>Toggle system health</span><kbd>H</kbd></div>
      <div class="shortcut-row"><span>Close modal</span><kbd>Esc</kbd></div>
    </div>
  </div>

  <div class="dashboard-footer">Press <button type="button" class="shortcut-hint-btn" id="shortcutHint">?</button> for keyboard shortcuts</div>

  <div class="modal-overlay" id="sessionSummaryModal">
    <div class="modal">
      <div class="modal-header">
        <h2 class="modal-title">Session Complete - 15 Min Summary</h2>
        <button class="modal-close" id="modalClose">&times;</button>
      </div>
      <div class="modal-body">
        <div class="modal-section">
          <div class="modal-section-title">Performance</div>
          <div class="modal-grid" id="modalPerformance"></div>
        </div>
        <div class="modal-section">
          <div class="modal-section-title">Activity</div>
          <div class="modal-grid" id="modalActivity"></div>
        </div>
        <div class="modal-section">
          <div class="modal-section-title">Positions at Close</div>
          <div id="modalPositions"></div>
        </div>
        <div class="modal-section">
          <div class="modal-section-title">Settlement</div>
          <div class="modal-grid" id="modalSettlement"></div>
        </div>
        <div class="modal-section">
          <div class="modal-section-title">Trade Log (last 50)</div>
          <div class="modal-trades">
            <table class="orders-table"><thead><tr><th>Side</th><th>Outcome</th><th>Price</th><th>Size</th><th>P&L</th><th>Time</th></tr></thead><tbody id="modalTrades"></tbody></table>
          </div>
        </div>
      </div>
    </div>
  </div>

  <script>
    window.onerror = (msg, src, line) => {
      console.error('Dashboard error:', msg, 'line:', line);
      return true;  // prevent infinite error propagation
    };

    const WS_URL = 'wss://ws-subscriptions-clob.polymarket.com/ws/market';
    const MAX_ACTIVITY = 50;
    const DEBOUNCE_MS = 300;
    const BALANCE_POLL_MS = 2000;
    const FETCH_TIMEOUT_MS = 8000;
    const WS_BACKOFF_MS = [1000, 2000, 4000, 8000, 16000, 30000];  // Exponential backoff: 1s, 2s, 4s, 8s, 16s, max 30s
    const WS_HEARTBEAT_INTERVAL_MS = 10000;   // Keepalive check every 10s
    const WS_HEARTBEAT_TIMEOUT_MS = 15000;    // Reconnect if no message in 15s
    const WS_DISCONNECT_DEBOUNCE_MS = 3000;   // Do not show "Disconnected" until 3s of silence (show stale data + "Reconnecting…" meanwhile)
    const MAX_ERRORS = 15;                       // Circuit breaker: pause after 15 consecutive errors (more tolerant to startup)
    const MAX_CONSECUTIVE_POLL_FAILURES = 8;   // Pause after 8 consecutive errors before MAX_ERRORS
    const POLL_GRACE_CYCLES = 3;                 // First N cycles don't count as failures (server may still be starting)
    const POLL_PAUSE_MS = 10000;               // Pause 10s before retrying after failures
    const AUTO_RETRY_AFTER_STOP_MS = 15000;    // Auto-retry 15s after circuit opens
    const ARB_MAX_COMBINED = 1.10;  // YES + NO > this = corrupt orderbook, do not calculate spread
    const HEATMAP_UPDATE_INTERVAL_MS = 1500;   // Throttle heatmap DOM updates to avoid flicker
    const HEATMAP_EMA_ALPHA = 0.35;            // Smoothing: display = alpha*raw + (1-alpha)*prev
    const KLINE_POLL_MS = 15000;               // Candlestick charts: 15s
    const ORDERBOOK_POLL_MS = 3000;             // Orderbook depth: 3s
    const HEALTH_POLL_MS = 5000;                // Health panel: 5s
    const CANDLE_ASSETS = ['BTC', 'ETH', 'SOL', 'XRP'];

    function $(id) { return document.getElementById(id); }
    function setText(id, v) { const e = $(id); if (e && e.textContent !== v) e.textContent = v; }
    function setHtml(id, v) {
      const e = $(id);
      if (!e) return;
      if (e.innerHTML === v) return;
      if (id === 'activityFeed') {
        const scrollTop = e.scrollTop;
        e.innerHTML = v;
        const target = Math.min(scrollTop, e.scrollHeight - e.clientHeight);
        e.scrollTo({ top: target, behavior: 'smooth' });
      } else {
        e.innerHTML = v;
      }
    }
    function setClass(id, v) { const e = $(id); if (e && e.className !== v) e.className = v; }
    function setStyle(id, key, v) { const e = $(id); if (e && e.style) e.style[key] = v; }
    function setStyleProp(id, key, v) { const e = $(id); if (e && e.style) e.style.setProperty(key, v); }
    function classListOp(id, op, ...args) { const e = $(id); if (e && e.classList) e.classList[op](...args); }

    function fetchWithTimeout(url, opts) {
      return Promise.race([
        fetch(url, opts),
        new Promise((_, reject) => setTimeout(() => reject(new Error('timeout')), FETCH_TIMEOUT_MS))
      ]);
    }

    const toasts = [];
    const MAX_TOASTS = 3;
    const TOAST_DURATION_MS = 4000;
    function maybeShowToast(ev) {
      const type = ev.event_type || ev.event || '';
      const strategy = (ev.strategy || '').toUpperCase();
      let msg = '', toastClass = 'toast-info';
      if (type === 'FILLED' || type === 'ARB_FILLED' || (strategy === 'ARB' && (type + '').includes('FILL'))) {
        msg = 'ARB FILLED — ' + (ev.asset || '') + ' $' + (ev.size_usd != null ? ev.size_usd.toFixed(2) : '');
        toastClass = 'toast';
      } else if (type === 'KILLED' || type === 'KILL_SWITCH') {
        msg = 'KILL SWITCH ACTIVE';
        toastClass = 'toast toast-danger';
      } else if (type === 'PAUSED' || type === 'RESUMED') {
        msg = 'BOT PAUSED — ' + (ev.reason || ev.pause_reason || '');
        toastClass = 'toast toast-warning';
      } else if (ev.spread != null && ev.spread >= 0.03) {
        msg = 'ARB OPPORTUNITY — ' + (ev.asset || '') + ' ' + (ev.spread * 100).toFixed(2) + '%';
        toastClass = 'toast toast-info';
      }
      if (!msg) return;
      const container = $('toastContainer');
      if (!container) return;
      while (container.children.length >= MAX_TOASTS) container.removeChild(container.firstChild);
      const el = document.createElement('div');
      el.className = toastClass;
      el.textContent = msg;
      container.appendChild(el);
      setTimeout(() => { if (el.parentNode) el.remove(); }, TOAST_DURATION_MS);
    }

    function toggleShortcutOverlay() {
      const overlay = $('shortcutOverlay');
      if (overlay) overlay.classList.toggle('show', !overlay.classList.contains('show'));
    }
    function cycleFeedFilter() {
      const filters = ['all', 'arb', 'sniper', 'missed'];
      const idx = filters.indexOf(store.activityFilter);
      store.activityFilter = filters[(idx + 1) % filters.length];
      const bar = $('activityFilterBar');
      if (bar) bar.querySelectorAll('.feed-filter').forEach(b => {
        b.classList.toggle('active', b.dataset.filter === store.activityFilter);
      });
      scheduleRender();
    }
    function toggleHealthPanel() {
      const panel = $('healthPanel');
      if (panel) panel.style.display = panel.style.display === 'none' ? 'block' : 'none';
    }
    document.addEventListener('keydown', (e) => {
      if (e.key === '?' && !e.ctrlKey && !e.metaKey) { toggleShortcutOverlay(); e.preventDefault(); return; }
      if ($('shortcutOverlay')?.classList.contains('show') || $('sessionSummaryModal')?.classList.contains('show')) {
        if (e.key === 'Escape') { toggleShortcutOverlay(); classListOp('sessionSummaryModal', 'remove', 'show'); document.querySelectorAll('.glass-panel.fullscreen').forEach(p => p.classList.remove('fullscreen')); e.preventDefault(); return; }
      }
      if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA') return;
      if (e.key === 'R') { $('resumeBtn')?.click(); }
      else if (e.key === 'K') { fetch('/kill', { method: 'POST' }).catch(() => {}); maybeShowToast({ event_type: 'KILLED' }); }
      else if (e.key === 'F') cycleFeedFilter();
      else if (e.key === 'H') toggleHealthPanel();
      else if (e.key === 'Escape') { toggleShortcutOverlay(); classListOp('sessionSummaryModal', 'remove', 'show'); document.querySelectorAll('.glass-panel.fullscreen').forEach(p => p.classList.remove('fullscreen')); }
    });
    const shortcutHint = $('shortcutHint');
    if (shortcutHint) shortcutHint.addEventListener('click', toggleShortcutOverlay);
    document.querySelectorAll('.panel-expand-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        const panel = btn.closest('.glass-panel');
        if (panel) panel.classList.toggle('fullscreen');
      });
    });
    document.querySelectorAll('.shortcut-overlay').forEach(el => {
      el.addEventListener('click', (e) => { if (e.target === el) el.classList.remove('show'); });
    });

    const store = {
      tokenAsks: {},
      arbMarkets: [],
      arbPrices: {},
      arbThreshold: 0.03,
      marketByYesToken: {},
      marketByNoToken: {},
      feeBps: 100,
      lastOpportunity: null,
      activityLog: [],
      eventFeed: [],
      activityFilter: 'all',
      wsState: 'disconnected',
      wsDisconnectedAt: null,
      lastWsMessageAt: null,
      wsConnecting: false,
      wsReconnectScheduled: false,
      status: {},
      market: {},
      positions: [],
      orders: [],
      config: {},
      sessionStats: {},
      botState: {},
      sniperSignals: {},
      sniperPositions: {},
      spotPrices: {},
      livePositions: { arb: [], sniper: [], order_client: [] },
      arbDataCache: null,
      consecutivePollFailures: 0,
      pollCycleCount: 0,          // Total poll attempts (for grace period)
      sseBackoffIdx: 0,
      pollCircuitOpen: false,    // When true: stop all polling, require page refresh
      sseConsecutiveErrors: 0,
      wsConsecutiveErrors: 0,
      lastHeatmapRenderAt: 0,
      heatmapSmoothed: {},   // { slug: { yA, nA } } for stable display
      klineCache: {},        // { asset: { candles, spot, change15m, hash } }
      signalHistory: {},    // { slug: [confidence...] } last 20
      health: {},
      peakBalance: null,
      orderbookData: null,
      lastOrderbookFetch: 0,
      last50Trades: [],      // For rolling win rate
    };

    function ts() { return new Date().toLocaleTimeString('en-US', { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' }); }
    function addActivity(msg, type = '', market = '') {
      store.activityLog.unshift({ t: ts(), msg, type, market });
      if (store.activityLog.length > MAX_ACTIVITY) store.activityLog.pop();
      scheduleRender();
    }
    function escapeHtml(s) { if (s == null) return ''; const d = document.createElement('div'); d.textContent = s; return d.innerHTML; }
    function fmtPct(v) { return v != null ? (v * 100).toFixed(2) + '%' : '-'; }
    function fmtUsd(v) { return v != null ? '$' + Number(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : '-'; }
    function fmtUsdSigned(v) { return v != null ? (v >= 0 ? '+' : '-') + '$' + Math.abs(Number(v)).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : '-'; }
    function windowRemaining(endUtc) {
      if (!endUtc) return null;
      const end = new Date(endUtc);
      const now = new Date();
      const ms = end - now;
      if (ms <= 0) return '0:00';
      const m = Math.floor(ms / 60000), s = Math.floor((ms % 60000) / 1000);
      return m + ':' + String(s).padStart(2, '0');
    }
    function windowProgress(endUtc) {
      if (!endUtc) return null;
      const end = new Date(endUtc).getTime();
      const windowStart = end - 15 * 60 * 1000;
      const now = Date.now();
      if (now >= end) return 100;
      if (now <= windowStart) return 0;
      const elapsed = (now - windowStart) / 60000;
      return Math.min(100, (elapsed / 15) * 100);
    }

    function getStartingEquityToday() {
      const key = 'polymarket_starting_equity';
      let data = { date: null, equity: null };
      try {
        data = JSON.parse(localStorage.getItem(key) || '{}');
      } catch (e) {}
      const today = new Date().toDateString();
      if (data.date !== today) {
        return null;
      }
      return data.equity;
    }
    function setStartingEquityToday(equity) {
      const today = new Date().toDateString();
      try {
        localStorage.setItem('polymarket_starting_equity', JSON.stringify({ date: today, equity }));
      } catch (e) {}
    }

    let lastEdge = null;
    let renderScheduled = false;
    let lastBalance = null;
    let lastActivityFeedContentKey = null;
    let summaryModalShown = false;
    const modalClose = $('modalClose');
    if (modalClose) modalClose.addEventListener('click', () => classListOp('sessionSummaryModal', 'remove', 'show'));
    const sessionModal = $('sessionSummaryModal');
    if (sessionModal) sessionModal.addEventListener('click', e => {
      if (e.target.id === 'sessionSummaryModal') e.target.classList.remove('show');
    });
    function showSessionSummaryModal(settlement) {
      if (!settlement || summaryModalShown) return;
      summaryModalShown = true;
      const ss = settlement.session_stats || {};
      const p = settlement;
      const perf = [
        ['Starting balance', fmtUsd(p.starting_balance_usd)],
        ['Final balance', fmtUsd(p.final_balance_usd)],
        ['Session P&L', fmtUsdSigned(p.pnl_usd)],
        ['Return %', ((p.pnl_usd != null && p.starting_balance_usd > 0) ? ((p.pnl_usd / p.starting_balance_usd * 100) >= 0 ? '+' : '') + (p.pnl_usd / p.starting_balance_usd * 100).toFixed(2) + '%' : '-')],
        ['Peak balance', fmtUsd(ss.peak_balance)],
        ['Min balance', fmtUsd(ss.min_balance)],
      ];
      setHtml('modalPerformance', perf.map(([l,v]) => '<div class="modal-stat"><span>' + l + '</span><span class="modal-stat-val' + (v.startsWith('+') ? ' positive' : (v.startsWith('-') ? ' negative' : '')) + '">' + v + '</span></div>').join(''));
      const act = [
        ['Buy orders placed', ss.buy_orders_placed || 0],
        ['Buy fills', ss.buy_fills || 0],
        ['Sell orders placed', ss.sell_orders_placed || 0],
        ['Sell fills', ss.sell_fills || 0],
        ['Total cost deployed', fmtUsd(ss.total_cost_usd)],
        ['Total sell proceeds', fmtUsd(ss.total_sell_proceeds_usd)],
        ['Realized P&L (sells)', fmtUsdSigned(ss.realized_pnl_from_sells)],
      ];
      setHtml('modalActivity', act.map(([l,v]) => '<div class="modal-stat"><span>' + l + '</span><span>' + v + '</span></div>').join(''));
      const posList = p.positions_at_close || [];
      setHtml('modalPositions', posList.length ? '<table class="orders-table"><thead><tr><th>Outcome</th><th>Size (USD)</th><th>Avg Price</th></tr></thead><tbody>' + posList.map(x => '<tr><td>' + x.outcome + '</td><td>' + fmtUsd(x.size) + '</td><td>' + (x.avg_price || 0).toFixed(4) + '</td></tr>').join('') + '</tbody></table>' : '<span style="color:var(--text-muted)">No positions</span>');
      const sett = [
        ['Paired shares', (p.paired_shares || 0).toFixed(2)],
        ['Paired cost', fmtUsd(p.paired_cost_usd)],
        ['Paired return', fmtUsd(p.paired_return_usd)],
        ['Unpaired Up', (p.up_unpaired_shares || 0).toFixed(2)],
        ['Unpaired Down', (p.down_unpaired_shares || 0).toFixed(2)],
      ];
      setHtml('modalSettlement', sett.map(([l,v]) => '<div class="modal-stat"><span>' + l + '</span><span>' + v + '</span></div>').join(''));
      const trades = (ss.trades || []).slice(-50).reverse();
      setHtml('modalTrades', trades.length ? trades.map(t => '<tr><td>' + (t.side || '-') + '</td><td>' + (t.outcome || '-') + '</td><td>' + (t.price || 0).toFixed(4) + '</td><td>' + (t.size || 0) + '</td><td>' + (t.pnl != null ? fmtUsdSigned(t.pnl) : '-') + '</td><td>' + (t.ts ? t.ts.slice(11, 19) : '') + '</td></tr>').join('') : '<tr><td colspan="6" style="color:var(--text-muted)">No trades</td></tr>');
      classListOp('sessionSummaryModal', 'add', 'show');
    }
    const slugForm = $('slugForm');
    if (slugForm) slugForm.addEventListener('submit', async e => {
      e.preventDefault();
      const slug = ($('slugInput') || {}).value?.trim?.() || '';
      if (!slug) return;
      const btn = $('startBtn');
      btn.disabled = true;
      try {
        const r = await fetch('/start', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ slug }) });
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail || d.error || 'Failed');
        addActivity('New window: ' + d.slug, 'won');
        summaryModalShown = false;
      } catch (err) { alert(err.message); }
      btn.disabled = false;
      pollBalance();
      connectWs();
    });

    const filterBar = $('activityFilterBar');
    if (filterBar) filterBar.querySelectorAll('.filter-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        filterBar.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        store.activityFilter = btn.dataset.filter;
        scheduleRender();
      });
    });

    let sseEventSource = null;
    const SSE_BACKOFF_MS = [1000, 2000, 4000, 8000, 30000];

    function connectSSE() {
      if (store.sseConsecutiveErrors >= MAX_ERRORS) return;
      if (sseEventSource && sseEventSource.readyState === 1) return;
      if (sseEventSource) {
        sseEventSource.close();
        sseEventSource = null;
      }
      const base = location.origin || 'http://127.0.0.1:8000';
      const es = new EventSource(base + '/events');
      sseEventSource = es;
      es.onmessage = (e) => {
        try {
          if (e.data && e.data.trim() && !e.data.startsWith(':')) {
            const ev = JSON.parse(e.data);
            store.eventFeed.unshift(ev);
            if (store.eventFeed.length > 100) store.eventFeed.pop();
            store.sseBackoffIdx = 0;
            store.sseConsecutiveErrors = 0;
            maybeShowToast(ev);
            if (ev.event_type === 'ENTRY' || ev.event_type === 'EXIT' || ev.event_type === 'RESOLVED') {
              pollBalance();
            } else {
              scheduleRender();
            }
          }
        } catch (err) {}
      };
      es.onerror = () => {
        es.close();
        sseEventSource = null;
        store.sseConsecutiveErrors++;
        if (store.sseConsecutiveErrors >= MAX_ERRORS) {
          if (store.sseConsecutiveErrors === MAX_ERRORS) console.error('Dashboard polling stopped due to repeated errors');
          return;
        }
        const delay = SSE_BACKOFF_MS[Math.min(store.sseBackoffIdx, SSE_BACKOFF_MS.length - 1)];
        store.sseBackoffIdx++;
        setTimeout(() => { store.sseBackoffIdx = Math.max(0, store.sseBackoffIdx - 1); connectSSE(); }, delay);
      };
    }
    const resumeBtn = $('resumeBtn');
    if (resumeBtn) resumeBtn.addEventListener('click', async () => {
      try {
        await fetch('/resume', { method: 'POST' });
        addActivity('Manual resume triggered', '');
        pollBalance();
      } catch (e) { console.warn(e); }
    });
    const retryPollBtn = $('retryPollBtn');
    if (retryPollBtn) retryPollBtn.addEventListener('click', () => {
      if (autoRetryTimeoutId) { clearTimeout(autoRetryTimeoutId); autoRetryTimeoutId = null; }
      store.pollCircuitOpen = false;
      store.consecutivePollFailures = 0;
      store.pollCycleCount = 0;
      store.sseConsecutiveErrors = 0;
      store.wsConsecutiveErrors = 0;
      store.wsReconnectScheduled = false;
      retryPollBtn.style.display = 'none';
      setText('tradeStatusText', 'Reconnecting…');
      addActivity('Retry triggered', '');
      connectSSE();
      startPolling();
    });

    let ws = null;
    let wsBackoffIdx = 0;
    let wsHeartbeatTimer = null;
    let wsReconnectTimer = null;

    function clearWsTimers() {
      if (wsHeartbeatTimer) { clearInterval(wsHeartbeatTimer); wsHeartbeatTimer = null; }
      if (wsReconnectTimer) { clearTimeout(wsReconnectTimer); wsReconnectTimer = null; }
    }

    function reportWsHealth(state) {
      fetch('/ws-health', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          state: state,
          last_message_ts: store.lastWsMessageAt ? new Date(store.lastWsMessageAt).toISOString() : null,
          consecutive_errors: store.wsConsecutiveErrors || 0,
          reconnect_attempt: state === 'reconnecting' ? (store.wsReconnectAttempt || 0) : undefined,
          disconnected_at: (state === 'disconnected' || state === 'error') && store.wsDisconnectedAt ? new Date(store.wsDisconnectedAt).toISOString() : undefined,
        })
      }).catch(() => {});
    }

    function scheduleWsReconnect() {
      if (store.wsReconnectScheduled || store.pollCircuitOpen) return;
      if (store.wsConsecutiveErrors >= MAX_ERRORS) return;
      store.wsReconnectScheduled = true;
      const delay = WS_BACKOFF_MS[Math.min(wsBackoffIdx, WS_BACKOFF_MS.length - 1)];
      wsBackoffIdx++;
      store.wsReconnectAttempt = (store.wsReconnectAttempt || 0) + 1;
      reportWsHealth('reconnecting');
      wsReconnectTimer = setTimeout(() => {
        store.wsReconnectScheduled = false;
        connectWs();
        wsReconnectTimer = null;
      }, delay);
    }

    function connectWs() {
      if (store.wsConnecting || store.pollCircuitOpen) return;
      if (store.wsConsecutiveErrors >= MAX_ERRORS) return;
      store.wsConnecting = true;
      fetch('/ws-tokens').then(r => r.json()).then(data => {
        const tokenIds = data.token_ids || [];
        if (tokenIds.length === 0) { store.wsConnecting = false; return; }
        store.wsState = 'reconnecting';
        store.wsDisconnectedAt = null;
        updateWsIndicator();
        if (ws) {
          ws.onclose = null;
          ws.onerror = null;
          ws.onmessage = null;
          ws.onopen = null;
          ws.close();
          ws = null;
        }
        clearWsTimers();
        ws = new WebSocket(WS_URL);
        ws.onopen = () => {
          store.wsConsecutiveErrors = 0;
          store.wsReconnectAttempt = 0;
          ws.send(JSON.stringify({ type: 'market', assets_ids: tokenIds, custom_feature_enabled: true }));
          store.wsState = 'connected';
          store.wsConnecting = false;
          store.wsDisconnectedAt = null;
          store.lastWsMessageAt = Date.now();
          wsBackoffIdx = 0;
          reportWsHealth('connected');
          clearWsTimers();
          wsHeartbeatTimer = setInterval(() => {
            if (!ws || ws.readyState !== 1) return;
            const elapsed = Date.now() - (store.lastWsMessageAt || 0);
            if (elapsed > WS_HEARTBEAT_TIMEOUT_MS) {
              clearWsTimers();
              ws.close();
            }
          }, WS_HEARTBEAT_INTERVAL_MS);
          updateWsIndicator();
        };
        ws.onmessage = (ev) => {
          store.lastWsMessageAt = Date.now();
          try {
            const msg = typeof ev.data === 'string' ? JSON.parse(ev.data) : JSON.parse(ev.data.toString());
            const list = Array.isArray(msg) ? msg : [msg];
            for (const m of list) {
              if (!m || typeof m !== 'object') continue;
              const tid = m.asset_id || m.assetId;
              if (!tid) continue;
              const evt = m.event_type || m.type || '';
              let ask = null;
              if (evt === 'book' && m.asks && m.asks[0]) {
                ask = typeof m.asks[0] === 'object' ? parseFloat(m.asks[0].price || m.asks[0][0]) : parseFloat(m.asks[0]);
              } else if (evt === 'price_change' && (m.side || '').toLowerCase() === 'sell') {
                ask = parseFloat(m.price);
              } else if (evt === 'best_bid_ask' && m.best_ask != null) {
                ask = parseFloat(m.best_ask);
              }
              if (ask != null && !isNaN(ask)) {
                store.tokenAsks[tid] = ask;
                scheduleRender();
              }
            }
          } catch (e) {}
        };
        ws.onclose = () => {
          store.wsConnecting = false;
          clearWsTimers();
          ws = null;
          store.wsDisconnectedAt = store.wsDisconnectedAt || Date.now();
          store.wsConsecutiveErrors++;
          if (store.wsConsecutiveErrors >= MAX_ERRORS) {
            if (store.wsConsecutiveErrors === MAX_ERRORS) console.error('Dashboard polling stopped due to repeated errors');
            store.wsState = 'disconnected';
            reportWsHealth('disconnected');
            updateWsIndicator();
            return;
          }
          store.wsState = 'reconnecting';
          reportWsHealth('disconnected');
          updateWsIndicator();
          scheduleWsReconnect();
        };
        ws.onerror = () => {
          store.wsState = 'reconnecting';
          reportWsHealth('error');
          updateWsIndicator();
        };
      }).catch(() => {
        store.wsConnecting = false;
        store.wsConsecutiveErrors++;
        if (store.wsConsecutiveErrors >= MAX_ERRORS) {
          if (store.wsConsecutiveErrors === MAX_ERRORS) console.error('Dashboard polling stopped due to repeated errors');
          return;
        }
        scheduleWsReconnect();
      });
    }

    const CB_WS_URL = 'wss://advanced-trade-ws.coinbase.com';
    const CB_WATCH_PRODUCTS = ['DOGE-USD','AVAX-USD','LINK-USD','POL-USD','BNB-USD','ADA-USD','DOT-USD','ATOM-USD','UNI-USD','LTC-USD','XLM-USD','ALGO-USD','NEAR-USD','FIL-USD','ICP-USD','AAVE-USD','ETC-USD','XTZ-USD','SAND-USD','MANA-USD','CRV-USD','APT-USD','ARB-USD','OP-USD','INJ-USD','SEI-USD'];
    const CB_PRODUCT_TO_ASSET = {'DOGE-USD':'DOGE','AVAX-USD':'AVAX','LINK-USD':'LINK','POL-USD':'MATIC','BNB-USD':'BNB','ADA-USD':'ADA','DOT-USD':'DOT','ATOM-USD':'ATOM','UNI-USD':'UNI','LTC-USD':'LTC','XLM-USD':'XLM','ALGO-USD':'ALGO','NEAR-USD':'NEAR','FIL-USD':'FIL','ICP-USD':'ICP','AAVE-USD':'AAVE','ETC-USD':'ETC','XTZ-USD':'XTZ','SAND-USD':'SAND','MANA-USD':'MANA','CRV-USD':'CRV','APT-USD':'APT','ARB-USD':'ARB','OP-USD':'OP','INJ-USD':'INJ','SEI-USD':'SEI'};
    const ASSET_TO_CB_KEY = {DOGE:'dogeusd',AVAX:'avaxusd',LINK:'linkusd',MATIC:'polusd',BNB:'bnbusd',ADA:'adausd',DOT:'dotusd',ATOM:'atomusd',UNI:'uniusd',LTC:'ltcusd',XLM:'xlmusd',ALGO:'algousd',NEAR:'nearusd',FIL:'filusd',ICP:'icpusd',AAVE:'aaveusd',ETC:'etcusd',XTZ:'xtzusd',SAND:'sandusd',MANA:'manausd',CRV:'crvusd',APT:'aptusd',ARB:'arbusd',OP:'opusd',INJ:'injusd',SEI:'seiusd'};
    let cbWs = null;
    let cbWsBackoffIdx = 0;
    const CB_WS_BACKOFF = [1000,2000,4000,8000,30000];
    const store_watchPrices = {};
    function connectCoinbaseWs() {
      if (cbWs && cbWs.readyState === WebSocket.OPEN) return;
      cbWs = new WebSocket(CB_WS_URL);
      cbWs.onopen = () => {
        cbWsBackoffIdx = 0;
        cbWs.send(JSON.stringify({ type: 'subscribe', product_ids: CB_WATCH_PRODUCTS, channel: 'ticker' }));
      };
      cbWs.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data);
          if (msg.channel === 'ticker' && Array.isArray(msg.events)) {
            for (const event of msg.events) {
              for (const ticker of (event.tickers || [])) {
                const asset = CB_PRODUCT_TO_ASSET[ticker.product_id];
                if (!asset) continue;
                const key = ticker.product_id.replace('-','').toLowerCase();
                store_watchPrices[key] = {
                  price: parseFloat(ticker.price || 0),
                  change24h: parseFloat(ticker.price_percent_chg_24h || 0),
                  volume: parseFloat(ticker.volume_24h || 0),
                  high: parseFloat(ticker.high_24h || 0),
                  low: parseFloat(ticker.low_24h || 0),
                  asset: asset,
                };
                scheduleWatchCardRender();
              }
            }
          }
        } catch(e) {}
      };
      cbWs.onclose = () => {
        cbWs = null;
        const delay = CB_WS_BACKOFF[Math.min(cbWsBackoffIdx, CB_WS_BACKOFF.length - 1)];
        cbWsBackoffIdx++;
        setTimeout(() => connectCoinbaseWs(), delay);
      };
      cbWs.onerror = () => { if (cbWs) cbWs.close(); };
    }

    let watchMarketData = {};
    let watchRenderScheduled = false;
    async function pollWatchMarkets() {
      try {
        const r = await fetch('/market-data');
        const d = await r.json();
        watchMarketData = d.assets || {};
        scheduleWatchCardRender();
      } catch(e) {}
    }
    setInterval(() => pollWatchMarkets(), 30000);
    pollWatchMarkets();
    function scheduleWatchCardRender() {
      if (watchRenderScheduled) return;
      watchRenderScheduled = true;
      requestAnimationFrame(() => {
        watchRenderScheduled = false;
        renderWatchCards();
      });
    }
    function renderWatchCards() {
      const container = document.getElementById('watchCardGrid');
      if (!container) return;
      const WATCH_ASSETS = ['DOGE','AVAX','LINK','MATIC','BNB','ADA','DOT','ATOM','UNI','LTC','XLM','ALGO','NEAR','FIL','ICP','AAVE','ETC','XTZ','SAND','MANA','CRV','APT','ARB','OP','INJ','SEI'];
      container.innerHTML = WATCH_ASSETS.map(asset => {
        const key = ASSET_TO_CB_KEY[asset];
        const live = store_watchPrices[key];
        const meta = watchMarketData[asset] || {};
        const price = live?.price ?? meta.spot;
        const change = live?.change24h ?? meta.change_24h;
        const high24h = live?.high ?? meta.high_24h;
        const low24h = live?.low ?? meta.low_24h;
        const volume = live?.volume ?? meta.volume_24h;
        const rsi = meta.rsi;
        const trend = meta.trend;
        const dec = price != null && price < 1 ? 4 : 2;
        const fmt = (v) => v != null ? '$' + Number(v).toLocaleString('en-US',{minimumFractionDigits:dec,maximumFractionDigits:dec}) : '—';
        const changeStr = change != null ? (change >= 0 ? '+' : '') + change.toFixed(2) + '%' : '—';
        const changeCls = change != null ? (change >= 0 ? 'positive' : 'negative') : '';
        const rsiColor = rsi == null ? 'var(--text-muted)' : rsi < 30 ? 'var(--green)' : rsi > 70 ? 'var(--red)' : 'var(--text-secondary)';
        const rsiLabel = rsi != null ? (rsi < 30 ? ' OS' : rsi > 70 ? ' OB' : '') : '';
        const volStr = volume != null ? (volume >= 1e9 ? (volume/1e9).toFixed(1)+'B' : volume >= 1e6 ? (volume/1e6).toFixed(1)+'M' : volume.toFixed(0)) : '—';
        const trendArrow = trend === 'up' ? '↑' : trend === 'down' ? '↓' : '';
        const trendCls = trend === 'up' ? 'positive' : trend === 'down' ? 'negative' : '';
        const liveTag = live ? '<span style="color:var(--green);font-size:9px">● LIVE</span>' : '<span style="color:var(--text-muted);font-size:9px">○ POLL</span>';
        return '<div class="heatmap-card watch-card"><div class="heatmap-card-asset"><span>' + escapeHtml(asset) + '</span><span class="watch-badge">WATCH</span></div><div class="watch-price">' + fmt(price) + '<span class="' + trendCls + '" style="font-size:0.75rem;margin-left:4px">' + trendArrow + '</span></div><div class="watch-change ' + changeCls + '">' + changeStr + ' 24h</div><div class="heatmap-card-rows"><div class="heatmap-card-row"><span>RSI</span><strong style="color:' + rsiColor + '">' + (rsi != null ? rsi.toFixed(0) : '—') + rsiLabel + '</strong><span>Vol</span><strong>' + volStr + '</strong></div><div class="heatmap-card-row"><span>24h H</span><strong>' + fmt(high24h) + '</strong><span>24h L</span><strong>' + fmt(low24h) + '</strong></div><div class="heatmap-card-row" style="justify-content:space-between;color:var(--text-muted);font-size:0.7rem;margin-top:2px"><span>via Coinbase</span>' + liveTag + '</div></div></div>';
      }).join('');
    }

    function getDisplayWsState() {
      if (store.wsState === 'connected') return 'connected';
      if (store.wsDisconnectedAt && (Date.now() - store.wsDisconnectedAt) > WS_DISCONNECT_DEBOUNCE_MS) return 'disconnected';
      return 'reconnecting';
    }

    function updateWsIndicator() {
      const ind = $('wsIndicator');
      const dot = $('wsDot');
      const text = $('wsStatus');
      const heatmapDot = $('heatmapWsDot');
      if (dot || text) {
        const display = getDisplayWsState();
        if (dot) dot.className = 'connection-dot ' + (display === 'connected' ? 'connected' : display === 'reconnecting' ? 'reconnecting' : 'disconnected');
        if (text) text.textContent = display === 'connected' ? 'Live' : display === 'reconnecting' ? 'Reconnecting…' : 'Disconnecting…';
        if (ind) {
          ind.style.display = (store.arbMarkets?.length > 0 || store.sniperUpToken) ? 'inline-flex' : 'none';
          ind.className = 'ws-indicator ' + (display === 'connected' ? '' : display);
        }
      }
      if (heatmapDot && store.arbMarkets?.length > 0) {
        const display = getDisplayWsState();
        heatmapDot.className = 'heatmap-ws-dot' + (display === 'connected' ? '' : display === 'reconnecting' ? ' reconnecting' : ' disconnected');
      }
    }

    function ema(current, prev, alpha) { return prev == null ? current : alpha * current + (1 - alpha) * prev; }

    function renderCandlesticks() {
      const grid = $('candlestickGrid');
      const row = $('candlestickRow');
      if (!grid || !row) return;
      const hasData = store.arbMarkets?.length > 0 || Object.keys(store.spotPrices || {}).some(k => store.spotPrices[k] != null) || Object.keys(store.klineCache || {}).some(k => (store.klineCache[k]?.candles?.length || 0) > 0);
      if (!hasData) { row.style.display = 'none'; return; }
      row.style.display = 'block';
      const spotPrices = store.spotPrices || {};
      const html = CANDLE_ASSETS.map(asset => {
        const cache = store.klineCache[asset] || {};
        const candles = cache.candles || [];
        const spot = cache.spot ?? spotPrices[asset];
        const change15m = cache.change15m;
        if (candles.length === 0 && spot == null) {
          return '<div class="candle-card skeleton"><div class="candle-skeleton"></div><div class="candle-asset">' + asset + '</div><div class="candle-price">—</div><div class="candle-change">—</div></div>';
        }
        let last30 = candles.slice(-30);
        if (last30.length < 2 && spot != null) {
          const p = spot;
          const spread = p * 0.002 || 0.01;
          if (last30.length === 1) {
            const prevC = last30[0].c ?? last30[0].o ?? p;
            last30 = [last30[0], { o: prevC, h: Math.max(p, prevC), l: Math.min(p, prevC), c: p, v: 1 }];
          } else {
            last30 = [
              { o: p - spread, h: p, l: p - spread, c: p, v: 1 },
              { o: p, h: p + spread, l: p, c: p + spread * 0.5, v: 1 },
            ];
          }
        }
        const lastCandle = last30[last30.length - 1];
        const prevCandle = last30[last30.length - 2];
        const isGreen = lastCandle && prevCandle ? lastCandle.c > lastCandle.o : true;
        const cardCls = 'candle-card ' + (isGreen ? 'green-glow' : 'red-glow');
        let svg = '';
        if (last30.length >= 2) {
          const cMin = Math.min(...last30.map(c=>c.l)); const cMax = Math.max(...last30.map(c=>c.h));
          const pad = (cMax - cMin) * 0.05 || 0.01;
          const yMin = cMin - pad; const yMax = cMax + pad;
          const w = 280; const h = 120; const vh = h * 0.8; const vvol = h * 0.2;
          const px = (i) => (i / (last30.length - 1)) * (w - 20) + 10;
          const py = (v) => (1 - (v - yMin) / (yMax - yMin)) * vh + 5;
          const currentPrice = spot ?? lastCandle?.c;
          let path = '';
          last30.forEach((c, i) => {
            const x = px(i); const bw = Math.max(2, (w - 20) / last30.length - 2);
            const isCandleGreen = c.c > c.o;
            const color = isCandleGreen ? 'rgba(48,209,88,0.8)' : 'rgba(255,69,58,0.8)';
            const bodyTop = Math.min(py(c.o), py(c.c)); const bodyH = Math.abs(py(c.c) - py(c.o)) || 2;
            path += '<rect x="' + (x - bw/2) + '" y="' + bodyTop + '" width="' + bw + '" height="' + bodyH + '" fill="' + color + '"/>';
            path += '<line x1="' + x + '" y1="' + py(c.h) + '" x2="' + x + '" y2="' + bodyTop + '" stroke="' + color + '" stroke-width="1"/>';
            path += '<line x1="' + x + '" y1="' + (bodyTop + bodyH) + '" x2="' + x + '" y2="' + py(c.l) + '" stroke="' + color + '" stroke-width="1"/>';
            const volH = (c.v / Math.max(...last30.map(x=>x.v), 1)) * (vvol - 4);
            path += '<rect x="' + (x - bw/2) + '" y="' + (vh + vvol - volH) + '" width="' + bw + '" height="' + volH + '" fill="' + color + '" opacity="0.7"/>';
          });
          const priceY = currentPrice != null ? py(currentPrice) : vh/2;
          const cw = (w - 20) / last30.length;
          const bandLeft = 10 + (last30.length - 1) * cw + cw * (2/15);
          const bandW = cw * (8/15);
          svg = '<svg viewBox="0 0 ' + w + ' ' + h + '" class="candle-svg" pointer-events="none">' + path + '<line x1="0" y1="' + priceY + '" x2="' + w + '" y2="' + priceY + '" stroke="rgba(255,255,255,0.3)" stroke-dasharray="4"/>' + '<rect x="' + bandLeft + '" y="0" width="' + bandW + '" height="' + h + '" fill="rgba(10,132,255,0.08)"/>' + '</svg>';
        } else {
          svg = '<div class="candle-skeleton"></div>';
        }
        const chgStr = change15m != null ? (change15m >= 0 ? '+' : '') + change15m.toFixed(2) + '%' : '—';
        const displayPrice = spot ?? lastCandle?.c;
        return '<div class="' + cardCls + '"><div class="candle-chart">' + svg + '</div><div class="candle-asset">' + asset + '</div><div class="candle-price">' + (displayPrice != null ? fmtUsd(displayPrice) : '—') + '</div><div class="candle-change ' + (change15m != null ? (change15m >= 0 ? 'positive' : 'negative') : '') + '">' + chgStr + ' 15m</div></div>';
      }).join('');
      setHtml('candlestickGrid', html);
    }
    function getBestArbOpportunity() {
      if (!store.arbMarkets?.length) return null;
      const threshold = store.arbThreshold || 0.03;
      const fee = (store.feeBps || 100) / 10000;
      let best = null;
      let countAboveThreshold = 0;
      for (const m of store.arbMarkets) {
        let rawY = store.tokenAsks[m.yes_token], rawN = store.tokenAsks[m.no_token];
        const rest = store.arbPrices?.[m.slug];
        if (rawY == null && rest?.yes_ask != null) rawY = rest.yes_ask;
        if (rawN == null && rest?.no_ask != null) rawN = rest.no_ask;
        if (rawY == null || rawN == null) continue;
        const combined = rawY + rawN;
        if (combined > ARB_MAX_COMBINED) continue;
        const cost = combined + fee;
        const spread = 1 - combined;
        if (spread >= threshold) countAboveThreshold++;
        if (best === null || spread > best.spread) {
          best = { market: m, cost, spread, combined };
        }
      }
      return best ? { ...best, countAboveThreshold, totalMarkets: store.arbMarkets.length } : null;
    }
    function maybeUpdateHeatmap() {
      if (!store.arbMarkets?.length) return;
      const now = Date.now();
      const elapsed = now - store.lastHeatmapRenderAt;
      if (elapsed < HEATMAP_UPDATE_INTERVAL_MS && store.lastHeatmapRenderAt > 0) return;
      const spotPrices = store.spotPrices || {};
      const signals = store.sniperSignals || {};
      const marketsNeedingRefresh = [];
      const html = store.arbMarkets.map(m => {
        let rawY = store.tokenAsks[m.yes_token]; let rawN = store.tokenAsks[m.no_token];
        const rest = store.arbPrices?.[m.slug];
        if (rawY == null && rest?.yes_ask != null) rawY = rest.yes_ask;
        if (rawN == null && rest?.no_ask != null) rawN = rest.no_ask;
        const prev = store.heatmapSmoothed[m.slug] || {};
        const yA = rawY != null ? ema(rawY, prev.yA, HEATMAP_EMA_ALPHA) : prev.yA;
        const nA = rawN != null ? ema(rawN, prev.nA, HEATMAP_EMA_ALPHA) : prev.nA;
        store.heatmapSmoothed[m.slug] = { yA: yA ?? rawY, nA: nA ?? rawN };
        const yDisplay = (yA ?? rawY); const nDisplay = (nA ?? rawN);
        const combined = (yDisplay != null && nDisplay != null) ? yDisplay + nDisplay : null;
        const stale = combined != null && combined > ARB_MAX_COMBINED;
        if (stale) marketsNeedingRefresh.push(m);
        const comb = !stale ? combined : null;
        const sp = comb != null ? 1 - comb : null;
        const sig = signals[m.slug] || {};
        const upConf = sig.up_signal?.confidence || 0;
        const downConf = sig.down_signal?.confidence || 0;
        const bestConf = Math.max(upConf, downConf);
        const bestDir = upConf >= downConf ? 'UP' : 'DOWN';
        const spot = spotPrices[m.asset];
        const rem = m.end_date ? windowRemaining(m.end_date) : '-';
        let cls = 'no-opp';
        if (stale) cls = 'no-opp';
        else if (sp != null && sp >= store.arbThreshold) cls = 'arb';
        else if (bestConf >= 70) cls = 'arb';
        else if (bestConf >= 50 || (sp != null && sp >= store.arbThreshold * 0.8)) cls = 'close';
        const costStr = stale ? 'Stale' : (comb != null ? fmtUsd(comb) : '-');
        const spreadStr = stale ? 'Stale' : (sp != null ? (sp * 100).toFixed(2) + '%' : '-');
        const yStr = yDisplay != null ? yDisplay.toFixed(2) : '-';
        const nStr = nDisplay != null ? nDisplay.toFixed(2) : '-';
        const spotStr = spot != null ? fmtUsd(spot) : '-';
        const badgeHtml = stale ? '<span class="arb-badge arb-badge-red stale">STALE</span>' : (sp != null && sp >= store.arbThreshold ? '<span class="arb-badge arb-badge-green">ARB</span>' : (bestConf >= 70 ? '<span class="arb-badge arb-badge-green">SNIPER</span>' : ''));
        const spreadVal = sp != null ? sp * 100 : null;
        const spreadDisplay = stale ? 'Stale' : (spreadVal != null ? (spreadVal < 0 ? 'NEGATIVE SPREAD -' + Math.abs(spreadVal).toFixed(2) + '%' : spreadVal.toFixed(2) + '%') : '-');
        const spreadCls = spreadVal != null && spreadVal < 0 ? ' heatmap-spread-negative' : '';
        const row1 = '<div class="heatmap-card-row"><span>YES</span> <strong>' + yStr + '</strong> <span>NO</span> <strong>' + nStr + '</strong> <span>Cost</span> <strong>' + costStr + '</strong></div>';
        const row2 = '<div class="heatmap-card-row"><span>Spot</span> <strong>' + spotStr + '</strong> <span>Spread</span> <strong class="' + spreadCls.trim() + '">' + spreadDisplay + '</strong></div>';
        const row3 = '<div class="heatmap-card-row"><span>Sniper</span> <strong>' + bestConf.toFixed(0) + '%' + (bestConf >= 50 ? ' ' + bestDir : '') + '</strong> <span>Window</span> <strong>' + rem + '</strong></div>';
        const pct = windowProgress(m.end_date);
        const progressPct = (pct != null ? Math.min(100, pct) : 0);
        const timelineHtml = '<div class="window-timeline"><div class="window-timeline-track"><div class="window-timeline-fill" style="width:' + progressPct + '%"></div><div class="window-timeline-entry" style="left:' + (2/15*100) + '%;width:' + (8/15*100) + '%"></div><div class="window-timeline-dot" style="left:' + progressPct + '%"></div></div><div class="window-timeline-labels"><span>0</span><span>ENTRY ZONE 2-10m</span><span>15m</span></div></div>';
        return '<div class="heatmap-card ' + cls + '"><div class="heatmap-card-asset"><span>' + escapeHtml(m.asset) + '</span>' + badgeHtml + '</div><div class="heatmap-card-rows">' + row1 + row2 + row3 + '</div>' + timelineHtml + '</div>';
      }).join('');
      setHtml('heatmapGrid', html);
      store.lastHeatmapRenderAt = now;
      if (marketsNeedingRefresh.length) {
        marketsNeedingRefresh.forEach(m => { delete store.tokenAsks[m.yes_token]; delete store.tokenAsks[m.no_token]; });
        pollBalance();
      }
    }

    function scheduleRender() {
      if (renderScheduled) return;
      renderScheduled = true;
      setTimeout(() => {
        requestAnimationFrame(() => {
          renderScheduled = false;
          render();
        });
      }, DEBOUNCE_MS);
    }

    function render() {
      const st = store.status; const mkt = store.market; const cfg = store.config; const sess = store.sessionStats;
      const settlement = st?.settlement_data || null;
      const slug = st?.slug || '';
      const asset = slug.split('-')[0]?.toUpperCase() || '-';
      const isArb = store.arbMarkets.length > 0;
      const botRunning = (st?.ws_connected && slug) || (slug && settlement) || isArb;

      let upAsk = mkt?.best_ask_up; let downAsk = mkt?.best_ask_down;
      let cost, spreadVal, edgeVal, saneEdge;
      const arbOpp = isArb ? getBestArbOpportunity() : null;
      if (isArb && arbOpp) {
        cost = arbOpp.cost;
        spreadVal = arbOpp.spread;
        edgeVal = 1 - cost;
        saneEdge = (edgeVal != null && edgeVal >= -0.5 && edgeVal <= 0.5) ? edgeVal : null;
      } else {
        if (st?.token_mapping && store.tokenAsks[st.token_mapping.up] != null) upAsk = store.tokenAsks[st.token_mapping.up];
        if (st?.token_mapping && store.tokenAsks[st.token_mapping.down] != null) downAsk = store.tokenAsks[st.token_mapping.down];
        if (store.sniperUpToken && store.tokenAsks[store.sniperUpToken] != null) upAsk = store.tokenAsks[store.sniperUpToken];
        if (store.sniperDownToken && store.tokenAsks[store.sniperDownToken] != null) downAsk = store.tokenAsks[store.sniperDownToken];
        cost = (upAsk != null && downAsk != null) ? upAsk + downAsk + (store.feeBps || 100) / 10000 : mkt?.effective_cost;
        if (cost != null && (upAsk + downAsk) > ARB_MAX_COMBINED) cost = null;
        edgeVal = cost != null ? 1 - cost : mkt?.edge;
        spreadVal = (upAsk != null && downAsk != null) && (upAsk + downAsk) <= ARB_MAX_COMBINED ? 1 - (upAsk + downAsk) : null;
        saneEdge = (edgeVal != null && edgeVal >= -0.5 && edgeVal <= 0.5) ? edgeVal : null;
      }
      if (st?.market_closed || (cost != null && (cost < 0.5 || cost > 1.5))) cost = null;

      const bal = st?.balance_usd;
      const startBal = st?.starting_balance_usd ?? cfg?.mode?.starting_balance_usd ?? 23404.52;
      const costDeploy = st?.cost_deployed_usd;
      const positions = store.positions;
      const bestBidUp = mkt?.best_bid_up; const bestBidDown = mkt?.best_bid_down;
      let unrealizedVal = 0;
      positions.forEach(p => {
        const shares = p.avg_price > 0 ? p.size / p.avg_price : 0;
        const bid = (p.outcome === 'Up' || p.outcome === 'up') ? bestBidUp : bestBidDown;
        if (bid != null && shares > 0) unrealizedVal += shares * bid;
      });
      const equity = bal != null ? bal + unrealizedVal : null;
      const startEquityToday = getStartingEquityToday();
      if (equity != null && startEquityToday == null) setStartingEquityToday(equity);
      const todayStart = startEquityToday ?? equity ?? startBal;
      const pnlToday = (equity != null && todayStart != null) ? equity - todayStart : null;
      const pnlLive = (equity != null && startBal != null && startBal > 0) ? equity - startBal : null;
      const pnl = settlement ? settlement.pnl_usd : (pnlToday != null ? pnlToday : pnlLive);
      const finalBal = settlement ? settlement.final_balance_usd : equity;
      const pairedShares = settlement ? settlement.paired_shares : null;
      const tradesToday = sess?.trades_today ?? 0;
      const sellTrades = (sess?.trades || []).filter(t => t.side === 'sell' && t.pnl != null);
      const avgProfit = sellTrades.length > 0 ? sellTrades.reduce((s, t) => s + (t.pnl || 0), 0) / sellTrades.length : null;
      const winRate = sess?.win_rate;

      setText('liveBadge', isArb ? 'Arb Active' : (st?.ws_connected ? 'Live Sniper Active' : 'Sniper inactive'));
      setClass('liveBadge', 'live-badge' + (isArb || st?.ws_connected ? '' : ' inactive'));
      const currentEquity = equity ?? bal;
      if (currentEquity != null && lastBalance != null && currentEquity > lastBalance) {
        const el = $('balanceMetric');
        if (el) { el.classList.add('balance-flash'); setTimeout(() => el.classList.remove('balance-flash'), 600); }
      }
      lastBalance = currentEquity;
      const balStr = bal != null ? fmtUsd(bal) : (botRunning ? '-' : fmtUsd(startBal || 23404.52));
      setText('balanceVal', balStr);
      setText('balanceDisplay', balStr);
      setText('balanceSub', 'of ' + fmtUsd(startBal || 23404.52));
      setText('pnlVal', fmtUsdSigned(pnl));
      setClass('pnlVal', 'metric-value' + (pnl != null ? (pnl >= 0 ? ' positive' : ' negative') : ''));
      setText('pnlSub', settlement ? 'Paired: ' + (pairedShares || 0).toFixed(2) + ' shares' : (pnlToday != null ? 'Today (vs midnight)' : (costDeploy != null && costDeploy > 0 ? 'Deployed: ' + fmtUsd(costDeploy) : '-')));
      setText('recordVal', fmtUsd(finalBal));
      setText('recordSub', settlement ? 'Final balance' : 'Equity (balance + positions)');
      const pnlPct = (pnl != null && startBal != null && startBal > 0) ? (pnl / startBal * 100) : null;
      const winRateStr = winRate != null ? winRate.toFixed(1) + '%' : (pnlPct != null ? (pnlPct >= 0 ? '+' : '') + pnlPct.toFixed(1) + '%' : '-');
      setText('winRateVal', winRateStr);
      setStyleProp('winRateCircle', '--pct', (winRate != null ? winRate : (pnlPct != null ? Math.min(100, Math.max(0, 50 + pnlPct)) : 0)));
      setText('tradesToday', "· Today: " + tradesToday);
      const rocVal = (pnl != null && startBal != null && startBal > 0) ? ((pnl / startBal) * 100) : null;
      const rocStr = rocVal != null ? (rocVal >= 0 ? '+' : '') + rocVal.toFixed(2) + '%' : '-';
      setText('heroBalanceVal', balStr);
      setText('heroPnlVal', (fmtUsdSigned(pnl) || '-') + (pnl != null ? (pnl >= 0 ? ' ↑' : ' ↓') : ''));
      setClass('heroPnlVal', 'hero-metric-value' + (pnl != null ? (pnl >= 0 ? ' positive' : ' negative') : ''));
      setText('heroWinRateVal', (winRateStr || '-') + ((winRate != null || pnlPct != null) ? ((winRate != null ? winRate : (50 + (pnlPct || 0))) >= 50 ? ' ↑' : ' ↓') : ''));
      setText('heroTradesVal', String(tradesToday));
      setText('heroROCVal', (rocStr || '-') + (rocVal != null ? (rocVal >= 0 ? ' ↑' : ' ↓') : ''));
      setClass('heroROCVal', 'hero-metric-value' + (rocVal != null ? (rocVal >= 0 ? ' positive' : ' negative') : ''));
      const arbPnl = sess?.arb_pnl_today ?? 0;
      const sniperPnl = sess?.sniper_pnl_today ?? 0;
      const arbWr = sess?.arb_win_rate;
      const sniperWr = sess?.sniper_win_rate;
      const arbPnlEl = $('arbPnlSub');
      const sniperPnlEl = $('sniperPnlSub');
      const arbWrEl = $('arbWinRateSub');
      const sniperWrEl = $('sniperWinRateSub');
      if (arbPnlEl) arbPnlEl.textContent = 'Arb P&L: ' + fmtUsdSigned(arbPnl);
      if (sniperPnlEl) sniperPnlEl.textContent = 'Sniper P&L: ' + fmtUsdSigned(sniperPnl);
      if (arbWrEl) arbWrEl.textContent = arbWr != null ? 'Arb WR: ' + arbWr.toFixed(1) + '%' : 'Arb: -';
      if (sniperWrEl) sniperWrEl.textContent = sniperWr != null ? 'Sniper WR: ' + sniperWr.toFixed(1) + '%' : 'Sniper: -';
      setText('avgProfitPerTrade', avgProfit != null ? 'Avg: ' + fmtUsd(avgProfit) + '/trade' : '-');
      setText('costDeployed', fmtUsd(costDeploy));
      const currentBal = equity ?? bal ?? startBal;
      if (currentBal != null) {
        if (store.peakBalance == null || currentBal > store.peakBalance) store.peakBalance = currentBal;
      }
      const peak = store.peakBalance ?? startBal ?? 1;
      const drawdownPct = (peak > 0 && currentBal != null) ? ((peak - currentBal) / peak * 100) : 0;
      const ddFill = $('drawdownFill');
      const ddPctEl = $('drawdownPct');
      const ddPeakEl = $('drawdownPeak');
      if (ddFill) {
        const pct = Math.min(100, Math.max(0, drawdownPct));
        const dashLen = 50 * Math.PI;
        ddFill.style.strokeDasharray = (pct/100 * dashLen) + ' ' + dashLen;
        ddFill.style.stroke = pct >= 15 ? 'var(--danger)' : (pct >= 10 ? 'rgba(255,159,10,1)' : (pct >= 5 ? 'var(--yellow)' : 'var(--green)'));
        if (pct >= 15) ddFill.classList.add('drawdown-pulse'); else ddFill.classList.remove('drawdown-pulse');
      }
      if (ddPctEl) ddPctEl.textContent = drawdownPct.toFixed(1) + '%';
      if (ddPeakEl) ddPeakEl.textContent = 'Peak: ' + fmtUsd(peak);
      const renderBuyFills = (sess?.session_stats || {}).buy_fills ?? 0;
      const renderSellFills = (sess?.session_stats || {}).sell_fills ?? 0;
      const renderTotalTrades = renderBuyFills + renderSellFills;
      const tradesTotalEl = $('tradesTotalVal');
      if (tradesTotalEl) {
        tradesTotalEl.textContent = renderTotalTrades;
        tradesTotalEl.className = 'trades-total' + (renderTotalTrades > 0 ? ' has-trades' : '');
      }
      const tradesTotalSubEl = $('tradesTotalSub');
      if (tradesTotalSubEl) tradesTotalSubEl.textContent = botRunning ? (renderTotalTrades === 0 ? 'No fills yet - watching for opportunities' : 'Live from order client') : 'Bot not connected yet';
      const tradesExecutedBuysEl = $('tradesExecutedBuys');
      if (tradesExecutedBuysEl) tradesExecutedBuysEl.textContent = renderBuyFills;
      const tradesExecutedSellsEl = $('tradesExecutedSells');
      if (tradesExecutedSellsEl) tradesExecutedSellsEl.textContent = renderSellFills;

      const winEnd = store.arbMarkets.length ? store.arbMarkets.reduce((acc, m) => { const e = m.end_date ? new Date(m.end_date) : null; return !acc || (e && e < acc) ? e : acc; }, null) : null;
      const rem = windowRemaining(winEnd ? (winEnd.toISOString ? winEnd.toISOString() : winEnd) : st?.window_end_utc);
      if (st?.market_closed) { setText('timerPill', 'CLOSED'); setClass('timerPill', 'pill closed'); }
      else if (st?.ws_connected || isArb) { setText('timerPill', 'LIVE'); setClass('timerPill', 'pill live'); }
      else { setText('timerPill', 'WAITING'); setClass('timerPill', 'pill waiting'); }
      setText('timerVal', rem != null ? rem : (botRunning ? '-' : 'Start bot'));
      const timerWindowClosed = $('timerWindowClosed');
      if (timerWindowClosed) timerWindowClosed.style.display = (rem === '0:00') ? 'block' : 'none';
      setText('syncedPill', (st?.ws_connected || store.wsState === 'connected') ? 'Synchronized' : '-');

      if (isArb && arbOpp) {
        setText('assetName', 'Best: ' + (arbOpp.market?.asset || '?'));
        const arbSummaryEl = $('arbSummary');
        if (arbSummaryEl) {
          arbSummaryEl.style.display = 'block';
          arbSummaryEl.className = 'arb-summary' + (arbOpp.countAboveThreshold > 0 ? ' positive' : '');
          setText('arbSummaryText', arbOpp.countAboveThreshold + ' of ' + arbOpp.totalMarkets + ' above ' + ((store.arbThreshold || 0.03) * 100).toFixed(1) + '% threshold');
        }
      } else {
        setText('assetName', isArb ? '4 Arb Markets' : (asset + ' Up/Down'));
        const arbSummaryEl = $('arbSummary');
        if (arbSummaryEl) arbSummaryEl.style.display = 'none';
      }
      const wsDisplay = getDisplayWsState ? getDisplayWsState() : store.wsState;
      const reconnectingHint = (isArb && wsDisplay === 'reconnecting') ? ' (reconnecting)' : '';
      setText('assetStatus', (st?.market_closed ? ' Closed' : ((st?.ws_connected || isArb) ? ' Open' : '')) + reconnectingHint);
      const assetPriceStale = !arbOpp && (upAsk != null && downAsk != null) && (upAsk + downAsk) > ARB_MAX_COMBINED;
      const displayCost = cost ?? arbOpp?.cost;
      setText('assetPrice', st?.market_closed ? '-' : (assetPriceStale ? 'Stale' : (displayCost != null ? fmtUsd(displayCost) : (isArb ? 'See heatmap' : '-'))));
      setText('costExplain', st?.market_closed ? 'Session complete' : (displayCost != null ? 'Pay ' + fmtUsd(displayCost) + (displayCost < 1 ? ' → Profit ' + ((1 - displayCost) * 100).toFixed(0) + '¢' : ' → Lose ' + ((displayCost - 1) * 100).toFixed(0) + '¢') : (isArb && !arbOpp ? 'All markets stale' : '-')));
      setText('effectiveCost', cost != null ? fmtUsd(cost) : '-');
      setText('currentSpread', spreadVal != null ? (spreadVal * 100).toFixed(2) + '%' : '-');
      setClass('currentSpread', 'spread-val' + (spreadVal != null && spreadVal >= (store.arbThreshold || 0.03) ? ' positive' : ''));
      const lastOpp = store.lastOpportunity || st?.arb_last_opportunity_ts;
      const lastOppEl = $('lastOpportunity');
      const lastOppStr = lastOpp ? new Date(lastOpp).toLocaleTimeString() : '-';
      if (lastOppEl) {
        const prevStr = lastOppEl.textContent;
        setText('lastOpportunity', lastOppStr);
        if (lastOppStr !== '-' && lastOppStr !== prevStr) {
          lastOppEl.classList.add('last-opportunity-pulse');
          setTimeout(() => lastOppEl.classList.remove('last-opportunity-pulse'), 1500);
        }
      } else { setText('lastOpportunity', lastOppStr); }
      setText('edgeDisplay', st?.market_closed ? '-' : (saneEdge != null ? (saneEdge >= 0 ? '+' : '') + (saneEdge * 100).toFixed(2) + '%' : (cost != null ? (cost < 1 ? 'Positive' : 'Negative') : '-')));

      let statusMsg = !botRunning ? (isArb ? 'Arb bot running' : 'Enter slug and click Start Bot') : (st?.market_closed ? 'Market closed' : (saneEdge != null && saneEdge >= 0.00025 ? 'Ready! Bot will buy when orders available' : (saneEdge != null && saneEdge >= 0 ? 'Nearly ready' : (cost != null && cost < 1.5 ? 'Waiting - cost too high' : 'Connecting…'))));
      if (isArb && arbOpp && botRunning && !st?.market_closed) {
        const threshPct = ((store.arbThreshold || 0.03) * 100).toFixed(1);
        statusMsg = arbOpp.spread >= (store.arbThreshold || 0.03) ? 'Yes – ' + (arbOpp.market?.asset || '?') + ' has ' + (arbOpp.spread * 100).toFixed(2) + '% spread (≥' + threshPct + '%)' : 'No – best ' + (arbOpp.market?.asset || '?') + ' at $' + arbOpp.cost.toFixed(2) + ', need <$1';
      }
      const tsEl = $('tradeStatus');
      const tsIcon = $('tradeStatusIcon');
      const tsText = $('tradeStatusText');
      let tsState = 'waiting';
      if (!botRunning) tsState = 'waiting';
      else if (st?.market_closed) tsState = 'bad';
      else if (saneEdge != null && saneEdge >= 0.00025) tsState = 'ready';
      else if (saneEdge != null && saneEdge >= 0) tsState = 'ready';
      else if (cost != null && cost < 1.5) tsState = 'waiting';
      if (tsEl) {
        tsEl.className = 'trade-status ' + tsState + (statusMsg.includes('Connecting') ? ' trade-status-loading' : '');
      }
      if (tsIcon) tsIcon.textContent = !botRunning ? '▶' : (st?.market_closed ? '●' : (saneEdge != null && saneEdge >= 0.00025 ? '✓' : (saneEdge != null && saneEdge >= 0 ? '◐' : '○')));
      if (tsText) tsText.textContent = statusMsg;

      const sumEl = $('settlementSummary');
      if (sumEl) sumEl.style.display = settlement ? 'block' : 'none';
      if (settlement) {
        setText('settlementPaired', (settlement.paired_shares || 0).toFixed(2));
        setText('settlementCost', fmtUsd(settlement.paired_cost_usd));
        setText('settlementReturn', fmtUsd(settlement.paired_return_usd));
        setText('settlementUnpairedUp', (settlement.up_unpaired_shares || 0).toFixed(2));
        setText('settlementUnpairedDown', (settlement.down_unpaired_shares || 0).toFixed(2));
      }

      const arbPos = store.livePositions?.arb || [];
      const sniperPos = store.livePositions?.sniper || [];
      const ocPos = store.livePositions?.order_client || store.positions;
      let posHtml = '';
      if (arbPos.length === 0 && sniperPos.length === 0 && (ocPos || []).length === 0) {
        posHtml = '<div class="positions-empty-state"><div class="positions-empty-icon">+</div><div class="positions-empty-title">No active positions</div><div class="positions-empty-sub">Positions appear here when arb or sniper enters a trade</div></div>';
      } else {
        arbPos.forEach(p => {
          posHtml += '<div class="position-card arb"><strong>[ARB]</strong> ' + (p.asset || '') + ' YES+NO cost ' + fmtUsd(p.combined_cost) + '</div>';
        });
        sniperPos.forEach(p => {
          posHtml += '<div class="position-card sniper"><strong>[SNIPER]</strong> ' + (p.asset || '') + ' ' + (p.direction || '') + ' ' + fmtUsd(p.size_usdc) + ' conf ' + (p.confidence || 0).toFixed(0) + '%</div>';
        });
        (ocPos || []).forEach(p => {
          posHtml += '<div class="position-card"><strong>Order</strong> ' + (p.outcome || '') + ' ' + fmtUsd(p.size) + ' @ ' + (p.avg_price || 0).toFixed(4) + '</div>';
        });
      }
      setHtml('positionsContainer', posHtml);
      const orders = store.orders;
      setHtml('ordersBody', orders.length === 0 ? '<tr><td colspan="4" style="color:var(--text-muted)">No open orders</td></tr>' : orders.map(o => '<tr><td>' + (o.side || 'buy').toUpperCase() + '</td><td>' + o.outcome + '</td><td>' + o.price.toFixed(4) + '</td><td>' + (o.side === 'sell' ? o.size.toFixed(2) + ' sh' : o.size) + '</td></tr>').join(''));

      const events = store.eventFeed || [];
      function fmtEvent(ev) {
        const t = ev.ts ? ev.ts.slice(11, 19) : '-';
        const strat = (ev.strategy || '').toUpperCase();
        const tag = strat === 'ARB' ? 'arb' : strat === 'SNIPER' ? 'sniper' : '';
        const isMissed = (ev.event_type || '') === 'MISSED';
        let msg = (ev.event_type || '') + ' ' + (ev.asset || '') + (ev.direction ? ' ' + ev.direction : '');
        if (ev.token_price != null) msg += ' @ ' + ev.token_price.toFixed(2);
        if (ev.size_usd != null) msg += ' ' + fmtUsd(ev.size_usd);
        if (ev.pnl_usd != null) msg += ' P&L ' + fmtUsdSigned(ev.pnl_usd);
        if (ev.pnl_pct != null) msg += ' (' + (ev.pnl_pct >= 0 ? '+' : '') + ev.pnl_pct + '%)';
        if (ev.confidence != null) msg += ' conf ' + ev.confidence.toFixed(0);
        if (ev.reason) msg += ' - ' + ev.reason;
        const cls = isMissed ? 'missed' : (ev.pnl_usd != null ? (ev.pnl_usd >= 0 ? 'won' : 'lost') : '');
        return { t, strat, tag, msg, cls, isMissed };
      }
      let filtered = events.map(fmtEvent);
      if (store.activityFilter === 'arb') filtered = filtered.filter(e => e.strat === 'ARB');
      else if (store.activityFilter === 'sniper') filtered = filtered.filter(e => e.strat === 'SNIPER');
      else if (store.activityFilter === 'missed') filtered = filtered.filter(e => e.isMissed);
      const emptyMsg = filtered.length === 0 ? (events.length === 0 ? 'Waiting for events…' : 'No events match filter') : '';
      const contentKey = filtered.length + '|' + (filtered[0]?.t ?? '') + '|' + (filtered[0]?.msg?.slice(0, 80) ?? '') + '|' + (filtered[filtered.length - 1]?.t ?? '');
      if (contentKey !== lastActivityFeedContentKey) {
        lastActivityFeedContentKey = contentKey;
        const feedHtml = filtered.length ? filtered.slice(0, 100).map((a, i) => '<div class="activity-item ' + (a.tag || '') + ' ' + a.cls + '"><span class="activity-time">' + escapeHtml(a.t) + '</span><span class="event-strategy ' + a.tag + '">[' + a.strat + ']</span><span class="activity-msg ' + (a.cls === 'won' ? 'won' : (a.cls === 'lost' ? 'lost' : '')) + '" title="' + escapeHtml(a.msg) + '">' + escapeHtml(a.msg) + '</span></div>').join('') : '<div class="activity-item"><span class="activity-time">-</span><span class="activity-msg" style="color:var(--text-muted)">' + escapeHtml(emptyMsg) + '</span></div>';
        const feedEl = $('activityFeed');
        if (feedEl) {
          const scrollTop = feedEl.scrollTop;
          const scrollHeight = feedEl.scrollHeight;
          const clientHeight = feedEl.clientHeight;
          const wasNearBottom = clientHeight >= scrollHeight || (scrollHeight - scrollTop - clientHeight) < 60;
          if (feedEl.innerHTML !== feedHtml) feedEl.innerHTML = feedHtml;
          if (wasNearBottom && filtered.length > 0) {
            feedEl.scrollTo({ top: feedEl.scrollHeight, behavior: 'smooth' });
          } else {
            const target = Math.min(scrollTop, Math.max(0, feedEl.scrollHeight - feedEl.clientHeight));
            feedEl.scrollTo({ top: target, behavior: 'smooth' });
          }
        }
      }

      const orphans = (store.livePositions?.arb || []).filter(p => p.status === 'orphaned');
      const orphanSlot = $('orphanBannerSlot');
      const orphanBanner = $('orphanBanner');
      if (orphanSlot && orphanBanner) {
        if (orphans.length > 0) {
          orphanSlot.classList.remove('hidden');
          const filledAt = orphans[0].filled_at ? new Date(orphans[0].filled_at).getTime() : Date.now();
          const elapsedMin = Math.floor((Date.now() - filledAt) / 60000);
          orphanBanner.innerHTML = orphans.map(o => '<div class="orphan-row">⚠ ORPHANED POSITION — ' + (o.asset || '?') + ' | One leg filled, other failed | Leg: ' + (o.direction || '') + ' | Size: $' + (o.size || 0).toFixed(2) + ' | Time elapsed: ' + elapsedMin + 'm | Action: Attempting to unwind...</div>').join('');
        } else {
          orphanSlot.classList.add('hidden');
        }
      }
      const botState = store.botState;
      const pauseBanner = $('pauseBanner');
      const pauseBannerSlot = $('pauseBannerSlot');
      if (pauseBanner && pauseBannerSlot) {
        if (botState && botState.state) {
          pauseBannerSlot.classList.remove('hidden');
          pauseBanner.className = 'pause-banner ' + (botState.state === 'PAUSED' ? 'paused' : 'running');
          setText('botStateText', botState.state);
          setText('pauseReasonText', botState.pause_reason || '');
          setStyle('resumeBtn', 'display', botState.state === 'PAUSED' ? 'inline-block' : 'none');
        } else { pauseBannerSlot.classList.add('hidden'); }
      }

      if (store.arbMarkets.length) {
        setStyle('heatmapSection', 'display', 'block');
        maybeUpdateHeatmap();
      } else {
        setStyle('heatmapSection', 'display', 'none');
        store.lastHeatmapRenderAt = 0;
        store.heatmapSmoothed = {};
      }

      const signals = store.sniperSignals || {};
      const sigGrid = $('sniperSignalGrid');
      const sniperSection = $('sniperSignalSection');
      if (sniperSection) sniperSection.style.display = (isArb && Object.keys(signals).length > 0) ? 'block' : 'none';
      const SNIPER_MIN_CONFIDENCE = 70;
      const sessTrades = sess?.trades || [];
      const sniperResolved = sessTrades.filter(t => t.strategy === 'sniper' && t.pnl != null);
      const arbResolved = sessTrades.filter(t => t.strategy === 'arb' && t.pnl != null);
      function evForAsset(asset) {
        const assetTrades = sniperResolved.filter(t => (t.asset || '').toUpperCase() === (asset || '').toUpperCase());
        if (assetTrades.length < 5) return null;
        const wins = assetTrades.filter(t => (t.pnl || 0) > 0); const losses = assetTrades.filter(t => (t.pnl || 0) <= 0);
        const winRate = wins.length / assetTrades.length;
        const avgWin = wins.length ? wins.reduce((s,t) => s + (t.pnl||0), 0) / wins.length : 0;
        const avgLoss = losses.length ? Math.abs(losses.reduce((s,t) => s + (t.pnl||0), 0) / losses.length) : 0;
        const lossRate = 1 - winRate;
        return (winRate * avgWin) - (lossRate * avgLoss);
      }
      if (sigGrid && Object.keys(signals).length > 0) {
        Object.entries(signals).forEach(([slug, s]) => {
          const hist = store.signalHistory[slug] || [];
          const conf = Math.max(s.up_signal?.confidence || 0, s.down_signal?.confidence || 0);
          if (conf > 0) {
            store.signalHistory[slug] = [...hist, conf].slice(-20);
          }
        });
        sigGrid.innerHTML = Object.entries(signals).map(([slug, s]) => {
          const up = s.up_signal || {}; const down = s.down_signal || {};
          const best = (up.confidence || 0) >= (down.confidence || 0) ? up : down;
          const conf = best.confidence || 0;
          const dir = conf >= 50 ? (best.direction || (up.confidence >= down.confidence ? 'UP' : 'DOWN')) : '-';
          const entry = conf >= SNIPER_MIN_CONFIDENCE ? 'CONFIRMED' : (conf >= 50 ? 'WAITING' : 'NO TRADE');
          const barColor = conf >= 70 ? 'var(--green)' : (conf >= 50 ? 'var(--yellow)' : 'var(--red)');
          const confBar = '<div style="background:rgba(48,54,61,0.6);height:8px;border-radius:4px;overflow:hidden"><div style="width:' + Math.min(100, conf) + '%;height:100%;background:' + barColor + '"></div></div>';
          const evVal = evForAsset(s.asset || slug);
          const evStr = evVal != null ? (evVal >= 0 ? '+$' + evVal.toFixed(2) : '-$' + Math.abs(evVal).toFixed(2)) : 'calculating...';
          const evCls = evVal != null ? (evVal >= 0 ? 'positive' : 'negative') : '';
          const assetTrades = sniperResolved.filter(t => (t.asset || '').toUpperCase() === ((s.asset || slug) || '').toUpperCase());
          const wins = assetTrades.filter(t => (t.pnl || 0) > 0); const losses = assetTrades.filter(t => (t.pnl || 0) <= 0);
          const wStr = wins.length; const lStr = losses.length;
          const avgW = wins.length ? wins.reduce((a,t) => a + (t.pnl||0), 0) / wins.length : 0;
          const avgL = losses.length ? Math.abs(losses.reduce((a,t) => a + (t.pnl||0), 0) / losses.length) : 0;
          const evDetail = assetTrades.length >= 5 ? ('W: ' + wStr + ' | L: ' + lStr + ' | Avg W: $' + avgW.toFixed(2) + ' | Avg L: $' + avgL.toFixed(2)) : '';
          const evWarning = evVal != null && evVal < 0 && assetTrades.length >= 5 ? '<span class="ev-warning">⚠ Negative EV — review signals</span>' : '';
          const hist = (store.signalHistory[slug] || []).slice(-20);
          let sparklineSvg = '';
          if (hist.length >= 2) {
            const w = 400; const h = 40; const pad = 4;
            const minV = Math.min(...hist, 0); const maxV = Math.max(...hist, 100); const range = Math.max(maxV - minV, 1);
            const pts = hist.map((v, i) => ((i / Math.max(1, hist.length - 1)) * (w - 2 * pad) + pad) + ',' + (h - pad - ((v - minV) / range) * (h - 2 * pad)));
            const lastV = hist[hist.length - 1];
            const lineColor = lastV >= 70 ? '#30D158' : (lastV >= 45 ? '#FFD60A' : '#FF453A');
            const safeId = 'spk' + slug.replace(/[^a-z0-9]/gi,'').slice(0,8);
            sparklineSvg = '<svg class="signal-sparkline" viewBox="0 0 ' + w + ' ' + h + '" style="width:100%;height:40px" pointer-events="none"><defs><linearGradient id="' + safeId + '" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="' + lineColor + '"/><stop offset="1" stop-color="' + lineColor + '" stop-opacity="0"/></linearGradient></defs><path fill="url(#' + safeId + ')" d="M' + pts[0] + ' L' + pts.slice(1).join(' L') + ' L' + pts[pts.length-1].split(',')[0] + ',' + (h-pad) + ' Z"/><path stroke="' + lineColor + '" stroke-width="2" fill="none" d="M' + pts.join(' L') + '"/><circle cx="' + pts[pts.length-1].split(',')[0] + '" cy="' + pts[pts.length-1].split(',')[1] + '" r="4" fill="' + lineColor + '"/></svg><div class="signal-sparkline-label">Last 20 readings</div>';
          }
          const arcColor = conf >= 70 ? '#30D158' : (conf >= 50 ? '#FFD60A' : '#FF453A');
          const arcSvg = '<svg class="sniper-confidence-arc" viewBox="0 0 60 60"><path d="M10 50 A 20 20 0 0 1 50 50" fill="none" stroke="rgba(255,255,255,0.1)" stroke-width="5"/><path d="M10 50 A 20 20 0 0 1 50 50" fill="none" stroke="' + arcColor + '" stroke-width="5" stroke-dasharray="' + (conf/100*62.8) + ' 62.8" stroke-linecap="round"/><text x="30" y="38" text-anchor="middle" class="sniper-confidence-value" fill="rgba(255,255,255,0.95)">' + conf.toFixed(0) + '%</text></svg>';
          const pills = [
            ['RSI', up.rsi != null ? up.rsi.toFixed(0) : '-'],
            ['MACD', up.macd_hist != null ? up.macd_hist.toFixed(4) : '-'],
            ['BB', up.bb_position != null ? up.bb_position.toFixed(2) : '-'],
            ['VWAP', up.vwap_dist != null ? (up.vwap_dist * 100).toFixed(2) + '%' : '-'],
            ['Dir', dir],
            ['Entry', entry]
          ].map(([lbl, val]) => '<span class="sniper-indicator-pill' + (lbl === 'Entry' && val === 'NO TRADE' ? ' sniper-entry-no' : '') + '">' + lbl + ': ' + val + '</span>').join('');
          const evHtml = '<div class="ev-row"><span class="ev-val ' + evCls + '">EV: ' + (evVal != null ? (evVal >= 0 ? '+' : '') + '$' + evVal.toFixed(2) : 'calculating...') + ' / trade</span>' + evWarning + '</div>';
          return '<div class="sniper-signal-card"><div class="sniper-signal-left"><div class="sniper-signal-asset">' + (s.asset || slug) + '</div>' + arcSvg + '</div><div class="sniper-signal-right">' + pills + evHtml + (evDetail ? '<div class="ev-detail">' + evDetail + '</div>' : '') + (sparklineSvg ? sparklineSvg : '') + '</div></div>';
        }).join('');
      }

      const sessionStart = st?.session_start_time;
      const pnls = (sess?.trades || []).filter(t => t.pnl != null).map(t => t.pnl);
      const bestTrade = pnls.length ? Math.max(...pnls) : null;
      const worstTrade = pnls.length ? Math.min(...pnls) : null;
      const totalProfit = (sess?.arb_pnl_today || 0) + (sess?.sniper_pnl_today || 0);
      const arbTrades = sess?.arb_resolved ?? 0;
      const sniperTrades = sess?.sniper_resolved ?? 0;
      const sessionStatsRows = [
        ['Session start', sessionStart ? new Date(sessionStart).toLocaleTimeString() : '-'],
        ['Arb trades', arbTrades],
        ['Sniper trades', sniperTrades],
        ['Arb profit', fmtUsdSigned(sess?.arb_pnl_today)],
        ['Sniper profit', fmtUsdSigned(sess?.sniper_pnl_today)],
        ['Total profit', fmtUsdSigned(totalProfit)],
        ['Arb win rate', sess?.arb_win_rate != null ? sess.arb_win_rate.toFixed(1) + '%' : '-'],
        ['Sniper win rate', sess?.sniper_win_rate != null ? sess.sniper_win_rate.toFixed(1) + '%' : '-'],
        ['Best trade', fmtUsd(bestTrade)],
        ['Worst trade', fmtUsd(worstTrade)],
        ['Avg/trade', fmtUsd(avgProfit)],
      ];
      function sessStatCls(l, v) {
        if (l.includes('win rate') && typeof v === 'string' && v !== '-') {
          const num = parseFloat(v);
          if (!isNaN(num)) return num >= 50 ? ' stat-positive' : (num < 50 ? ' stat-negative' : '');
        }
        if (l.includes('profit') && typeof v === 'string' && v.startsWith('-')) return ' stat-negative';
        if (l.includes('profit') && typeof v === 'string' && v.startsWith('+')) return ' stat-positive';
        return '';
      }
      setHtml('sessionStatsGrid', sessionStatsRows.map(([l, v]) => '<div class="modal-stat"><span>' + l + '</span><span class="' + sessStatCls(l, v) + '">' + v + '</span></div>').join(''));
      const allResolved = (sess?.trades || []).filter(t => t.pnl != null);
      store.last50Trades = allResolved.slice(-50);
      const last10 = store.last50Trades.slice(-10);
      const last25 = store.last50Trades.slice(-25);
      const wr10 = last10.length ? (last10.filter(t=>(t.pnl||0)>0).length/last10.length*100) : null;
      const wr25 = last25.length ? (last25.filter(t=>(t.pnl||0)>0).length/last25.length*100) : null;
      const wrSession = winRate;
      const arbResolvedList = store.last50Trades.filter(t=>t.strategy==='arb');
      const sniperResolvedList = store.last50Trades.filter(t=>t.strategy==='sniper');
      function rollingWr(trades, window) {
        if (trades.length < 2) return [];
        const out = [];
        for (let i = 0; i < trades.length; i++) {
          const w = trades.slice(Math.max(0,i-window+1), i+1);
          const wins = w.filter(t=>(t.pnl||0)>0).length;
          out.push(wins / w.length * 100);
        }
        return out;
      }
      const arbRolling = rollingWr(arbResolvedList, 20);
      const sniperRolling = rollingWr(sniperResolvedList, 20);
      const rwChart = $('rollingWinRateChart');
      const rwLabels = $('rollingWinRateLabels');
      if (rwChart && (arbRolling.length > 0 || sniperRolling.length > 0)) {
        const w = 400, h = 120, pad = 30;
        let svg = '<line x1="' + pad + '" y1="' + (h-pad-50) + '" x2="' + (w-pad) + '" y2="' + (h-pad-50) + '" stroke="rgba(255,255,255,0.3)" stroke-dasharray="4"/>';
        const maxLen = Math.max(arbRolling.length, sniperRolling.length);
        if (arbRolling.length >= 2) {
          const pts = arbRolling.map((v,i)=>(pad+(i/(maxLen-1||1))*(w-2*pad))+','+(h-pad-(v/100)*(h-2*pad)));
          svg += '<path stroke="#0A84FF" stroke-width="2" fill="none" d="M'+pts.join(' L')+'"/>';
        }
        if (sniperRolling.length >= 2) {
          const pts = sniperRolling.map((v,i)=>(pad+(i/(maxLen-1||1))*(w-2*pad))+','+(h-pad-(v/100)*(h-2*pad)));
          svg += '<path stroke="#BF5AF2" stroke-width="2" fill="none" d="M'+pts.join(' L')+'"/>';
        }
        rwChart.innerHTML = svg;
      }
      if (rwLabels) {
        const wrCls = (v) => v == null ? 'stat-neutral' : (v >= 50 ? 'stat-positive' : 'stat-negative');
        rwLabels.innerHTML = 'Last 10: <span class="' + wrCls(wr10) + '">' + (wr10!=null ? wr10.toFixed(1)+'%' : '-') + '</span> | Last 25: <span class="' + wrCls(wr25) + '">' + (wr25!=null ? wr25.toFixed(1)+'%' : '-') + '</span> | Session: <span class="' + wrCls(wrSession) + '">' + (wrSession!=null ? wrSession.toFixed(1)+'%' : '-') + '</span>';
      }
      const healthData = store.health || {};
      function relativeAge(isoTs) {
        if (!isoTs) return 'never';
        const seconds = Math.floor((Date.now() - new Date(isoTs).getTime()) / 1000);
        if (seconds < 60) return seconds + 's ago';
        if (seconds < 3600) return Math.floor(seconds / 60) + 'm ago';
        return Math.floor(seconds / 3600) + 'h ago';
      }
      function getHealthColor(source, lastOkTs, wsState) {
        if (source === 'ws') {
          if (wsState === 'connected') return 'green';
          if (wsState === 'reconnecting') return 'yellow';
          return 'red';
        }
        if (!lastOkTs) return 'red';
        const ageSeconds = (Date.now() - new Date(lastOkTs).getTime()) / 1000;
        const thresholds = source === 'gamma' ? [1800, 3600] : [10, 30];
        if (ageSeconds < thresholds[0]) return 'green';
        if (ageSeconds < thresholds[1]) return 'yellow';
        return 'red';
      }
      function formatHealthLabel(name, ts, wsState, wsLastMsg, wsReconnectAttempt, wsDisconnectedAt) {
        if (name === 'WebSocket') {
          if (wsState === 'connected') return 'Connected · ' + relativeAge(wsLastMsg) + ' last msg';
          if (wsState === 'reconnecting') return 'Reconnecting · attempt ' + (wsReconnectAttempt || 0);
          return 'Disconnected · ' + relativeAge(wsDisconnectedAt || ts || null);
        }
        const age = relativeAge(ts);
        const timeStr = ts ? new Date(ts).toLocaleTimeString() : '';
        return age + (timeStr ? ' <span class="health-ts">(' + timeStr + ')</span>' : '');
      }
      const healthRows = [
        ['Kraken API', 'kraken', healthData.kraken_last_ok],
        ['Polymarket CLOB', 'clob', healthData.clob_last_ok],
        ['Gamma API', 'gamma', healthData.gamma_last_ok],
        ['Coinbase API', 'coinbase', healthData.coinbase_last_ok, healthData.coinbase_enabled],
        ['WebSocket', 'ws', healthData.ws_last_message],
      ];
      const healthEl = $('healthRows');
      if (healthEl) {
        healthEl.innerHTML = healthRows.map((row) => {
          const name = row[0], source = row[1], ts = row[2], enabled = row[3];
          let dot, label;
          if (source === 'coinbase') {
            if (!enabled) {
              dot = 'grey';
              label = 'Not configured';
            } else {
              dot = getHealthColor('poll', ts, null);
              label = formatHealthLabel(name, ts, null);
            }
          } else if (source === 'ws') {
            dot = getHealthColor('ws', null, healthData.ws_state);
            label = formatHealthLabel(name, ts, healthData.ws_state, healthData.ws_last_message, healthData.ws_reconnect_attempt, healthData.ws_disconnected_at);
          } else {
            dot = getHealthColor(source, ts, healthData.ws_state);
            label = formatHealthLabel(name, ts, healthData.ws_state, healthData.ws_last_message, healthData.ws_reconnect_attempt, healthData.ws_disconnected_at);
          }
          return '<div class="health-row"><span class="health-dot ' + dot + '"></span><span>' + name + '</span><span>' + label + '</span></div>';
        }).join('');
      }
      const feeBps = store.feeBps || 100;
      const allTrades = sess?.trades || [];
      const buyFills = allTrades.filter(t => t.side === 'buy');
      let totalFees = 0;
      buyFills.forEach(t => {
        const sz = (t.size || 0) * (t.price || 0);
        totalFees += sz * (feeBps / 10000);
      });
      const grossProfit = Math.max(0, (allTrades.filter(t => (t.pnl || 0) > 0).reduce((a, t) => a + (t.pnl || 0), 0)));
      const netProfit = grossProfit - totalFees;
      const feeDrag = grossProfit > 0 ? (totalFees / grossProfit * 100) : 0;
      const sellTradesForFee = allTrades.filter(t => t.side === 'sell' && t.pnl != null);
      const avgWin = sellTradesForFee.filter(t=>(t.pnl||0)>0).length ? sellTradesForFee.filter(t=>(t.pnl||0)>0).reduce((a,t)=>a+(t.pnl||0),0) / sellTradesForFee.filter(t=>(t.pnl||0)>0).length : 0;
      const avgLoss = sellTradesForFee.filter(t=>(t.pnl||0)<=0).length ? Math.abs(sellTradesForFee.filter(t=>(t.pnl||0)<=0).reduce((a,t)=>a+(t.pnl||0),0)) / sellTradesForFee.filter(t=>(t.pnl||0)<=0).length : 0;
      const feePerTrade = buyFills.length ? totalFees / buyFills.length : 0;
      const beThreshold = (avgWin + avgLoss) > 0 ? (feePerTrade / (avgWin + avgLoss) * 100) : 0;
      const feeRows = [
        ['Total fees paid', fmtUsd(totalFees)],
        ['Gross profit', fmtUsd(grossProfit)],
        ['Net profit', fmtUsd(netProfit)],
        ['Fee drag %', grossProfit > 0 ? feeDrag.toFixed(2) + '%' : '-'],
        ['Break-even win rate', (avgWin + avgLoss) > 0 ? beThreshold.toFixed(1) + '%' : '-'],
      ];
      const feeEl = $('feeTrackerRows');
      if (feeEl) feeEl.innerHTML = feeRows.map(([l,v]) => '<div class="liquidity-row"><span class="liquidity-label">' + l + '</span><span class="' + (l.includes('Net') && v.toString().startsWith('-') ? 'liquidity-val-negative' : '') + '">' + v + '</span></div>').join('');
      const obData = store.orderbookData;
      const obWrap = $('orderbookDepthWrap');
      if (obWrap && obData && obData.bids && obData.asks) {
        obWrap.style.display = 'block';
        setText('orderbookAsset', obData.asset || '-');
        const bestBid = obData.bids[0]?.price; const bestAsk = obData.asks[0]?.price;
        const spread = (bestBid != null && bestAsk != null) ? (bestAsk - bestBid).toFixed(4) : '-';
        setText('orderbookSpread', 'Spread: ' + spread);
        const bidSum = obData.bids.reduce((s,l)=>s+(l.size||0),0);
        const askSum = obData.asks.reduce((s,l)=>s+(l.size||0),0);
        const liq = bidSum + askSum;
        const liqLabel = liq > 1000 ? 'HIGH' : (liq > 100 ? 'MED' : 'LOW');
        setText('orderbookLiquidity', 'Liquidity: ' + liqLabel);
        const maxSize = Math.max(...obData.bids.map(l=>l.size||0), ...obData.asks.map(l=>l.size||0), 1);
        let bidHtml = obData.bids.map((l,i)=>{
          const cum = obData.bids.slice(0,i+1).reduce((s,x)=>s+(x.size||0),0);
          const w = ((l.size||0)/maxSize*100);
          return '<div class="ob-row"><span>' + (l.price||0).toFixed(2) + '</span><span>' + (l.size||0).toFixed(0) + '</span><div class="ob-bar" style="width:' + w + '%"></div></div>';
        }).join('');
        let askHtml = obData.asks.map((l,i)=>{
          const w = ((l.size||0)/maxSize*100);
          return '<div class="ob-row"><span>' + (l.price||0).toFixed(2) + '</span><span>' + (l.size||0).toFixed(0) + '</span><div class="ob-bar asks" style="width:' + w + '%"></div></div>';
        }).join('');
        setHtml('orderbookBids', bidHtml || '<span class="text-muted">—</span>');
        setHtml('orderbookAsks', askHtml || '<span class="text-muted">—</span>');
      } else if (obWrap) obWrap.style.display = 'none';
      renderCandlesticks();

      const newsItems = store.newsItems || [];
      const newsFeedEl = $('newsFeed');
      if (newsFeedEl) {
        if (newsItems.length === 0) {
          newsFeedEl.innerHTML = '<div class="news-item"><span class="news-source">-</span><span class="news-link" style="color:var(--text-muted);cursor:default">Loading news…</span><span class="news-time">-</span></div>';
        } else {
          const newsHtml = newsItems.slice(0, 25).map(n => {
            const title = escapeHtml(n.title || '');
            const link = escapeHtml(n.link || '#');
            const source = escapeHtml(n.source || 'News');
            let timeStr = '-';
            if (n.published) {
              try {
                const d = new Date(n.published);
                if (!isNaN(d.getTime())) timeStr = d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
              } catch (_) {}
            }
            return '<div class="news-item"><span class="news-source">' + source + '</span><a class="news-link" href="' + link + '" target="_blank" rel="noopener">' + title + '</a><span class="news-time">' + timeStr + '</span></div>';
          }).join('');
          newsFeedEl.innerHTML = newsHtml;
        }
      }

      updateWsIndicator();
    }

    function effectiveCost(up, down, feeBps) {
      if (up == null || down == null) return null;
      return up + down + (feeBps || 0) / 10000;
    }
    function edge(up, down, feeBps) {
      const c = effectiveCost(up, down, feeBps);
      return c != null ? 1 - c : null;
    }

    let pollIntervalId = null;
    let pollWsIndicatorId = null;
    let autoRetryTimeoutId = null;
    function stopPollingPermanently() {
      if (store.pollCircuitOpen) return;
      store.pollCircuitOpen = true;
      if (pollIntervalId) { clearInterval(pollIntervalId); pollIntervalId = null; }
      if (pollWsIndicatorId) { clearInterval(pollWsIndicatorId); pollWsIndicatorId = null; }
      if (autoRetryTimeoutId) { clearTimeout(autoRetryTimeoutId); autoRetryTimeoutId = null; }
      console.warn('Dashboard polling paused due to repeated errors – auto-retry in 15s');
      setText('tradeStatusText', 'Connection lost – retrying in 15s…');
      const retryBtn = $('retryPollBtn');
      if (retryBtn) { retryBtn.style.display = 'inline-block'; }
      autoRetryTimeoutId = setTimeout(() => {
        autoRetryTimeoutId = null;
        if (!store.pollCircuitOpen) return;
        store.pollCircuitOpen = false;
        store.consecutivePollFailures = 0;
        store.pollCycleCount = 0;
        store.sseConsecutiveErrors = 0;
        store.wsConsecutiveErrors = 0;
        store.wsReconnectScheduled = false;
        const btn = $('retryPollBtn');
        if (btn) btn.style.display = 'none';
        setText('tradeStatusText', 'Reconnecting…');
        addActivity('Auto-retry after connection loss', '');
        connectSSE();
        startPolling();
      }, AUTO_RETRY_AFTER_STOP_MS);
    }
    function schedulePollPause() {
      if (store.consecutivePollFailures >= MAX_ERRORS) {
        stopPollingPermanently();
        return;
      }
      if (pollIntervalId) { clearInterval(pollIntervalId); pollIntervalId = null; }
      if (pollWsIndicatorId) { clearInterval(pollWsIndicatorId); pollWsIndicatorId = null; }
      setTimeout(() => {
        if (store.pollCircuitOpen) return;
        store.consecutivePollFailures = 0;
        pollIntervalId = setInterval(pollBalance, BALANCE_POLL_MS);
        pollWsIndicatorId = setInterval(updateWsIndicator, 1000);
        pollBalance();
      }, POLL_PAUSE_MS);
    }

    async function pollBalance() {
      if (store.pollCircuitOpen) return;
      try {
        const fetcher = (url) => fetchWithTimeout(url).then(r => r.ok ? r.json() : {}).catch(() => ({}));
        const [st, mkt, pos, ord, cfg, sess, botState, arb, wsTokens, livePos, sniperSigs, spotPrices, newsData] = await Promise.all([
          fetcher('/status'),
          fetcher('/market'),
          fetcher('/positions').then(d => d.positions !== undefined ? d : { positions: [] }),
          fetcher('/orders').then(d => d.orders !== undefined ? d : { orders: [] }),
          fetcher('/config'),
          fetcher('/session-stats'),
          fetcher('/bot-state'),
          fetcher('/arb-markets'),
          fetcher('/ws-tokens'),
          fetcher('/live-positions'),
          fetcher('/sniper-signals'),
          fetcher('/spot-prices'),
          fetcher('/news'),
        ]);
        if (Object.keys(st).length === 0 && Object.keys(mkt).length === 0 && !arb?.markets?.length) {
          store.pollCycleCount = (store.pollCycleCount || 0) + 1;
          if ((store.pollCycleCount || 0) > POLL_GRACE_CYCLES) {
            store.consecutivePollFailures++;
          }
          if (store.arbDataCache?.markets?.length) {
            store.arbMarkets = store.arbDataCache.markets;
            store.arbPrices = store.arbDataCache.arb_prices || {};
          }
          if (store.consecutivePollFailures >= MAX_ERRORS) {
            stopPollingPermanently();
            return;
          }
          if (store.consecutivePollFailures >= MAX_CONSECUTIVE_POLL_FAILURES) {
            if (store.consecutivePollFailures === MAX_CONSECUTIVE_POLL_FAILURES) addActivity('Could not reach bot. Start it with: python main.py --arb --sniper', '');
            setText('tradeStatusText', 'Connection failed – pausing 10s…');
            schedulePollPause();
          } else if (store.arbDataCache) {
            setText('tradeStatusText', 'Reconnecting…');
          }
          updateWsIndicator();
          scheduleRender();
          return;
        }
        store.consecutivePollFailures = 0;
        store.pollCycleCount = (store.pollCycleCount || 0) + 1;
        if (arb.markets && arb.markets.length) {
          store.arbDataCache = { markets: arb.markets, arb_prices: arb.arb_prices || {} };
        }
        store.status = st;
        store.market = mkt;
        store.positions = pos.positions || [];
        store.orders = ord.orders || [];
        store.config = cfg;
        store.sessionStats = sess;
        store.botState = botState;
        store.feeBps = mkt.fee_bps ?? 100;
        store.livePositions = livePos && Array.isArray(livePos.arb) ? livePos : { arb: [], sniper: [], order_client: pos.positions || [] };
        store.sniperSignals = (sniperSigs && sniperSigs.signals) ? sniperSigs.signals : {};
        store.spotPrices = spotPrices || {};
        store.newsItems = (newsData && Array.isArray(newsData.items)) ? newsData.items : [];
        if (arb.markets && arb.markets.length) {
          store.arbMarkets = arb.markets;
          store.arbPrices = arb.arb_prices || {};
          store.arbThreshold = arb.min_profit_threshold ?? 0.03;
          store.marketByYesToken = {}; store.marketByNoToken = {};
          arb.markets.forEach(m => { store.marketByYesToken[m.yes_token] = m; store.marketByNoToken[m.no_token] = m; });
        }
        const isArbMode = st.arb_mode || store.arbMarkets.length > 0;
        if (isArbMode) {
          setStyle('slugForm', 'display', 'none');
          setStyle('arbModeMsg', 'display', 'block');
          setText('headerSubtitle', 'BTC/ETH/SOL/XRP 15-min Arb');
        } else {
          setStyle('slugForm', 'display', 'flex');
          setStyle('arbModeMsg', 'display', 'none');
          setText('headerSubtitle', '15-min Crypto Up/Down Sniper');
        }
        if (wsTokens.token_ids?.length && !store.wsConnecting && !store.wsReconnectScheduled && (!ws || ws.readyState !== 1)) connectWs();
        if (wsTokens.mode === 'sniper' && wsTokens.token_ids?.length >= 2) { store.sniperUpToken = wsTokens.token_ids[0]; store.sniperDownToken = wsTokens.token_ids[1]; }
        else if (wsTokens.mode === 'arb') { store.sniperUpToken = null; store.sniperDownToken = null; }
        const settlement = st.settlement_data || null;
        const slug = st.slug || '';
        const asset = slug.split('-')[0]?.toUpperCase() || '-';
        const isArbFromStatus = st.arb_mode || store.arbMarkets.length > 0;
        const botRunning = isArbFromStatus || st.ws_connected || (st.slug && st.settlement_data);
        setText('liveBadge', isArbFromStatus ? 'Arb Active' : (st.ws_connected ? 'Live Sniper Active' : 'Sniper inactive'));
        setClass('liveBadge', 'live-badge' + (isArbFromStatus || st.ws_connected ? '' : ' inactive'));
        const bal = st.balance_usd;
        const startBal = st.starting_balance_usd ?? (cfg?.mode?.starting_balance_usd ?? 23404.52);
        const costDeploy = st.cost_deployed_usd;
const balStrPoll = bal != null ? fmtUsd(bal) : (botRunning ? '-' : fmtUsd(startBal || 23404.52));
        setText('balanceVal', balStrPoll);
        setText('balanceDisplay', balStrPoll);
      setText('balanceSub', 'of ' + fmtUsd(startBal || 23404.52));
        setText('costDeployed', fmtUsd(costDeploy));
        // Real-time P&L: equity = balance + unrealized position value; pnl = equity - starting
        const positions = store.positions;
        const bestBidUp = mkt.best_bid_up, bestBidDown = mkt.best_bid_down;
        let unrealizedVal = 0;
        positions.forEach(p => {
          const shares = p.avg_price > 0 ? p.size / p.avg_price : 0;
          const bid = (p.outcome === 'Up' || p.outcome === 'up') ? bestBidUp : bestBidDown;
          if (bid != null && shares > 0) unrealizedVal += shares * bid;
        });
        const equity = bal != null ? bal + unrealizedVal : null;
        const startEquityToday = getStartingEquityToday();
        if (equity != null && startEquityToday == null) setStartingEquityToday(equity);
        const todayStart = startEquityToday ?? equity ?? startBal;
        const pnlToday = (equity != null && todayStart != null) ? equity - todayStart : null;
        const pnlLive = (equity != null && startBal != null && startBal > 0) ? equity - startBal : null;
        const pnl = settlement ? settlement.pnl_usd : (pnlToday != null ? pnlToday : pnlLive);
        const finalBal = settlement ? settlement.final_balance_usd : equity;
        const pairedShares = settlement ? settlement.paired_shares : null;
        setText('pnlVal', fmtUsdSigned(pnl));
        setClass('pnlVal', 'metric-value' + (pnl != null ? (pnl >= 0 ? ' positive' : ' negative') : ''));
        setText('pnlSub', settlement ? 'Paired: ' + (pairedShares || 0).toFixed(2) + ' shares' : (pnlLive != null ? 'Live (balance + positions)' : (costDeploy != null && costDeploy > 0 ? 'Deployed: ' + fmtUsd(costDeploy) : '-')));
        const ss = sess.session_stats || {};
        const buyFills = ss.buy_fills ?? 0;
        const sellFills = ss.sell_fills ?? 0;
        const deployed = ss.total_cost_usd ?? costDeploy ?? 0;
        const pnlBannerEl = $('pnlBanner');
        const pnlBannerSlot = $('pnlBannerSlot');
        if (pnlBannerEl && pnlBannerSlot) {
          const pnlPct = (pnl != null && startBal > 0) ? Math.abs(pnl / startBal * 100) : 0;
          if (pnlPct < 1 && pnl != null) {
            pnlBannerSlot.classList.add('hidden');
          } else if (botRunning || pnl != null || settlement) {
            pnlBannerSlot.classList.remove('hidden');
            const pnlStr = pnl != null ? fmtUsdSigned(pnl) : '';
            setText('pnlBannerText', pnl != null ? (pnl > 0 ? "You're up " + pnlStr : (pnl < 0 ? "You're down " + fmtUsd(Math.abs(pnl)) : "Flat $0.00")) : 'Calculating…');
            setClass('pnlBannerText', 'pnl-main ' + (pnl != null ? (pnl > 0 ? 'positive' : (pnl < 0 ? 'negative' : 'neutral')) : 'neutral'));
            setText('pnlBannerSub', (startBal > 0 && pnl != null) ? ((pnl / startBal * 100) >= 0 ? '+' : '') + (pnl / startBal * 100).toFixed(1) + '% vs starting balance' : '');
            pnlBannerEl.className = 'pnl-banner ' + (pnl != null ? (pnl > 0 ? 'up' : (pnl < 0 ? 'down' : 'neutral')) : 'neutral');
          } else {
            pnlBannerSlot.classList.add('hidden');
          }
        }
        setText('buyFillsCount', buyFills);
        setText('sellFillsCount', sellFills);
        setText('deployedAmount', fmtUsd(deployed));
        const totalTrades = buyFills + sellFills;
        setText('tradesTotalVal', totalTrades);
        setClass('tradesTotalVal', 'trades-total' + (totalTrades > 0 ? ' has-trades' : ''));
        setText('tradesTotalSub', botRunning ? (totalTrades === 0 ? 'No fills yet - watching for opportunities' : 'Live from order client') : 'Bot not connected yet');
        setText('tradesExecutedBuys', buyFills);
        setText('tradesExecutedSells', sellFills);
        setText('recordVal', fmtUsd(finalBal));
        setText('recordSub', settlement ? 'Final balance' : 'Equity (balance + positions)');
        const winRate = sess.win_rate;
        const pnlPct = (pnl != null && startBal != null && startBal > 0) ? (pnl / startBal * 100) : null;
        const winRateStrPoll = winRate != null ? winRate.toFixed(1) + '%' : (pnlPct != null ? (pnlPct >= 0 ? '+' : '') + pnlPct.toFixed(1) + '%' : '-');
        setText('winRateVal', winRateStrPoll);
        setStyleProp('winRateCircle', '--pct', winRate != null ? winRate : (pnlPct != null ? Math.min(100, Math.max(0, 50 + pnlPct)) : 0));
        const tradesToday = sess.trades_today ?? 0;
        const rocValPoll = (pnl != null && startBal != null && startBal > 0) ? ((pnl / startBal) * 100) : null;
        const rocStrPoll = rocValPoll != null ? (rocValPoll >= 0 ? '+' : '') + rocValPoll.toFixed(2) + '%' : '-';
        setText('heroBalanceVal', balStrPoll);
        setText('heroPnlVal', fmtUsdSigned(pnl));
        setClass('heroPnlVal', 'hero-metric-value' + (pnl != null ? (pnl >= 0 ? ' positive' : ' negative') : ''));
        setText('heroWinRateVal', winRateStrPoll);
        setText('heroTradesVal', String(tradesToday));
        setText('heroROCVal', rocStrPoll);
        setClass('heroROCVal', 'hero-metric-value' + (rocValPoll != null ? (rocValPoll >= 0 ? ' positive' : ' negative') : ''));
        const sellTrades = (sess.trades || []).filter(t => t.side === 'sell' && t.pnl != null);
        const avgProfit = sellTrades.length > 0 ? sellTrades.reduce((s, t) => s + (t.pnl || 0), 0) / sellTrades.length : null;
        setText('tradesToday', "· Today: " + tradesToday);
        setText('totalTrades', pairedShares != null ? pairedShares.toFixed(1) + ' paired' : (sellTrades.length > 0 ? sellTrades.length + ' resolved' : (positions.length > 0 ? positions.length + ' positions' : '-')));
        setText('avgProfitPerTrade', avgProfit != null ? 'Avg: ' + fmtUsd(avgProfit) + '/trade' : '-');
        if (st.market_closed) {
          setText('timerPill', 'CLOSED');
          setClass('timerPill', 'pill closed');
        } else if (isArbFromStatus || st.ws_connected) {
          setText('timerPill', 'LIVE');
          setClass('timerPill', 'pill live');
        } else {
          setText('timerPill', 'WAITING');
          setClass('timerPill', 'pill waiting');
        }
        const winEnd = store.arbMarkets.length ? store.arbMarkets.reduce((acc, m) => { const e = m.end_date ? new Date(m.end_date) : null; return !acc || (e && e < acc) ? e : acc; }, null) : null;
        const rem = windowRemaining(winEnd ? winEnd.toISOString?.() : st.window_end_utc);
        setText('timerVal', rem != null ? rem : (botRunning ? '-' : 'Start bot'));
        setText('syncedPill', (st.ws_connected || (isArbFromStatus && store.wsState === 'connected')) ? 'Synchronized' : '-');
        const arbOppPoll = isArbFromStatus ? getBestArbOpportunity() : null;
        if (isArbFromStatus && arbOppPoll) {
          setText('assetName', 'Best: ' + (arbOppPoll.market?.asset || '?'));
          const arbSummaryEl = $('arbSummary');
          if (arbSummaryEl) {
            arbSummaryEl.style.display = 'block';
            arbSummaryEl.className = 'arb-summary' + (arbOppPoll.countAboveThreshold > 0 ? ' positive' : '');
            setText('arbSummaryText', arbOppPoll.countAboveThreshold + ' of ' + arbOppPoll.totalMarkets + ' above ' + ((store.arbThreshold || 0.03) * 100).toFixed(1) + '% threshold');
          }
        } else {
          setText('assetName', isArbFromStatus ? '4 Arb Markets' : (asset + ' Up/Down'));
          const arbSummaryEl = $('arbSummary');
          if (arbSummaryEl) arbSummaryEl.style.display = 'none';
        }
        setText('assetStatus', st.market_closed ? ' Closed' : ((isArbFromStatus || st.ws_connected) ? ' Open' : ''));
        let upAsk = mkt.best_ask_up, downAsk = mkt.best_ask_down;
        const mapping = st.token_mapping || st.token_ids;
        if (mapping && store.tokenAsks[mapping.up] != null) upAsk = store.tokenAsks[mapping.up];
        if (mapping && store.tokenAsks[mapping.down] != null) downAsk = store.tokenAsks[mapping.down];
        if (wsTokens.token_ids && wsTokens.token_ids.length >= 2 && !mapping) {
          if (store.tokenAsks[wsTokens.token_ids[0]] != null) upAsk = store.tokenAsks[wsTokens.token_ids[0]];
          if (store.tokenAsks[wsTokens.token_ids[1]] != null) downAsk = store.tokenAsks[wsTokens.token_ids[1]];
        }
        let cost, spreadVal, edgeVal, saneEdge;
        if (isArbFromStatus && arbOppPoll) {
          cost = arbOppPoll.cost;
          spreadVal = arbOppPoll.spread;
          edgeVal = 1 - cost;
          saneEdge = (edgeVal != null && edgeVal >= -0.5 && edgeVal <= 0.5) ? edgeVal : null;
        } else {
          cost = (upAsk != null && downAsk != null) ? upAsk + downAsk + (store.feeBps || 100) / 10000 : mkt.effective_cost;
          if (cost != null && upAsk != null && downAsk != null && (upAsk + downAsk) > ARB_MAX_COMBINED) cost = null;
          edgeVal = (cost != null) ? 1 - cost : mkt.edge;
          spreadVal = (upAsk != null && downAsk != null) && (upAsk + downAsk) <= ARB_MAX_COMBINED ? 1 - (upAsk + downAsk) : null;
          saneEdge = (edgeVal != null && edgeVal >= -0.5 && edgeVal <= 0.5) ? edgeVal : null;
        }
        if (spreadVal != null && edgeVal != null && edgeVal >= (store.arbThreshold || 0.03)) store.lastOpportunity = new Date().toISOString();
        if (st.market_closed || (cost != null && (cost < 0.5 || cost > 1.5))) cost = null;
        const assetPriceStalePoll = !arbOppPoll && (upAsk != null && downAsk != null) && (upAsk + downAsk) > ARB_MAX_COMBINED;
        const displayCostPoll = cost ?? arbOppPoll?.cost;
        setText('assetPrice', st.market_closed ? '-' : (assetPriceStalePoll ? 'Stale' : (displayCostPoll != null ? fmtUsd(displayCostPoll) : (isArbFromStatus ? 'See heatmap' : '-'))));
        setText('costExplain', st.market_closed ? 'Session complete' : (displayCostPoll != null ? 'Pay ' + fmtUsd(displayCostPoll) + (displayCostPoll < 1 ? ' → Profit ' + ((1 - displayCostPoll) * 100).toFixed(0) + '¢' : ' → Lose ' + ((displayCostPoll - 1) * 100).toFixed(0) + '¢') : (isArbFromStatus && !arbOppPoll ? 'All markets stale' : '-')));
      setText('effectiveCost', cost != null ? fmtUsd(cost) : '-');
        setText('currentSpread', spreadVal != null ? (spreadVal * 100).toFixed(2) + '%' : '-');
        setClass('currentSpread', 'spread-val' + (spreadVal != null && spreadVal >= (store.arbThreshold || 0.03) ? ' positive' : ''));
        const lastOpp = store.lastOpportunity || st.arb_last_opportunity_ts;
        setText('lastOpportunity', lastOpp ? new Date(lastOpp).toLocaleTimeString() : '-');
        setText('edgeDisplay', st.market_closed ? '-' : (saneEdge != null ? (saneEdge >= 0 ? '+' : '') + (saneEdge * 100).toFixed(2) + '%' : (cost != null ? (cost < 1 ? 'Positive' : 'Negative') : '-')));
        const tsEl = $('tradeStatus');
        const tsIcon = $('tradeStatusIcon');
        const tsText = $('tradeStatusText');
        if (tsIcon) tsIcon.textContent = !botRunning ? '▶' : (st.market_closed ? '●' : (saneEdge != null && saneEdge >= 0.00025 ? '✓' : (saneEdge != null && saneEdge >= 0 ? '◐' : '○')));
        let statusMsgPoll = !botRunning ? (isArbFromStatus ? 'Arb bot running' : 'Enter slug above and click Start Bot to begin') : (st.market_closed ? 'Market closed - no new trades' : (saneEdge != null && saneEdge >= 0.00025 ? 'Ready! Bot will buy when orders available' : (saneEdge != null && saneEdge >= 0 ? 'Nearly ready - edge is small, bot may still trade' : (cost != null && cost < 1.5 ? 'Waiting - cost too high (need <$1 to profit). Bot is patient.' : (botRunning ? 'Connecting to market…' : 'Click Start Bot to begin')))));
        if (isArbFromStatus && arbOppPoll && botRunning && !st.market_closed) {
          const threshPct = ((store.arbThreshold || 0.03) * 100).toFixed(1);
          statusMsgPoll = arbOppPoll.spread >= (store.arbThreshold || 0.03) ? 'Yes – ' + (arbOppPoll.market?.asset || '?') + ' has ' + (arbOppPoll.spread * 100).toFixed(2) + '% spread (≥' + threshPct + '%)' : 'No – best ' + (arbOppPoll.market?.asset || '?') + ' at $' + arbOppPoll.cost.toFixed(2) + ', need <$1';
        }
        if (tsText) tsText.textContent = statusMsgPoll;
        if (tsEl) tsEl.className = 'trade-status ' + (!botRunning ? 'waiting' : (st.market_closed ? 'bad' : (saneEdge != null && saneEdge >= 0.00025 ? 'ready' : (saneEdge != null && saneEdge >= 0 ? 'ready' : 'waiting'))));
        if (saneEdge != null && lastEdge !== saneEdge && Math.abs(saneEdge) <= 0.5) { if (lastEdge !== null) addActivity((saneEdge >= 0 ? 'Profit: ' : 'Loss: ') + (saneEdge * 100).toFixed(2) + '%'); lastEdge = saneEdge; }
        if (st.last_tick_time && store.activityLog.length === 0) addActivity('Last tick: ' + st.last_tick_time.slice(11, 19));
        if (settlement && !store.activityLog.some(a => a.msg && a.msg.includes('Session closed'))) {
          const p = settlement.pnl_usd;
          addActivity('Session closed. P&L: ' + fmtUsdSigned(p), p >= 0 ? 'won' : 'lost');
        }
        if (st.market_closed && settlement) showSessionSummaryModal(settlement);
        const sumEl = $('settlementSummary');
        if (sumEl) sumEl.style.display = settlement ? 'block' : 'none';
        if (settlement) {
          setText('settlementPaired', (settlement.paired_shares || 0).toFixed(2));
          setText('settlementCost', fmtUsd(settlement.paired_cost_usd));
          setText('settlementReturn', fmtUsd(settlement.paired_return_usd));
          setText('settlementUnpairedUp', (settlement.up_unpaired_shares || 0).toFixed(2));
          setText('settlementUnpairedDown', (settlement.down_unpaired_shares || 0).toFixed(2));
        }
        const orders = store.orders;
        setHtml('ordersBody', orders.length === 0 ? '<tr><td colspan="4" style="color:var(--text-muted)">No open orders</td></tr>' : orders.map(o => '<tr><td>' + (o.side || 'buy').toUpperCase() + '</td><td>' + o.outcome + '</td><td>' + o.price.toFixed(4) + '</td><td>' + (o.side === 'sell' ? o.size.toFixed(2) + ' sh' : o.size) + '</td></tr>').join(''));

        const pauseBanner = $('pauseBanner');
        const pauseBannerSlot = $('pauseBannerSlot');
        if (pauseBanner && pauseBannerSlot) {
          if (botState && botState.state) {
            pauseBannerSlot.classList.remove('hidden');
            pauseBanner.className = 'pause-banner ' + (botState.state === 'PAUSED' ? 'paused' : 'running');
            setText('botStateText', botState.state);
            setText('pauseReasonText', botState.pause_reason || '');
            setStyle('resumeBtn', 'display', botState.state === 'PAUSED' ? 'inline-block' : 'none');
          } else { pauseBannerSlot.classList.add('hidden'); }
        }

        if (store.arbMarkets.length) {
          setStyle('heatmapSection', 'display', 'block');
          maybeUpdateHeatmap();
        } else { setStyle('heatmapSection', 'display', 'none'); }

        /* Session stats, rolling chart, health, fee tracker, etc. are updated by render() which runs on scheduleRender. */
        scheduleRender();

        /* Activity feed: only render() updates it (eventFeed). Do not overwrite from pollBalance to prevent glitching. */

        updateWsIndicator();
      } catch (e) {
        console.warn('Dashboard poll error:', e);
        store.consecutivePollFailures++;
        if (store.consecutivePollFailures >= MAX_ERRORS) {
          stopPollingPermanently();
          return;
        }
        if (store.consecutivePollFailures >= MAX_CONSECUTIVE_POLL_FAILURES) {
          if (store.consecutivePollFailures === MAX_CONSECUTIVE_POLL_FAILURES) addActivity('Poll error: ' + (e.message || String(e)), '');
          setText('tradeStatusText', 'Error - pausing 10s…');
          schedulePollPause();
        } else if (store.arbDataCache) {
          setText('tradeStatusText', 'Reconnecting…');
        }
      }
    }
    function startPolling() {
      if (store.pollCircuitOpen) return;
      if (pollIntervalId || pollWsIndicatorId) return;
      pollIntervalId = setInterval(pollBalance, BALANCE_POLL_MS);
      pollWsIndicatorId = setInterval(updateWsIndicator, 1000);
      pollBalance();
    }
    const POLL_START_DELAY_MS = 2000;
    function pollKlines() {
      // Independent of circuit: candlestick data comes from /klines (Coinbase/Kraken), not bot state
      Promise.all(CANDLE_ASSETS.map(asset =>
        fetchWithTimeout('/klines/' + asset).then(r => r.ok ? r.json() : {}).catch(() => ({}))
      )).then(results => {
        let changed = false;
        CANDLE_ASSETS.forEach((asset, i) => {
          const k = results[i] || {};
          const candles = k.candles || [];
          const spotPrice = store.spotPrices?.[asset];
          if (candles.length >= 2) {
            const last = candles[candles.length-1]; const prev = candles[candles.length-2];
            const change15m = prev.o > 0 ? ((last.c - prev.o) / prev.o * 100) : null;
            const hash = candles.map(c=>c.c).join(',');
            if (store.klineCache[asset]?.hash !== hash || store.klineCache[asset]?.spot !== spotPrice) {
              store.klineCache[asset] = { candles, spot: spotPrice, change15m, hash };
              changed = true;
            }
          }
        });
        if (changed) scheduleRender();
      });
    }
    function pollOrderbook() {
      if (store.pollCircuitOpen) return;
      const opp = getBestArbOpportunity();
      if (!opp?.market?.yes_token) return;
      fetchWithTimeout('/orderbook-depth/' + encodeURIComponent(opp.market.yes_token)).then(r => r.ok ? r.json() : {}).catch(() => ({})).then(d => {
        if (d.bids && d.asks) {
          store.orderbookData = { ...d, asset: opp.market.asset };
          scheduleRender();
        }
      });
    }
    function pollHealth() {
      if (store.pollCircuitOpen) return;
      if (typeof reportWsHealth === 'function' && store.wsState) {
        reportWsHealth(store.wsState);
      }
      fetchWithTimeout('/health').then(r => r.ok ? r.json() : {}).catch(() => ({})).then(d => {
        store.health = d;
        scheduleRender();
      });
    }
    function initDelayed() {
      connectSSE();
      connectCoinbaseWs();
      fetch('/events-initial').then(r => r.json()).then(d => {
        if (d.events && d.events.length) {
          store.eventFeed = (d.events || []).concat(store.eventFeed).slice(0, 100);
        }
        scheduleRender();
      }).catch(() => scheduleRender());
      startPolling();
      setInterval(() => pollKlines(), KLINE_POLL_MS);
      setInterval(() => pollOrderbook(), ORDERBOOK_POLL_MS);
      setInterval(() => pollHealth(), HEALTH_POLL_MS);
      pollKlines();
      pollOrderbook();
      pollHealth();
    }
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', () => setTimeout(initDelayed, POLL_START_DELAY_MS));
    } else {
      setTimeout(initDelayed, POLL_START_DELAY_MS);
    }
  </script>
</body>
</html>"""


# CSP without unsafe-eval - uses function refs for setTimeout/setInterval, no eval()
_CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "connect-src 'self' ws://localhost:* wss://localhost:* wss://ws-subscriptions-clob.polymarket.com wss://advanced-trade-ws.coinbase.com; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data:;"
)


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    """Dashboard HTML with slug input and live status."""
    return HTMLResponse(
        DASHBOARD_HTML,
        headers={"Content-Security-Policy": _CSP_HEADER},
    )


@app.post("/start")
async def start_bot(body: dict[str, Any]) -> dict[str, Any]:
    """Start the bot with the given slug. Only works in dashboard-only mode."""
    slug_raw = (body.get("slug") or "").strip()
    if not slug_raw:
        raise HTTPException(status_code=400, detail="slug is required")
    from src.engine.router import extract_slug_from_input, validate_slug_allowlist
    slug = extract_slug_from_input(slug_raw)
    if slug is None:
        raise HTTPException(status_code=400, detail=f"Could not extract slug from '{slug_raw}'")
    if not validate_slug_allowlist(slug):
        raise HTTPException(status_code=400, detail=f"Slug '{slug}' not in allowlist (btc/eth/sol/xrp-updown-15m-* only)")
    bot_task = getattr(app.state, "bot_task", None)
    if bot_task is not None and not bot_task.done():
        raise HTTPException(status_code=409, detail="Bot already running")
    from src.engine.runner import run_bot
    import asyncio
    app.state.bot_task = asyncio.create_task(run_bot(slug=slug, start_dashboard=False))
    return {"ok": True, "slug": slug}


@app.on_event("startup")
async def startup() -> None:
    """Initialize app state for dashboard-only mode."""
    if not hasattr(app.state, "bot_task"):
        app.state.bot_task = None


def get_dashboard_port() -> int:
    """Port for dashboard server. Use DASHBOARD_PORT env (default 8000)."""
    import os
    return int(os.getenv("DASHBOARD_PORT", "8000"))


async def start_dashboard() -> None:
    """Run uvicorn server in asyncio. State is shared via get_dashboard_state."""
    port = get_dashboard_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    try:
        await server.serve()
    except (OSError, SystemExit) as e:
        import logging
        logging.getLogger(__name__).error(
            "Dashboard failed to start on port %d: %s. Use DASHBOARD_PORT=8001 in .env or kill the process using port %d.",
            port, e, port,
        )
