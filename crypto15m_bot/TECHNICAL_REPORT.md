# Polymarket 15m Crypto Bot — Technical Report

*Comprehensive technical documentation for onboarding new engineers or AI assistants. Generated from full codebase review.*

---

## 1. Project Overview

### What This Project Does

The **crypto15m_bot** is a trading bot for Polymarket's 15-minute crypto Up/Down prediction markets. It runs two strategies:

1. **Arbitrage (arb)** — Buys both Up and Down tokens when their combined cost is below $1 (guaranteed payoff at settlement). Risk-neutral: paired positions pay $1 per pair regardless of outcome.
2. **Sniper** — Directional: technical signals (RSI, MACD, Bollinger Bands, VWAP, candle bias, volume) predict Up or Down; entries occur within a 15-minute window with direction confirmation.

Both strategies share a single `OrderClient` and paper balance. They run concurrently via `asyncio.gather` when `--arb --sniper` is used.

### Strategy Interaction

- **Arb** polls every 2 seconds (configurable); discovers markets via Gamma API; fetches orderbooks via CLOB REST; executes when spread > threshold.
- **Sniper** polls every 3 seconds; discovers same 15m markets; fetches OHLCV from price sources (Kraken/Binance/CoinGecko); computes signals; enters when confidence, direction confirmation, and slippage checks pass.
- Both write to disk (arb_trades.jsonl, sniper.db) and emit events to the dashboard SSE stream.

### Paper vs Live Trading

- **Paper mode** (default): `LIVE_TRADING` is false. Orders are simulated; fills occur when `price >= best_ask` (buy) or `price <= best_bid` (sell). Balance is tracked in `OrderClient._balance_usd`.
- **Live mode**: `LIVE_TRADING=true` plus API credentials. Order placement is **stubbed** — logs "LIVE mode: order placement not implemented" and returns without calling Polymarket CLOB. No real orders are placed.

### Current Paper Balance and Where It Lives

- **Starting balance**: `23404.52` (from `config/settings.yaml` `mode.starting_balance_usd` or `.env` override; else hardcoded in `order_client.py` line 23).
- **Storage**: `OrderClient._balance_usd` (in-memory). Deducted by `_deduct_on_fill()` on buy; credited by `_add_proceeds()` on sell or `credit_settlement_proceeds()` on resolution.
- **Dashboard**: `/status` returns `balance_usd` from `order_client.get_balance_usd()`. JS `pollBalance()` polls every 2 seconds and updates DOM (`balanceDisplay`, `balanceVal`, etc.).

---

## 2. Directory & File Map

### Root

| File | Description |
|------|-------------|
| `main.py` | CLI entrypoint; Click; loads `.env`; dispatches to arb bot or slug-mode runner |
| `README.md` | Project overview, install, run, allowlist, live mode setup |
| `requirements.txt` | httpx, websockets, pydantic, pyyaml, fastapi, uvicorn, aiofiles, pytest, python-dotenv, click |
| `.env.example` | Template for LIVE_TRADING, API keys, DASHBOARD_PORT, PRICE_SOURCE, ARB/SNIPER env vars |
| `.env` | Local env (not in repo typically) |

### `src/`

| File | Description |
|------|-------------|
| `__init__.py` | Package marker |

### `src/arb/`

| File | Description |
|------|-------------|
| `engine.py` | Arb strategy: market discovery, poll loop, spread check, execution, positions, pause/resume |
| `config.py` | `load_arb_config()` — env-based arb settings |
| `__init__.py` | Package marker |

### `src/sniper/`

| File | Description |
|------|-------------|
| `engine.py` | Sniper strategy: signals, entry, exit, resolution |
| `signals.py` | RSI/MACD/BB/VWAP/ROC/candle/volume scoring; `compute_signals`, `get_signal_score_breakdown`, `direction_confirmation` |
| `indicators.py` | Pure Python: `rsi`, `ema`, `macd`, `roc`, `bollinger_bands`, `vwap`, `vwap_distance`, `last_n_candle_directions` |
| `config.py` | `load_sniper_config()` — env-based sniper settings |
| `__init__.py` | Package marker |

### `src/polymarket/`

| File | Description |
|------|-------------|
| `order_client.py` | Paper/live order abstraction; balance tracking; `place_limit_buy`, `place_limit_sell`, `check_paper_fills` |
| `clob_client.py` | REST orderbook fetch; `fetch_orderbooks`, `best_ask_from_book`, `best_bid_from_book` |
| `gamma_client.py` | Market discovery; `fetch_market_by_slug`, `search_markets_for_arb` |
| `ws_client.py` | WebSocket for orderbook stream; subscribes to token IDs; parses book/price_change/best_bid_ask |
| `models.py` | Pydantic: `GammaMarket`, `TokenBook`, `Order`, `Position`, `AppSettings`, etc. |

### `src/data/`

