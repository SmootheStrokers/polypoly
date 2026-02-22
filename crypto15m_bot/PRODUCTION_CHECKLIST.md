# Production Readiness Checklist

This document summarizes the production readiness of the crypto15m_bot. Use it to verify your deployment and understand limitations.

## ✅ Production Ready

| Area | Status |
|------|--------|
| **Paper trading** | Fully functional. Default mode. No API keys required. |
| **Arb strategy** | Implemented: market discovery, poll loop, execution, orphan handling. |
| **Sniper strategy** | Implemented: signals, entry/exit, resolution settlement. |
| **Dashboard** | FastAPI, binds to 127.0.0.1 by default (not externally exposed). |
| **Health check** | `GET /health` returns system health for orchestration. |
| **Graceful shutdown** | Ctrl+C cancels tasks and closes WebSocket. |
| **SQLite** | WAL mode + 15s timeout for concurrent reads. |
| **Dependencies** | `pyproject.toml` and `requirements.txt` in sync (PyJWT, cryptography). |

## ⚠️ Limitations

| Area | Notes |
|------|-------|
| **Live trading** | **PAPER ONLY.** Live order placement is not implemented. All trades are simulated; no real money, no Polymarket account connection. |
| **Secrets** | `.env` must never be committed. Use environment variables or a secrets manager in production. |
| **Dashboard binding** | Default `127.0.0.1:8000` — safe. If exposing externally, add auth/HTTPS. |
| **Tests** | Unit tests exist; no integration tests for arb/sniper engines. |

## Security

- **API keys**: Store in environment variables or secrets manager. Never hardcode.
- **Coinbase PEM**: Path from `COINBASE_API_SECRET_FILE`. Ensure file permissions are restrictive.
- **Dashboard**: Binds to localhost by default. Do not bind to 0.0.0.0 without auth.

## Deployment

1. `pip install -r requirements.txt` (or use `uv`/`poetry` with pyproject.toml)
2. Copy `.env.example` to `.env` — fill only what you need for paper mode
3. Run: `python main.py --arb` (arb only) or `python main.py --arb --sniper` (arb + sniper)
4. Dashboard: http://127.0.0.1:8000

## Health Check (orchestration)

```bash
curl -s http://127.0.0.1:8000/health | jq
```

Returns `200` when the dashboard is running and includes last-ok timestamps for data sources.
