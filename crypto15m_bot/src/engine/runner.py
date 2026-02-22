"""Live run loop: asyncio.gather for WS, strategy, recorder, dashboard."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from src.data.recorder import Recorder
from src.engine.router import get_token_mapping, validate_slug_allowlist
from src.polymarket.gamma_client import fetch_market_by_slug
from src.polymarket.models import AppSettings, GammaMarket
from src.polymarket.order_client import OrderClient, create_order_client
from src.polymarket.ws_client import WSClient
from src.strategy.both_sides_discount import (
    compute_bid_prices,
    compute_order_prices,
    compute_sell_prices,
    should_place_paired_orders,
    should_place_resting_bids,
    should_sell_paired_positions,
)
from src.strategy.fee_model import effective_cost, edge_after_fees
from src.engine.state import get_dashboard_state, set_dashboard_state
from src.strategy.risk import RiskLimits

logger = logging.getLogger(__name__)


def _parse_end_date(end_date_str: str | None) -> datetime | None:
    """Parse ISO endDate to UTC datetime."""
    if not end_date_str:
        return None
    try:
        dt = datetime.fromisoformat(end_date_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, TypeError):
        return None


def _seconds_until_end(end_date_str: str | None) -> float | None:
    """Seconds until endDate. Negative if past."""
    end = _parse_end_date(end_date_str)
    if end is None:
        return None
    now = datetime.now(timezone.utc)
    return (end - now).total_seconds()


INITIAL_STATE = {
    "ws_connected": False,
    "slug": "",
    "last_tick_time": None,
    "best_bid_up": None,
    "best_ask_up": None,
    "best_bid_down": None,
    "best_ask_down": None,
    "effective_cost": None,
    "edge": None,
    "order_client": None,
    "risk_limits": None,
    "market_closed": False,
    "settlement_written": False,
}


def _load_settings() -> AppSettings:
    """Load settings.yaml."""
    config_path = Path(__file__).resolve().parent.parent / "config" / "settings.yaml"
    with open(config_path) as f:
        data = yaml.safe_load(f)
    return AppSettings.model_validate(data)


def _get_run_dir(slug: str) -> Path:
    """Run directory: ./runs/<slug>_<ISO8601>/"""
    base = Path("./runs")
    ts = datetime.utcnow().strftime("%Y-%m-%dT%H-%M-%S")
    return base / f"{slug}_{ts}"


async def run_bot(slug: str, start_dashboard: bool = True) -> None:
    """Main bot entry: fetch market, connect WS, run strategy loop."""
    if not validate_slug_allowlist(slug):
        raise ValueError(f"Invalid slug: {slug}")

    settings = _load_settings()
    run_dir = _get_run_dir(slug)
    if settings.recording.enabled:
        run_dir.mkdir(parents=True, exist_ok=True)

    market = await fetch_market_by_slug(slug)
    mapping = get_token_mapping(market)
    token_ids = [mapping["up"], mapping["down"]]

    recorder: Recorder | None = None
    if settings.recording.enabled:
        recorder = Recorder(run_dir)
        await recorder.write_session(
            slug=slug,
            market_id=market.id,
            condition_id=market.conditionId,
            token_ids=mapping,
            config_snapshot=settings.model_dump(),
        )

    order_client = create_order_client(settings)
    risk = RiskLimits(
        max_notional_per_market_usd=settings.risk.max_notional_per_market_usd,
        max_total_notional_usd=settings.risk.max_total_notional_usd,
        max_orders_per_minute=settings.risk.max_orders_per_minute,
        max_loss_pct=settings.risk.max_loss_pct,
        starting_balance=order_client.get_starting_balance_usd(),
    )
    # Mutable container for market (updated by periodic refresh)
    market_ref: dict[str, Any] = {"market": market}

    state = {
        **INITIAL_STATE,
        "order_client": order_client,
        "risk_limits": risk,
        "slug": slug,
        "window_end_utc": market.endDate,
        "token_ids": token_ids,
        "token_mapping": mapping,
        "market": market,
        "session_start_time": datetime.utcnow().isoformat(),
    }
    set_dashboard_state(state)

    def on_ws_message(msg: dict[str, Any]) -> None:
        s = get_dashboard_state()
        now_iso = datetime.now(timezone.utc).isoformat()
        s["last_tick_time"] = now_iso
        s["ws_last_message_ts"] = now_iso
        s["ws_state"] = "connected"
        if recorder:
            asyncio.create_task(recorder.write_raw(msg))
        msg_type = msg.get("event_type") or msg.get("type") or ""
        asset_id = msg.get("asset_id") or msg.get("assetId") or ""
        if recorder and msg_type in ("book", "price_change", "best_bid_ask", "last_trade_price"):
            best_bid = msg.get("best_bid")
            best_ask = msg.get("best_ask")
            if msg_type == "book":
                bids, asks = msg.get("bids", []), msg.get("asks", [])
                if bids:
                    level = WSClient._level_price_size(bids[0])
                    if level is not None:
                        best_bid = level[0]
                if asks:
                    level = WSClient._level_price_size(asks[0])
                    if level is not None:
                        best_ask = level[0]
            elif msg_type == "price_change":
                price = float(msg.get("price", 0))
                if msg.get("side", "").lower() == "buy":
                    best_bid = price
                else:
                    best_ask = price
            asyncio.create_task(
                recorder.write_summary_row(
                    event_type=msg_type,
                    asset_id=asset_id,
                    best_bid=best_bid,
                    best_ask=best_ask,
                    last_trade_price=msg.get("price"),
                    last_trade_side=msg.get("side"),
                )
            )

    ws_client = WSClient(
        token_ids=token_ids,
        on_message=on_ws_message,
        ping_interval_seconds=settings.system.ws_ping_seconds,
        reconnect_backoff=settings.system.ws_reconnect_backoff_seconds,
    )
    ws_client.set_outcomes(mapping["up"], mapping["down"])
    order_client.set_orderbooks(ws_client.orderbooks)

    async def market_refresh_loop() -> None:
        """Periodically re-fetch market metadata for acceptingOrders."""
        refresh_sec = getattr(
            settings.system, "market_refresh_seconds", 30
        )
        while True:
            await asyncio.sleep(refresh_sec)
            try:
                m = await fetch_market_by_slug(slug)
                market_ref["market"] = m
                if not m.acceptingOrders:
                    logger.info("Market no longer accepting orders (refresh)")
            except Exception as e:
                logger.warning("Market refresh failed: %s", e)

    async def strategy_loop() -> None:
        """React to orderbook updates: check edge, place paired orders."""
        min_sec_before_close = getattr(
            settings.strategy, "min_seconds_before_close", 90
        )
        edge_mult = getattr(
            settings.strategy, "opportunistic_edge_multiplier", 1.0
        )
        effective_min_edge = settings.strategy.min_edge * edge_mult
        paired_notional = settings.strategy.order_size_usd * 2
        last_resting_bid = [0.0]  # Mutable for closure

        while True:
            await asyncio.sleep(0.1)
            mkt = market_ref["market"]
            s = get_dashboard_state()

            # Time-based stop: check if past endDate
            sec_remaining = _seconds_until_end(mkt.endDate)
            if sec_remaining is not None and sec_remaining <= 0:
                s["market_closed"] = True
                # Release risk exposure when market resolves (paper + live)
                market_exp = risk.status().get("market_exposure", {}).get(mkt.id, 0)
                if market_exp > 0:
                    risk.release_exposure(mkt.id, market_exp)
                if not s.get("settlement_written") and recorder and not order_client.is_live:
                    pnl_data = order_client.compute_paper_settlement_pnl(
                        mapping["up"], mapping["down"]
                    )
                    pnl_data["starting_balance_usd"] = order_client.get_starting_balance_usd()
                    pnl_data["session_stats"] = order_client.get_session_stats()
                    pnl_data["positions_at_close"] = [
                        {"outcome": p.outcome, "size": p.size, "avg_price": p.avg_price}
                        for p in await order_client.get_positions()
                    ]
                    s["settlement_data"] = pnl_data
                    await recorder.write_settlement(pnl_data)
                    s["settlement_written"] = True
                    logger.info(
                        "Market closed. Paper PnL: %.2f USD, final balance: %.2f",
                        pnl_data["pnl_usd"],
                        pnl_data["final_balance_usd"],
                    )
                order_client.check_paper_fills()
                continue  # Cease new orders, keep loop alive for dashboard

            books = ws_client.orderbooks
            up_book = books.get(mapping["up"])
            down_book = books.get(mapping["down"])

            best_ask_up = up_book.best_ask if up_book else None
            best_ask_down = down_book.best_ask if down_book else None
            best_bid_up = up_book.best_bid if up_book else None
            best_bid_down = down_book.best_bid if down_book else None

            s["best_bid_up"] = best_bid_up
            s["best_ask_up"] = best_ask_up
            s["best_bid_down"] = best_bid_down
            s["best_ask_down"] = best_ask_down

            # --- SELL: Take profit when we can sell paired positions above cost ---
            positions_list = await order_client.get_positions()
            open_orders_list = await order_client.get_open_orders()
            has_open_sells = any(o.side == "sell" for o in open_orders_list)

            up_pos = next((p for p in positions_list if p.token_id == mapping["up"]), None)
            down_pos = next((p for p in positions_list if p.token_id == mapping["down"]), None)

            if (
                not has_open_sells
                and up_pos
                and down_pos
                and up_pos.size > 0
                and down_pos.size > 0
                and best_bid_up is not None
                and best_bid_down is not None
            ):
                up_shares = up_pos.size / up_pos.avg_price if up_pos.avg_price > 0 else 0
                down_shares = down_pos.size / down_pos.avg_price if down_pos.avg_price > 0 else 0
                paired_shares = min(up_shares, down_shares)

                if paired_shares >= 1.0:  # Min 1 share to sell
                    min_profit_bps = getattr(
                        settings.strategy, "min_sell_profit_bps", 5
                    )
                    should_sell, profit_pct = should_sell_paired_positions(
                        best_bid_up,
                        best_bid_down,
                        up_pos.avg_price,
                        down_pos.avg_price,
                        mkt.fee_bps,
                        float(min_profit_bps),
                    )
                    if should_sell:
                        # Cap sell size to one chunk (order_size worth of shares)
                        size_per_leg = settings.strategy.order_size_usd
                        shares_up_chunk = size_per_leg / up_pos.avg_price if up_pos.avg_price > 0 else 0
                        shares_down_chunk = size_per_leg / down_pos.avg_price if down_pos.avg_price > 0 else 0
                        shares_to_sell = min(paired_shares, shares_up_chunk, shares_down_chunk)

                        if shares_to_sell >= 0.1:  # Min 0.1 shares
                            tick = mkt.orderPriceMinTickSize
                            price_sell_up, price_sell_down = compute_sell_prices(
                                best_bid_up, best_bid_down, tick, settings.strategy.slippage_bps
                            )
                            order_up = await order_client.place_limit_sell(
                                mapping["up"], "Up", price_sell_up, shares_to_sell, up_pos.avg_price
                            )
                            order_down = await order_client.place_limit_sell(
                                mapping["down"], "Down", price_sell_down, shares_to_sell, down_pos.avg_price
                            )
                            if order_up is not None or order_down is not None:
                                logger.info(
                                    "Placed paired SELLS: Up @ %.4f, Down @ %.4f (~%.4f profit/pair)",
                                    price_sell_up, price_sell_down, profit_pct,
                                )

            if best_ask_up is not None and best_ask_down is not None:
                cost = effective_cost(best_ask_up, best_ask_down, mkt.fee_bps)
                edge = edge_after_fees(best_ask_up, best_ask_down, mkt.fee_bps)
                s["effective_cost"] = cost
                s["edge"] = edge

                # Opportunistic: don't place in last N seconds
                if sec_remaining is not None and sec_remaining < min_sec_before_close:
                    order_client.check_paper_fills()
                    continue

                open_orders = await order_client.get_open_orders()
                open_buy_count = sum(1 for o in open_orders if o.side == "buy")
                has_capacity = len(open_orders) < settings.strategy.max_open_orders

                # Strategy 1: LIFT ASK — buy at best ask when edge is good (aggressive)
                should_place, edge_val = should_place_paired_orders(
                    best_ask_up,
                    best_ask_down,
                    mkt.fee_bps,
                    effective_min_edge,
                    mkt.acceptingOrders,
                )

                # Also consider "near edge" — trade with smaller size when edge is tiny but positive
                min_edge_near = getattr(settings.strategy, "min_edge_near", 0.0001)
                should_place_near = (
                    edge_val >= min_edge_near and edge_val < effective_min_edge and mkt.acceptingOrders
                )
                should_place = should_place or should_place_near

                allowed, risk_reason = risk.can_place_order(mkt.id, paired_notional)
                if should_place and has_capacity and allowed:
                    if order_client.can_afford(paired_notional):
                        tick = mkt.orderPriceMinTickSize
                        price_up, price_down = compute_order_prices(
                            best_ask_up, best_ask_down, tick, settings.strategy.slippage_bps
                        )
                        size = settings.strategy.order_size_usd
                        # Near-edge: use smaller size when edge is below main threshold
                        near_ratio = getattr(settings.strategy, "near_edge_size_ratio", 0.5)
                        if should_place_near and near_ratio < 1:
                            size = max(5, size * near_ratio)
                        await order_client.place_limit_buy(
                            mapping["up"], "Up", price_up, size
                        )
                        await order_client.place_limit_buy(
                            mapping["down"], "Down", price_down, size
                        )
                        risk.record_fill(mkt.id, size * 2)
                        logger.info(
                            "LIFT ASK: Up @ %.4f, Down @ %.4f, edge=%.4f (balance: %.2f)",
                            price_up, price_down, edge_val, order_client.get_balance_usd(),
                        )

                # Strategy 2: RESTING BIDS — place bids when edge at bid is positive (patient)
                now_ts = time.monotonic()
                if (
                    not should_place
                    and best_bid_up is not None and best_bid_down is not None
                    and has_capacity and open_buy_count < 4
                    and (now_ts - last_resting_bid[0]) >= 20.0
                ):
                    min_edge_bid = getattr(settings.strategy, "min_edge_bid", 0.0002)
                    should_bid, bid_edge = should_place_resting_bids(
                        best_bid_up, best_bid_down, mkt.fee_bps, min_edge_bid
                    )
                    bid_allowed, _ = risk.can_place_order(mkt.id, paired_notional)
                    if should_bid and mkt.acceptingOrders and bid_allowed:
                        if order_client.can_afford(paired_notional):
                            tick = mkt.orderPriceMinTickSize
                            bid_up, bid_down = compute_bid_prices(best_bid_up, best_bid_down, tick)
                            size = settings.strategy.order_size_usd * 0.5  # Smaller for passive
                            await order_client.place_limit_buy(mapping["up"], "Up", bid_up, size)
                            await order_client.place_limit_buy(mapping["down"], "Down", bid_down, size)
                            risk.record_fill(mkt.id, size * 2)
                            last_resting_bid[0] = now_ts
                            logger.info(
                                "RESTING BID: Up @ %.4f, Down @ %.4f, bid_edge=%.4f",
                                bid_up, bid_down, bid_edge,
                            )

            order_client.check_paper_fills()

    get_dashboard_state()["ws_connected"] = True

    ws_client._running = True
    tasks = [
        asyncio.create_task(ws_client._run_loop()),
        asyncio.create_task(strategy_loop()),
        asyncio.create_task(market_refresh_loop()),
    ]
    if start_dashboard:
        from src.ui.dashboard import start_dashboard
        tasks.append(asyncio.create_task(start_dashboard()))

    try:
        await asyncio.gather(*tasks)
    finally:
        await ws_client.stop()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