| File | Description |
|------|-------------|
| `price_client.py` | Unified price: Kraken/Binance/CoinGecko fallback; ticker cache (5s); OHLCV cache |
| `binance_client.py` | Binance spot ticker + klines; `klines_to_ohlcv` |
| `kraken_client.py` | Kraken ticker + OHLC |
| `coingecko_client.py` | CoinGecko ticker + OHLC; rate limiting, 429 backoff |
| `arb_trade_log.py` | Append-only `runs/arb_trades.jsonl`; `append_arb_trade`, `read_arb_trades` |
| `sniper_db.py` | SQLite `runs/sniper.db`; `sniper_signals`, `sniper_trades`; insert/update/query |
| `news_client.py` | RSS + CryptoPanic news aggregation |
| `recorder.py` | Writes `raw.ndjson`, `summary.csv`, `session.json`, `settlement.json` to `runs/<slug>_<ts>/` |
| `replayer.py` | Replay recorded runs |
| `storage.py` | Storage utilities |
| `__init__.py` | Package marker |

### `src/engine/`

| File | Description |
|------|-------------|
| `state.py` | Global `_dashboard_state` dict; `get_dashboard_state`, `set_dashboard_state` |
| `events.py` | Event buffer; `emit_event`, `event_stream` (SSE), `get_events_since` |
| `runner.py` | Slug-mode bot: WS + strategy loop + market refresh; uses both_sides_discount, fee_model, risk |
| `router.py` | `extract_slug_from_input`, `validate_slug_allowlist`, `get_token_mapping`, `load_markets_config` |
| `backtest.py` | Replay and backtest run data |
| `__init__.py` | Package marker |

### `src/ui/`

| File | Description |
|------|-------------|
| `dashboard.py` | FastAPI app; HTML+JS; SSE; all API endpoints; `start_dashboard()` |
| `static/dashboard.css` | Styles for dashboard |
| `__init__.py` | Package marker |

### `src/config/`

| File | Description |
|------|-------------|
| `settings.yaml` | mode, strategy, risk, system, recording |
| `markets.yaml` | allowed_series (btc-updown-15m, etc.), allowed_titles |
| `__init__.py` | Package marker |

### `src/strategy/`

| File | Description |
|------|-------------|
| `fee_model.py` | `effective_cost`, `edge_after_fees` |
| `both_sides_discount.py` | `should_place_paired_orders`, `compute_order_prices`, `should_sell_paired_positions`, etc. |
| `risk.py` | `RiskLimits` — kill switch, exposure, rate limits |
| `__init__.py` | Package marker |

### `runs/`

| Path | Description |
|------|-------------|
| `arb_trades.jsonl` | One JSON object per line; arb buy/sell/resolution events |
| `sniper.db` | SQLite DB for sniper_signals, sniper_trades |
| `<slug>_<timestamp>/` | Per-run: raw.ndjson, summary.csv, session.json, settlement.json (slug mode only) |

### `tests/`

| File | Description |
|------|-------------|
| `test_slug_extraction.py` | Slug extraction from URL/slug |
| `test_tick_rounding.py` | Tick rounding |
| `test_fee_model.py` | Fee model |
| `test_token_mapping.py` | Token mapping |
| `test_allowlist.py` | Allowlist validation |

### Other

| File | Description |
|------|-------------|
| `_temp_dashboard_script.js` | Extracted JS (development artifact) |

---

## 3. Strategy: Arbitrage Engine

**File**: `src/arb/engine.py`

### Full Execution Path

1. **`run_poll_loop`** → `_poll_cycle` every `poll_interval_ms` (default 2000 ms).
2. **`_poll_cycle`**:
   - `_should_refresh_cache()` → if all markets past endDate, `_refresh_market_cache()`.
   - `_check_pause_conditions()`; if paused, return.
   - `_check_resume_conditions()`.
   - `_fetch_orderbooks_for_cache()` → REST orderbooks → `_last_arb_prices`, `_orderbooks`, `order_client.set_orderbooks()`.
   - For each market: `yes_ask + no_ask`; `spread = 1.0 - combined`.
   - Checks: `spread_ok`, `!has_pos`, `exposure_ok`, `afford_ok`.
   - If all pass → `_execute_arb(mkt, yes_ask, no_ask, spread)`.
   - `_prune_resolved_positions()`.

3. **`_execute_arb`**:
   - Re-fetch orderbooks; revalidate spread.
   - `place_limit_buy` YES and NO at `min(0.99, ask + 0.01)`.
   - If both filled → add `ArbPosition` to `open_positions`, append trades, emit ENTRY events.
   - If one leg only → orphan handling: place sell to unwind; set `orphaned_markets`; pause.

### Checks That Block a Trade

| Check | Config Key | Condition |
|-------|------------|-----------|
| Spread threshold | `min_profit_threshold` | `spread > min_profit_threshold` (default 0.01 = 1%) |
| Open position | — | `!_has_open_position(mkt.slug)` |
| Exposure | `max_total_exposure_usdc`, `max_trade_size_usdc` | `_total_exposure() + max_trade_size_usdc*2 <= max_total_exposure_usdc` |
| Afford | — | `order_client.can_afford(max_trade_size_usdc * 2)` |
| Pause conditions | (see below) | If paused, cycle returns early |

### Pause Conditions (Auto-Pause)

