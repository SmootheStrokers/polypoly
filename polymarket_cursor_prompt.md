# CURSOR TASK: Build a Polymarket Bot — 15 Min Crypto Up/Down Markets

## TARGET MARKETS
- Bitcoin Up or Down - 15 min
- Ethereum Up or Down - 15 min
- Solana Up or Down - 15 min
- XRP Up or Down - 15 Minutes

---

## ENVIRONMENT SETUP (DO THIS FIRST)

Use **Python 3.11+**. Create `requirements.txt` first and install all dependencies before writing any implementation code.

Required packages:
```
httpx>=0.27.0
websockets>=12.0
pydantic>=2.0
pyyaml>=6.0
fastapi>=0.110.0
uvicorn>=0.29.0
aiofiles>=23.0
pytest>=8.0
python-dotenv>=1.0
click>=8.1
```

---

## PRIMARY GOAL

Implement a production-ready, fast-to-run system that:
1. Accepts a single input "event slug" (example: `btc-updown-15m-1771570800`).
2. Pulls ALL relevant market data for that slug instantly (market metadata + token ids + real-time orderbook/ticks/trades).
3. Streams real-time data via Polymarket WebSocket and records everything to disk.
4. Runs a fee-aware, risk-neutral "both sides discount" strategy (extensible later).
5. Supports **PAPER mode by default** and **LIVE mode only when explicitly enabled**.

> **IMPORTANT REALITY CHECK:** You cannot "win each bet" deterministically. Build a bot that makes careful, fee-aware, risk-controlled decisions and focuses on capturing small edges with auditability and backtesting.

---

## HARD CONSTRAINTS (NON-NEGOTIABLE)

- **Allowlist-only:** the bot MUST refuse to run on any slug that is not one of:
  - `btc-updown-15m-*`
  - `eth-updown-15m-*`
  - `sol-updown-15m-*`
  - `xrp-updown-15m-*`
- Do not subscribe/trade any other market. If the slug doesn't match allowlist, exit with a nonzero error code immediately.
- Default to **PAPER trading**. LIVE trading requires env var `LIVE_TRADING=true` plus required credentials.
- **Deterministic logging:** every decision, computed edge, and order action is logged and replayable.

---

## ASYNC ARCHITECTURE

All core components (ws_client, strategy engine, recorder, dashboard) must run as **asyncio Tasks within a single event loop**. Use `asyncio.gather()` in `runner.py`. **Do NOT use threading.**

---

## CLI

Use **`click`** for the CLI in `main.py`. Entry point:

```bash
python main.py --slug btc-updown-15m-1771570800
```

---

## AUTHENTICATION NOTE

> ⚠️ The Gamma API (`gamma-api.polymarket.com`) and the CLOB WebSocket do **NOT** require authentication for market data. Do **not** add API key headers to these calls. Auth is only needed for order placement in LIVE mode.

---

## ENDPOINTS YOU MUST USE

### A) Market discovery / metadata (Gamma API)

Fetch by slug:
```
https://gamma-api.polymarket.com/markets?slug=<SLUG>
```

Extract at minimum:
- `id`, `question`, `slug`
- `conditionId`
- `outcomes` (Up/Down)
- `clobTokenIds` (2 tokens: Up + Down)
- `makerBaseFee`, `takerBaseFee` (bps)
- `orderPriceMinTickSize`, `orderMinSize`
- `feesEnabled` / `feeType` if present
- `startDate`/`endDate` (for timing logic)

### B) Real-time market orderbook WebSocket (CLOB subscriptions)

> ⚠️ Use the **`websockets`** library (not `websocket-client`). The PING keepalive must send the literal string `"PING"` as a **text frame**, not a WebSocket protocol ping.

Connect:
```
wss://ws-subscriptions-clob.polymarket.com/ws/market
```

Subscribe message:
```json
{
  "type": "market",
  "assets_ids": ["TOKEN_ID_UP", "TOKEN_ID_DOWN"],
  "custom_feature_enabled": true
}
```

Handle events:
- `book` (full snapshot)
- `price_change` (incremental updates)
- `last_trade_price` (trade prints)
- `tick_size_change` (MUST update tick size immediately)
- `best_bid_ask` (top-of-book updates, requires `custom_feature_enabled`)

Support dynamic subscribe/unsubscribe WITHOUT reconnect:
```json
{ "assets_ids": ["NEW_TOKEN_ID"], "operation": "subscribe" }
{ "assets_ids": ["OLD_TOKEN_ID"], "operation": "unsubscribe" }
```

Keepalive: send `"PING"` on an interval (e.g., every 10 seconds) and handle `"PONG"`.

---

## PROJECT STRUCTURE (IMPLEMENT EXACTLY)

