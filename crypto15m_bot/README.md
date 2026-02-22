# Polymarket 15 Min Crypto Up/Down Bot

Production-ready bot for Polymarket's 15-minute crypto Up/Down markets (Bitcoin, Ethereum, Solana, XRP). Implements a fee-aware, risk-neutral "both sides discount" strategy with paper trading by default.

## Target Markets

- Bitcoin Up or Down - 15 min
- Ethereum Up or Down - 15 min
- Solana Up or Down - 15 min
- XRP Up or Down - 15 Minutes

## Install

```bash
cd crypto15m_bot
pip install -r requirements.txt
```

Requires Python 3.11+.

## Run Paper Mode

You can pass either a slug or a full Polymarket event URL (useful when importing links from your dashboard):

```bash
# By slug
python main.py --slug btc-updown-15m-1771572600

# By full URL (e.g. copy-paste from Polymarket)
python main.py --slug "https://polymarket.com/event/btc-updown-15m-1771572600"
```

Paper mode is the default. No API keys required. The bot will:
1. Validate the slug against the allowlist
2. Fetch market metadata from the Polymarket Gamma API
3. Connect to the CLOB WebSocket and subscribe to both token orderbooks
4. Stream real-time data and log `best_bid_ask` updates
5. Write run artifacts to `./runs/<slug>_<timestamp>/`

## Recordings

Run data is stored in:

```
./runs/<slug>_<ISO8601_timestamp>/
  raw.ndjson      # All raw WebSocket messages (for replay)
  summary.csv     # Structured best bid/ask, last trade
  session.json    # Metadata: slug, market id, token ids, config snapshot
```

Example: `./runs/btc-updown-15m-1771570800_2024-01-15T10-30-00/`

## Replay / Backtest

Replay a recorded run (from project root):

```bash
python src/engine/backtest.py --run_dir ./runs/btc-updown-15m-1771570800_2024-01-15T10-30-00
```

Outputs:
- `trades.csv` — orders and fills
- `metrics.json` — fill rate, avg edge, fee drag, max exposure, PnL estimate

## Dashboard

The dashboard starts automatically when you run the bot. JSON-only endpoints:

- `GET http://127.0.0.1:8000/status` — WS connected, slug, last tick time
- `GET http://127.0.0.1:8000/market` — Best bid/ask Up/Down, effective_cost, edge
- `GET http://127.0.0.1:8000/positions` — Current positions
- `GET http://127.0.0.1:8000/orders` — Open orders
- `GET http://127.0.0.1:8000/config` — Current settings

Disable the dashboard: `python main.py --slug btc-updown-15m-1771570800 --no-dashboard`

## Enable LIVE Mode

1. Copy `.env.example` to `.env`
2. Set `LIVE_TRADING=true`
3. Add required credentials:
   - `POLYMARKET_API_KEY`
   - `POLYMARKET_API_SECRET`
   - `POLYMARKET_API_PASSPHRASE`
   - `POLYMARKET_WALLET_ADDRESS`

**⚠️ LIVE order placement is stubbed.** Paper mode is fully functional.

## Allowlist

The bot only runs on these slug patterns:
- `btc-updown-15m-*`
- `eth-updown-15m-*`
- `sol-updown-15m-*`
- `xrp-updown-15m-*`

Invalid slugs exit immediately with a nonzero code and do not connect to the WebSocket.

## Tests

```bash
pytest tests/ -v
```

## Project Structure

```
crypto15m_bot/
  src/
    config/         markets.yaml, settings.yaml
    polymarket/     gamma_client, ws_client, order_client, models
    data/           recorder, replayer, storage
    strategy/       fee_model, both_sides_discount, risk
    engine/         router, runner, backtest, state
    ui/             dashboard (FastAPI)
  tests/
  main.py
  requirements.txt
```