| Condition | Config Key | Trigger |
|-----------|------------|---------|
| Orphaned position | — | `orphaned_markets` non-empty |
| Rolling 1h loss | `max_loss_pct` | `sum(realized_losses_1h) >= bankroll * max_loss_pct` (default 5%) |
| Unresolved timeout | `unresolved_timeout_min` | Position unresolved `timeout_min`+ min after endDate (default 20) |
| Consecutive API errors | `max_consecutive_errors` | `>= 3` |
| Total exposure | `max_total_exposure_usdc` | `>= 2500` (default) |

### Current Config Values (from .env.example / config)

- `ARB_MARKETS`: BTC,ETH,SOL,XRP  
- `ARB_POLL_INTERVAL_MS`: 2000  
- `ARB_MIN_PROFIT_THRESHOLD`: 0.01 (1%)  
- `ARB_MAX_TRADE_SIZE_USDC`: 600  
- `ARB_MAX_LOSS_PCT`: 0.05  
- `ARB_MAX_CONSECUTIVE_ERRORS`: 3  
- `ARB_UNRESOLVED_TIMEOUT_MIN`: 20  
- `MAX_TOTAL_EXPOSURE_USDC`: 2500  

### Position Tracking

- **`ArbPosition`** dataclass: `market_slug`, `asset`, `yes_token`, `no_token`, `yes_size`, `no_size`, `yes_price`, `no_price`, `combined_cost`, `status` ("pending_resolution" | "orphaned"), `filled_at`.
- **`ArbState.open_positions`**: dict `slug -> ArbPosition`.

### Resolution (`_prune_resolved_positions`)

- For each position: if `endDate <= now` and status `pending_resolution`:
  - Compute pairs: `min(yes_size/yes_price, no_size/no_price)`.
  - Return USD = pairs × $1.
  - Realized = return - combined_cost.
  - Append to arb_trade_log, emit RESOLVED, `credit_settlement_proceeds(return_usd)`, `clear_positions_for_tokens`, remove from `open_positions`.

### Dashboard Sync

- `_sync_dashboard_state(get_state, set_state)` writes: `arb_paused`, `arb_pause_reason`, `arb_markets`, `arb_prices`, `arb_last_opportunity_ts`, `arb_positions`.
- Called after each poll (if get/set provided) and after fills/resolution.

### Known Gaps

- No explicit lock on `_dashboard_state`; concurrent access from arb + sniper + API.
- Orphan sell uses `books` from `_execute_arb` revalidation fetch; if that fetch structure changes, orphan handling could break.

---

## 4. Strategy: Sniper Engine

**File**: `src/sniper/engine.py`

### Full Execution Path

1. **`run_loop`** → `_poll_cycle` every `poll_interval_sec` (default 3 s).
2. **`_poll_cycle`**:
   - `_discover_markets()`.
   - `_fetch_orderbooks()`.
   - `fetch_ticker_prices()` for spot.
   - For each market: if new window → `_on_window_open` (compute signals, log, insert to DB).
   - Append price ticks for direction confirmation.
   - `_resolve_positions()` for past endDate.
   - `_check_exits()` for early exit / profit lock.
   - For markets without position, before max_entry_minute: `compute_signals` → `_try_entry` for up/down signal.
   - `order_client.check_paper_fills()`.

3. **`_on_window_open`**: `fetch_klines` → `klines_to_ohlcv` → `compute_signals` → insert signals, emit SIGNAL.
4. **`_try_entry`**: Check confidence, minute window, direction_confirmation, slippage; if pass → `place_limit_buy`; on fill, add `SniperPosition`, insert trade, emit ENTRY.

### Signals and Scoring (see §5)

- RSI, MACD histogram, ROC, Bollinger position, VWAP distance, candle bias, volume ratio, Polymarket contrarian.
- `up_signal.confidence` and `down_signal.confidence` (0–100) from raw scores / 90 × 100.

### Entry-Blocking Checks

| Check | Config Key | Threshold |
|-------|------------|-----------|
| Confidence | `min_confidence` | `>= 45` (default) |
| Minute window | — | `minute >= 2` and `minute <= max_entry_minute` (14) |
| Direction confirmation | — | `direction_confirmation(price_ticks, direction)` — needs 3+ ticks, 2+ moves in signal direction. **Bypassed if confidence >= 55** |
| Slippage | `slippage_pct` | `|token_ask - fair_value| / fair_value <= 0.02` (default). **Bypassed if confidence >= 55** |
| Already in position | — | `!_has_position(market.slug, market.asset)` |
| Afford | — | `order_client.can_afford(size)` |

### Position Tracking

- **`SniperPosition`**: `window_id`, `asset`, `direction`, `token_id`, `entry_time`, `entry_minute`, `entry_token_price`, `size_usdc`, `confidence`, `open_price`.
- **`_positions`**: key `f"{window_id}:{asset}"` → `SniperPosition`.

### Early Exit and Profit Lock

- **Early exit floor**: `early_exit_floor` = 0.20. If `best_bid <= 0.20`, place sell; on fill, update DB, emit EXIT, remove position.
- **Profit lock**: `early_profit_lock` = 0.85. If `best_bid >= 0.85`, place sell; on fill, update DB, emit EXIT, remove position.