```
/crypto15m_bot
  /src
    /config
      markets.yaml
      settings.yaml
    /polymarket
      gamma_client.py         # REST discovery: markets/events via Gamma API
      ws_client.py            # websocket connect/subscribe, message parsing, reconnect logic
      order_client.py         # paper/live abstraction (paper must work without keys)
      models.py               # typed models (pydantic)
    /data
      recorder.py             # raw event recorder: csv + optional sqlite
      replayer.py             # offline replay into strategy engine
      storage.py              # sqlite optional
    /strategy
      fee_model.py            # fee computation
      both_sides_discount.py  # strategy logic (risk-neutral pair discount)
      risk.py                 # caps + kill switch + exposure checks
    /engine
      router.py               # allowlist validation, slug->token mapping, subscription orchestration
      runner.py               # live run loop (asyncio.gather)
      backtest.py             # offline replay runner
    /ui
      dashboard.py            # FastAPI local dashboard (JSON endpoints only)
  /tests
    test_allowlist.py
    test_fee_model.py
    test_tick_rounding.py
    test_token_mapping.py
  main.py
  requirements.txt
  README.md
  .env.example
```

> ⚠️ **Implement ALL files listed above.** Do not stub any file with a bare `pass`. Every module must define all classes and function signatures with full type hints. If a module is not yet fully implemented, add docstrings explaining intent but still define all interfaces.

---

## CONFIG FILES

### `markets.yaml`
```yaml
allowed_series:
  - btc-updown-15m
  - eth-updown-15m
  - sol-updown-15m
  - xrp-updown-15m
allowed_titles:
  - "Bitcoin Up or Down - 15 min"
  - "Ethereum Up or Down - 15 min"
  - "Solana Up or Down - 15 min"
  - "XRP Up or Down - 15 Minutes"
```

### `settings.yaml`
```yaml
mode:
  paper_default: true
strategy:
  min_edge: 0.002          # 0.2% edge threshold AFTER fees (start conservative)
  slippage_bps: 5          # how aggressive to be vs best ask
  order_size_usd: 25       # paper size; live can change
  rebalance_step_usd: 10
  max_open_orders: 10
risk:
  max_notional_per_market_usd: 500
  max_total_notional_usd: 1000
  max_orders_per_minute: 20
  leg_timeout_seconds: 2   # if one leg fills and other doesn't, hedge/cancel policy triggers
system:
  ws_ping_seconds: 10
  ws_reconnect_backoff_seconds: [1, 2, 5, 10, 20]
recording:
  enabled: true
  dir: "./runs"
```

---

## CORE WORKFLOW (MUST IMPLEMENT)

### 1) CLI entrypoint
- `python main.py --slug btc-updown-15m-1771570800`
- Validates slug against allowlist. If invalid → exit nonzero immediately. Do not connect to WebSocket.

### 2) Fetch market metadata from Gamma API
- Extract `clobTokenIds` (Up/Down), fees, tick size, min order size.
- Determine which token corresponds to "Up" vs "Down" reliably using `outcomes` field order.
- If ambiguous, fail fast with a clear error.

### 3) Start WebSocket client
- Subscribe to both token ids.
- Maintain in-memory orderbook state for each token: `best_bid`, `best_ask`, `spread`, `last_trade_price`, `last_trade_side`, `last_trade_size`, full depth (top N levels optional).

### 4) Start Recorder
- Persist ALL raw WS messages to `raw.ndjson` for perfect replay.
- Write a structured CSV summary (`best_bid`/`best_ask`/`last_trade`) for easier analysis.
- Write `session.json` with metadata (slug, market id, token ids, start time, config snapshot).
- **Run directory format:** `./runs/<slug>_<ISO8601_timestamp>/` e.g. `./runs/btc-updown-15m-1771570800_2024-01-15T10-30-00/`

### 5) Strategy Engine — fee-aware "both sides discount"

Continuously compute on every `best_bid_ask` / `price_change` / `last_trade_price` update:

```python
best_ask_up = top-of-book ask for Up token
best_ask_down = top-of-book ask for Down token
fee_bps = makerBaseFee + takerBaseFee
estimated_fee = fee_bps / 10000.0
effective_cost = best_ask_up + best_ask_down + estimated_fee
edge = 1.0 - effective_cost
```

**Signal:** If `edge >= min_edge` AND both asks are present AND market `acceptingOrders=true` → place paired orders (balanced sizes) as LIMIT orders near best ask (apply `slippage_bps` and tick size rounding).

**Execution policy:**
- Place both legs as close together as possible.
- Track per-leg fill status (even in paper mode, simulate fills based on price movement).
- If one leg fills and the other doesn't within `leg_timeout_seconds`: cancel remaining, optionally hedge with a more aggressive price, or reduce exposure.