### Resolution (`_resolve_positions`)

- For positions whose market `endDate` has passed: fetch spot price, determine win (`close > open` for Up, `close <= open` for Down). Exit price 1.0 if win, 0.0 if loss. Credit proceeds if win, update DB, emit RESOLVED, remove from `_positions`.

### Known Gaps

- `direction_confirmation` and slippage bypass at confidence ≥ 55 can allow entries with weak price confirmation.
- Resolution uses `fetch_ticker_price` for close; if it fails, falls back to open_price (may misresolve).
- Sniper shares orderbooks with arb via `order_client.update_orderbooks()`; arb uses `set_orderbooks()` — last writer wins; possible race.

---

## 5. Signal Engine

**File**: `src/sniper/signals.py`

### Indicator Formulas (from `indicators.py`)

- **RSI(14)**: `100 - 100/(1+RS)` where RS = avg_gain/avg_loss over last 14 periods.
- **MACD(12,26,9)**: EMA_fast - EMA_slow = macd_line; signal = EMA(macd_line, 9); histogram = macd_line - signal.
- **ROC(10)**: `(close - close_10_ago) / close_10_ago * 100`.
- **Bollinger Bands(20,2)**: upper = mean + 2*std, lower = mean - 2*std; position = (price - middle)/(upper - lower), clamped [-1,1].
- **VWAP**: `sum((H+L+C)/3 * vol) / sum(vol)`.
- **VWAP distance**: `(close - vwap) / vwap`.
- **Candle bias**: Sum of last 3 candle directions (1=up, -1=down, 0=flat). >=2 → 1; <=-2 → -1; else 0.
- **Volume ratio**: `last_candle_vol / avg(prev_volumes)`.

### Scoring (max raw 90)

| Component | Weight | Logic |
|-----------|--------|-------|
| RSI | 0–15 | Oversold (<30) → Up 15; overbought (>70) → Down 15; 50 band → 8 or 3 |
| MACD | 0–15 | Histogram sign matches direction → 7.5 + |hist|*100, capped 15 |
| ROC | 0–10 | Sign matches direction → 5 + |roc|*0.1, capped 10 |
| BB | 0–15 | Lower band → Up; upper band → Down; scaled by position |
| VWAP | 0–10 | Price below VWAP → Up; above → Down; scaled |
| Candle bias | 0–10 | 2+ of last 3 same direction → 10 |
| Volume | 0–5 | ratio > 1 → (ratio-1)*2.5, capped 5 |
| Polymarket contrarian | 0–10 | Up < 0.45 or Down < 0.45 → scaled |

### Confidence

- `up_conf = min(100, (up_score / 90) * 100)`; same for down.

### `get_signal_score_breakdown()`

Returns dict: `{rsi, macd, roc, bb, vwap, candle, volume, polymarket}` — raw scores per component for logging.

### `direction_confirmation(price_ticks, direction)`

- Requires `len(price_ticks) >= 3`.
- Counts up moves (`price[i] > price[i-1]`) and down moves.
- Up: `ups >= 2` and `ups >= downs`.
- Down: `downs >= 2` and `downs >= ups`.

---

## 6. Order Client

**File**: `src/polymarket/order_client.py`

### Class: `OrderClient`

**Constructor**: `__init__(self, is_live=False, starting_balance_usd=23404.52)`

### Methods

| Method | Signature | Behavior |
|--------|-----------|----------|
| `set_orderbooks` | `(orderbooks: dict[str, TokenBook])` | Replace `_orderbooks` (paper fill simulation) |
| `update_orderbooks` | `(orderbooks)` | Merge into `_orderbooks` |
| `can_afford` | `(cost_usd)` | Paper: `_balance_usd >= cost_usd`; Live: always True |
| `get_balance_usd` | `()` | Returns `_balance_usd` |
| `get_starting_balance_usd` | `()` | Returns `_starting_balance_usd` |
| `get_cost_deployed_usd` | `()` | Returns `_total_cost_usd` |
| `get_session_stats` | `()` | Dict with trades, buys/sells, peak/min balance, etc. |
| `place_limit_buy` | `(token_id, outcome, price, size)` | Paper: fill if `price >= book.best_ask`; deduct `size` (USD) via `_deduct_on_fill` |
| `place_limit_sell` | `(token_id, outcome, price, shares, avg_cost)` | Paper: fill if `price <= book.best_bid`; `_reduce_position_on_sell`; `_add_proceeds` |
| `credit_settlement_proceeds` | `(usd)` | Calls `_add_proceeds` |
| `clear_positions_for_tokens` | `(token_ids)` | Remove `_positions` entries |
| `check_paper_fills` | `()` | Check open buy/sell orders vs orderbook; fill and deduct/credit as needed |
| `cancel_order` | `(order_id)` | Remove from open orders |
| `get_open_orders` | `()` | List open orders |
| `get_positions` | `()` | List positions |
| `compute_paper_settlement_pnl` | `(up_token_id, down_token_id)` | Compute PnL at settlement |

### Balance Field

- **Live balance**: `_balance_usd`. Updated by `_deduct_on_fill`, `_add_proceeds`, `credit_settlement_proceeds`.

### `place_limit_buy` and Balance

- On fill: `_deduct_on_fill(size)` → `_balance_usd -= size`, `_total_cost_usd += size`.

### `credit_settlement_proceeds`

- Calls `_add_proceeds(usd)` → `_balance_usd += usd`, `_total_sell_proceeds_usd += usd`.

### `get_balance_usd()` / `get_cost_deployed_usd()`

- Return `_balance_usd` and `_total_cost_usd` respectively.

### Paper Fills (`check_paper_fills`)

- Calls `check_paper_sell_fills()` for open sells.
- For open buys: if `price >= book.best_ask`, mark filled, `_update_position`, `_deduct_on_fill`.
- For open sells: if `price <= book.best_bid`, mark filled, `_reduce_position_on_sell`, `_add_proceeds`.

### Balance ↔ Dashboard

- `/status` reads `order_client.get_balance_usd()` from dashboard state.
- `order_client` is stored in state by `run_arb_bot` and `run_bot`. If state is not set (e.g. dashboard-only mode), `client` is None and balance shows as null or fallback.

---

## 7. Data Pipeline

**File**: `src/data/price_client.py`

### Source Priority

- **`PRICE_SOURCE`** env: `kraken`, `binance_us`, or `coingecko`. Puts chosen source first.
- Default order: `["kraken", "binance_us", "coingecko"]`.

### Ticker (Spot Price)

- **`fetch_ticker_price(asset)`**: Single asset; uses cache.
- **`fetch_ticker_prices(assets)`**: Batch; uses cache. Cache refreshed by background task every 5 s.
- Ticker cache: 5 s TTL; one task calls Kraken/Binance/CoinGecko; reads always from cache.

### `fetch_klines(asset, interval="15m", limit=100)`

- Cached per `(asset, window_start)` for full 15-min window.
- Tries: Binance US → Kraken → CoinGecko.
- Returns Binance-like `[[open_time, o, h, l, c, vol], ...]`.

### Rate Limiting / Caching

- Ticker: 5 s refresh; cache TTL 5 s.
- OHLCV: cache for 15-min window per asset.
- CoinGecko: 10 s min interval, 60 s backoff on 429; 30 s stale cache.

### Known Issues

- Binance US may be geo-blocked in some regions.
- CoinGecko: strict rate limits; used as fallback only.
- Kraken primary by default; no geo-blocks noted.

---

## 8. Polymarket API Integration

### `src/polymarket/clob_client.py`

- **`fetch_orderbooks(token_ids)`**: POST `https://clob.polymarket.com/books` with `[{"token_id": tid}, ...]`. Returns list of OrderBookSummary dicts.
- **`best_ask_from_book(book)`**: `asks[0]` price; supports dict `{price}` or list `[price]`.
- **`best_bid_from_book(book)`**: `bids[0]` price; same format.

Arb engine indexes by `asset_id` or `assetId`; CLOB response must include one of these per book.

### `src/polymarket/gamma_client.py`

- **`fetch_market_by_slug(slug)`**: GET `https://gamma-api.polymarket.com/markets?slug=...`; caches per slug.
- **`search_markets_for_arb(allowed_assets)`**: For each asset, slug `{prefix}-updown-15m-{window_ts}`; fetches markets; filters active, not closed; parses `clobTokenIds`, outcomes; returns `{conditionId, tokenIds: {yes, no}, question, endDate, slug, ...}`. Cached per 15-min window.

### `src/polymarket/models.py`

- **`GammaMarket`**: id, question, slug, conditionId, outcomes, clobTokenIds, fees, startDate, endDate, etc.
- **`TokenBook`**: token_id, outcome, best_bid, best_ask, spread, last_trade_*, tick_size, bids, asks.
- **`Order`**: order_id, token_id, outcome, side, price, size, filled_size, status, created_at, filled_at.
- **`Position`**: token_id, outcome, size, avg_price.
- **`AppSettings`**: mode, strategy, risk, system, recording.

### Auth

- No L1/L2 auth for REST orderbook or Gamma. Live order placement would require API keys; current code path is stubbed.

### Orderbook Parsing

- CLOB: each book dict has `asks`, `bids`; `_price_from_level` handles dict `{price}` or list `[price]`.
- Gamma: parses `clobTokenIds` JSON; maps outcomes to up/down token IDs.

---

## 9. Dashboard & API

**File**: `src/ui/dashboard.py`

### API Endpoints