**Rebalance policy:**
- If edge persists after initial fill, increment position in `rebalance_step_usd` chunks.

### 6) Paper trading mode (MUST BE COMPLETE)

Paper fill logic:
- A limit buy at `price` is **filled immediately** if `price >= current best_ask` at placement time.
- Otherwise it enters `open_orders` and is checked on every subsequent orderbook update.
- Treat each order as **all-or-nothing** (no partial fills needed).

Simulate:
- Order placement (timestamp, intended price/size)
- Open orders, cancellations, position tracking
- Realized/unrealized PnL estimates
- Log every simulated action identically to live mode.

### 7) Live trading mode (stub, gated behind feature flag)

`order_client.py` interface must support:
```python
async def place_limit_buy(token_id: str, price: float, size: float) -> Order: ...
async def cancel_order(order_id: str) -> bool: ...
async def get_open_orders() -> list[Order]: ...
async def get_positions() -> list[Position]: ...
```

LIVE mode must be disabled unless `LIVE_TRADING=true` and required credentials are present. Architecture must support clean live/paper switching.

### 8) Backtesting/replay

```bash
python src/engine/backtest.py --run_dir ./runs/<timestamped_run>
```

- Reads `raw.ndjson`, replays events in timestamp order into the **same strategy engine** (no special-case logic).
- Outputs:
  - `trades.csv` (orders + fills)
  - `metrics.json` (fill rate, avg edge, fee drag, max exposure, pnl estimate)

### 9) Dashboard (minimal, JSON-only, no frontend build step)

> ⚠️ Dashboard must use **FastAPI** with a **single `dashboard.py` file**. Do **not** use React, Jinja2 templates, or any frontend build step. **JSON endpoints only.**

Required endpoints:
- `GET /status` — ws connected, slug, last tick time
- `GET /market` — best bid/ask for Up/Down, effective_cost, edge
- `GET /positions` — current position sizes and exposure
- `GET /orders` — open orders
- `GET /config` — current settings

---

## PERFORMANCE REQUIREMENTS

- Start-to-stream time under 2 seconds after `--slug` (Gamma fetch + WS connect + subscribe).
- Strategy loop runs on every `best_bid_ask` / `price_change` / `last_trade_price` update.
- Use `asyncio` for WebSocket + strategy loop.

---

## QUALITY REQUIREMENTS

- Typed Python 3.11+, clean modules, no spaghetti.
- Pydantic models for all API payloads and internal data models.

### Unit tests (`/tests/`) — all must pass with `pytest`

- `test_allowlist.py` — slug allowlist validation (valid + invalid slugs)
- `test_token_mapping.py` — slug→token mapping correctness (Up/Down assignment)
- `test_fee_model.py` — edge calculation with known fee inputs
- `test_tick_rounding.py` — tick size rounding (critical for order placement)

---

## README MUST INCLUDE

1. Install steps
2. How to run paper mode on a slug
3. Where recordings go (run directory format)
4. How to replay/backtest a run
5. How to start the dashboard
6. How to enable LIVE mode

---

## `.env.example`

```env
# Set to true to enable live order placement (default: false = paper mode)
LIVE_TRADING=false

# Required for LIVE mode only
POLYMARKET_API_KEY=
POLYMARKET_API_SECRET=
POLYMARKET_API_PASSPHRASE=
POLYMARKET_WALLET_ADDRESS=
```

---

## IMPLEMENTATION ORDER (DO THIS IN ORDER)

1. Scaffold repo + configs + CLI (`click`) + allowlist validation.
2. Gamma market fetch by slug — parse token ids, fees, tick/min sizes.
3. WebSocket client — subscribe, parse events, keepalive (`"PING"` text frame), reconnect with backoff.
4. Recorder — `raw.ndjson` + CSV + `session.json`.
5. Paper trading `order_client` + position tracking.
6. Strategy engine (both-sides discount) + risk controls.
7. Replay/backtest tool.
8. Dashboard (FastAPI, JSON only).

---

## ACCEPTANCE TESTS (MUST PASS)

- Running `python main.py --slug btc-updown-15m-1771570800`:
  - validates slug against allowlist ✓
  - fetches Gamma metadata successfully ✓
  - connects to WS, subscribes to both token ids ✓
  - prints/logs `best_bid_ask` updates within seconds ✓
  - writes run artifacts to `./runs/<run_id>/` ✓

- Running with an **invalid slug** exits immediately (nonzero) and does **not** connect to WS ✓

- `pytest` passes all 4 test files ✓

- Backtest replay produces `metrics.json` and `trades.csv` ✓

---

> **SCOPE:** Do NOT implement anything outside the 15 Min Crypto Up/Down scope. Do not add support for other market types, other exchanges, or other assets.