| Method | URL | Returns |
|--------|-----|---------|
| GET | `/status` | ws_connected, slug, last_tick_time, window_end_utc, balance_usd, starting_balance_usd, cost_deployed_usd, market_closed, settlement_data, token_mapping, session_start_time, arb_mode, arb_last_opportunity_ts |
| GET | `/debug-balance` | balance, starting, cost_deployed, client_id |
| GET | `/market` | best_bid_up, best_ask_up, best_bid_down, best_ask_down, effective_cost, edge, fee_bps |
| GET | `/positions` | positions list |
| GET | `/orders` | orders list |
| GET | `/config` | settings.yaml contents |
| GET | `/arb-markets` | markets, arb_prices, token_ids, min_profit_threshold |
| GET | `/ws-tokens` | token_ids, mode (arb|sniper) |
| GET | `/session-stats` | session_stats, trades, win_rate, arb/sniper breakdown |
| GET | `/arb-trade-history` | trades from arb_trades.jsonl |
| GET | `/bot-state` | mode, state (RUNNING/PAUSED/WAITING), pause_reason |
| POST | `/resume` | Manual arb resume |
| GET | `/events` | SSE stream |
| GET | `/events-initial` | Events since ID (reconnect) |
| GET | `/sniper-signals` | signals, positions |
| GET | `/spot-prices` | BTC, ETH, SOL, XRP |
| GET | `/live-positions` | arb, sniper, order_client positions |
| GET | `/news` | News items |
| POST | `/start` | Start bot by slug (slug mode) |

### State Sharing

- `get_dashboard_state()` / `set_dashboard_state()` from `src/engine/state.py`.
- Arb and sniper engines call `_sync_dashboard_state(get_dashboard_state, set_dashboard_state)` to write into this dict.
- No lock; potential races when arb and sniper update concurrently.

### SSE Event Stream

- **`/events`**: `StreamingResponse(event_stream(), media_type="text/event-stream")`.
- `event_stream()`: yields `data: {json}\n\n`; sends last 100 on connect; then new events from queue; keepalive every 10 s.

### WebSocket

- **URL**: `wss://ws-subscriptions-clob.polymarket.com/ws/market`.
- **Subscribe**: `{type: "market", assets_ids: token_ids, custom_feature_enabled: true}`.
- **Message types**: book, price_change, best_bid_ask, last_trade_price, tick_size_change.
- Token IDs from `/ws-tokens`: arb mode = 8 tokens (4 markets × 2); sniper mode = 2 tokens.

### Balance Display Path

- `order_client._balance_usd` → `get_balance_usd()` → `/status` → `st.balance_usd` → `pollBalance()` fetches `/status` every 2 s → `setText('balanceDisplay', balStrPoll)` and `balanceVal`, etc.

### Rendering

- Comment in JS: "Activity feed: only render() updates it. Do not overwrite from pollBalance to prevent glitching."
- No explicit CSP; FastAPI default.
- Heatmap updates throttled (1.5 s) with EMA smoothing to reduce flicker.

---

## 10. State Management

**File**: `src/engine/state.py`

### Implementation

- Global dict: `_dashboard_state: dict[str, Any] = {}`.
- `get_dashboard_state()` returns the dict.
- `set_dashboard_state(state)` does `_dashboard_state.update(state)`.

No locks; not thread/async-safe for concurrent writes.

### Keys in State (Populated By)

| Key | Populated By |
|-----|--------------|
| ws_connected | runner, dashboard |
| slug | runner |
| last_tick_time | WS on_message |
| best_bid_up/down, best_ask_up/down | runner strategy loop |
| effective_cost, edge | runner |
| order_client | run_arb_bot, run_bot |
| arb_engine | run_arb_bot |
| arb_paused, arb_pause_reason | ArbEngine._sync_dashboard_state |
| arb_markets, arb_prices, arb_positions, arb_last_opportunity_ts | ArbEngine._sync_dashboard_state |
| sniper_positions, sniper_signals | SniperEngine._sync_dashboard_state |
| token_mapping | runner |
| market | runner |
| session_start_time | run_arb_bot, run_bot |
| settlement_data, settlement_written | runner on market close |
| market_closed | runner |

---

## 11. Event System

**File**: `src/engine/events.py`

### `emit_event(event)`

- Increments `_event_id_counter`, adds `id` and `ts`, appends to `_events` (max 500).
- Puts event into each `_sse_subscribers` queue.

### `event_stream()`

- Creates queue, subscribes, yields last 100 events, then waits for new events with 10 s keepalive.

### `get_events_since(since_id, limit)`

- Returns events with `id > since_id`, up to `limit`.

### Event Types

- `SIGNAL`, `ENTRY`, `EXIT`, `RESOLVED`, `PAUSED`, `MISSED`, `RESUMED`.

### Strategy Tags

- `STRATEGY_ARB`, `STRATEGY_SNIPER`.

---

## 12. Configuration

### `src/arb/config.py`

| Key | Env | Default |
|-----|-----|---------|
| markets | ARB_MARKETS | BTC,ETH,SOL,XRP |
| poll_interval_ms | ARB_POLL_INTERVAL_MS | 2000 |
| min_profit_threshold | ARB_MIN_PROFIT_THRESHOLD | 0.01 |
| auto_reenter | ARB_AUTO_REENTER | true |
| max_trade_size_usdc | ARB_MAX_TRADE_SIZE_USDC | 600 |
| max_loss_pct | ARB_MAX_LOSS_PCT | 0.05 |
| max_consecutive_errors | ARB_MAX_CONSECUTIVE_ERRORS | 3 |
| unresolved_timeout_min | ARB_UNRESOLVED_TIMEOUT_MIN | 20 |
| max_total_exposure_usdc | MAX_TOTAL_EXPOSURE_USDC | 2500 |

### `src/sniper/config.py`

| Key | Env | Default |
|-----|-----|---------|
| enabled | SNIPER_ENABLED | false |
| base_size_usdc | SNIPER_BASE_SIZE_USDC | 65 |
| max_size_usdc | SNIPER_MAX_SIZE_USDC | 280 |
| min_confidence | SNIPER_MIN_CONFIDENCE | 45 |
| slippage_pct | SNIPER_SLIPPAGE_PCT | 0.04 |
| confidence_boost_tier | SNIPER_CONFIDENCE_BOOST_TIER | 75 |
| early_exit_floor | SNIPER_EARLY_EXIT_FLOOR | 0.20 |
| early_profit_lock | SNIPER_EARLY_PROFIT_LOCK | 0.85 |
| max_entry_minute | SNIPER_MAX_ENTRY_MINUTE | 14 |
| poll_interval_sec | SNIPER_POLL_INTERVAL_SEC | 3 |
| markets | ARB_MARKETS | BTC,ETH,SOL,XRP |

### `config/settings.yaml`

```yaml
mode:
  paper_default: true
  starting_balance_usd: 23404.52
strategy:
  min_edge: 0.0001
  min_edge_near: 0.00002
  slippage_bps: 35
  order_size_usd: 35
  rebalance_step_usd: 10
  max_open_orders: 16
  min_seconds_before_close: 4
  opportunistic_edge_multiplier: 0.2
  min_sell_profit_bps: 0
  min_edge_bid: 0.00005
  near_edge_size_ratio: 0.8
risk:
  max_notional_per_market_usd: 750
  max_total_notional_usd: 1500
  max_orders_per_minute: 35
  max_loss_pct: 0.15
  leg_timeout_seconds: 2
system:
  ws_ping_seconds: 10
  ws_reconnect_backoff_seconds: [1, 2, 5, 10, 20]
  market_refresh_seconds: 30
recording:
  enabled: true
  dir: "./runs"
```

### `.env` / `.env.example`

- LIVE_TRADING, POLYMARKET_*, DASHBOARD_PORT, PRICE_SOURCE, ARB_*, SNIPER_*, CRYPTOPANIC_API_KEY.
- `.env.example` contains `CRYPTOPANIC_API_KEY=...` (should not be committed with real key).

### Loading Order

- Arb/Sniper: env vars override defaults.
- Paper balance: `create_order_client` uses `settings.mode.starting_balance_usd` from settings.yaml, else 23404.52.
- Strategy/risk in slug-mode `runner.py`: from settings.yaml via `AppSettings`.

---

## 13. Database & Persistence

### `src/data/arb_trade_log.py`

- Path: `runs/arb_trades.jsonl`.
- Schema: one JSON object per line; fields: side, outcome, price, size, pnl, ts, asset, market_slug, event (arb_fill, resolution, test_arb_fill).
- `append_arb_trade(trade)`, `read_arb_trades(limit)`.

### `src/data/sniper_db.py`

- Path: `runs/sniper.db`.
- Tables: `sniper_signals` (window_id, asset, open_price, rsi, macd_hist, bb_position, vwap_distance, roc, confidence, signal_direction, timestamp); `sniper_trades` (window_id, asset, direction, entry_time, entry_price, exit_time, exit_price, size_usdc, pnl, outcome, entry_token_price, exit_token_price).
- Functions: `init_sniper_db`, `insert_sniper_signal`, `insert_sniper_trade`, `update_sniper_trade_exit`, `get_recent_sniper_trades`, `get_sniper_win_rate`.

### Other Disk Writes

- `runs/<slug>_<ts>/`: raw.ndjson, summary.csv, session.json, settlement.json (slug mode with recording enabled).

### Persistence Across Restarts

- **Persists**: arb_trades.jsonl, sniper.db.
- **Resets**: OrderClient balance, positions, dashboard state, in-memory caches.

---

## 14. Risk Management

**File**: `src/strategy/risk.py` (no `src/risk/limits.py`)

### Limits (defaults in `RiskLimits`)

- `max_notional_per_market_usd`: 2000
- `max_total_notional_usd`: 8000
- `max_orders_per_minute`: 60
- `max_loss_pct`: 0.15
- `starting_balance`: 23404.52

### Kill Switch

- `trigger_kill_switch(reason)`: sets `_kill_switch = True`.
- `can_place_order` returns `(False, reason)` if kill switch active.
- Auto-trigger: `record_fill` checks `abs(min(realized_pnl, 0)) / starting_balance >= max_loss_pct` → trigger.

### Arb Engine

Arb uses its own pause logic (see §3), not `RiskLimits`. Slug-mode runner uses `RiskLimits`.

---

## 15. Entry Points

### `main.py` CLI

| Flag | Effect |
|------|--------|
| `--slug SLUG` | Slug or Polymarket URL; validates allowlist |
| `--arb` | Run arb bot (4 markets: BTC,ETH,SOL,XRP); optional sniper if SNIPER_ENABLED or --sniper |
| `--sniper` | Enable sniper alongside arb |
| `--dashboard` / `--no-dashboard` | Start dashboard (default: yes when slug or arb) |
| `--test-trade` | Place one $10 paper arb (YES+NO) + one $10 paper sniper on BTC at startup |

### Recommended

- **Arb + sniper + dashboard**: `python main.py --arb --sniper`
- **Test pipeline**: `python main.py --arb --sniper --test-trade`
- **Dashboard only**: `python main.py` (no slug); enter slug in UI.
- **Slug mode**: `python main.py --slug btc-updown-15m-1771572600`

### Task Creation

- Arb: `run_arb_bot` → `asyncio.gather(engine.run_poll_loop, sniper_engine.run_loop?, start_dashboard?)`.
- Slug: `run_bot` → `asyncio.gather(ws_client._run_loop, strategy_loop, market_refresh_loop, start_dashboard?)`.

### Startup (Arb Mode)

1. Load `.env`, arb config.
2. Load settings.yaml for OrderClient balance.
3. `create_order_client(settings)`.
4. `ArbEngine(order_client)`, optionally `SniperEngine(order_client)`.
5. `engine._refresh_market_cache()`.
6. If `--test-trade`: `_run_test_trades`.
7. `engine._fetch_orderbooks_for_cache()`.
8. `set_dashboard_state` with arb_state, order_client, engine.
9. `asyncio.gather(poll_loop, sniper_loop?, start_dashboard)`.

---

## 16. Known Issues & Gaps

| File:Line | Problem | Impact | Suggested Fix |
|-----------|---------|--------|----------------|
| `src/engine/state.py` | No lock on `_dashboard_state` | Race when arb + sniper + API update | Add `asyncio.Lock` or `threading.RLock` |
| `order_client.py:23` | Hardcoded default 23404.52 | Overrides config if settings load fails | Rely on create_order_client config path only |
| `.env.example:41` | CRYPTOPANIC_API_KEY present | Key may leak into repos | Use placeholder only |
| `gamma_client.py` | CLOB response indexed by asset_id | If API returns different keys, mapping breaks | Add fallback to request order or explicit mapping |
| `sniper/engine.py:329` | direction_confirmation/slippage bypass at conf≥55 | Weaker confirmation on high-conf entries | Make bypass configurable or remove |
| `sniper/engine.py:373` | Resolution fallback to open_price if fetch fails | Can misresolve win/loss | Log and retry or mark unresolved |
| `sniper/engine.py` | `order_client.update_orderbooks` vs arb `set_orderbooks` | Last writer wins; possible overwrite | Unify update path or merge logic |
| `dashboard.py` | No explicit CSP | XSS if user content rendered | Add CSP headers |
| `main.py` | No `--risk` / kill switch CLI | Cannot trigger kill from CLI | Add `POST /kill` or CLI flag |
| `order_client.py` | Live mode stubbed | No real orders | Implement CLOB order API when ready |

---

## 17. Current State Summary

- **Paper trades**: Yes. Arb and sniper both place paper orders; fills when price crosses best_ask/best_bid.
- **Balance updating**: Yes, via `_deduct_on_fill`, `_add_proceeds`, `credit_settlement_proceeds`; dashboard reads from `/status`.
- **Signals**: Yes. `compute_signals` runs; RSI, MACD, BB, etc. computed; confidence 0–100.
- **Dashboard real-time**: Yes. pollBalance 2 s; SSE events; WebSocket for orderbook (when token IDs available).

**Most important next fix**: Add concurrency control (lock) for `_dashboard_state` to avoid races between arb, sniper, and API.

---

## 18. Quick Reference

### Start

```bash
cd crypto15m_bot
python main.py --arb --sniper
# Or with test trade:
python main.py --arb --sniper --test-trade
```

### Kill

- `Ctrl+C` (KeyboardInterrupt caught in main.py).

### Check If Running

- Dashboard: http://127.0.0.1:8000 (or DASHBOARD_PORT).
- `/status`: returns balance, ws_connected, arb_mode.
- `arb_trades.jsonl` and `sniper.db` grow when trades occur.

### Log Lines to Watch

- `ARB POLL:`, `ARB EXEC PATH:`, `ARB OPPORTUNITY:`, `ARB FILLED:`, `ARB RESOLUTION:`
- `SNIPER WINDOW OPEN:`, `SNIPER ENTRY:`, `SNIPER EARLY EXIT:`, `SNIPER RESOLUTION:`
- `PAPER FILL:`, `Price source:`

### URLs

- Dashboard: http://127.0.0.1:8000
- Debug balance: http://127.0.0.1:8000/debug-balance
- Live positions: http://127.0.0.1:8000/live-positions
- Status: http://127.0.0.1:8000/status

### Important File Locations

- Arb engine: `src/arb/engine.py`
- Sniper engine: `src/sniper/engine.py`
- Order client: `src/polymarket/order_client.py`
- Dashboard: `src/ui/dashboard.py`
- State: `src/engine/state.py`
- Config: `src/config/settings.yaml`, `src/arb/config.py`, `src/sniper/config.py`
- Arb log: `runs/arb_trades.jsonl`
- Sniper DB: `runs/sniper.db`
