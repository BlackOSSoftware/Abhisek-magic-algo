# Live Trend Magic Algo Bot

Same trade logic as `run_red_candle_backtest`, live on MT5, fastest hot path.

Full spec: [`PROJECT_MASTER.md`](./PROJECT_MASTER.md)

## Stack

| Layer | Tech |
|-------|------|
| Live Engine | Python 3.11+ · MetaTrader5 · numpy |
| API | FastAPI · WebSocket |
| DB | SQLite (WAL) + background batch writer |
| Frontend | Next.js 14 · Tailwind · Lightweight Charts |

## Quick start

```bash
# 1) Backend
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env

# API + in-process engine (control/monitor)
uvicorn api.main:app --host 127.0.0.1 --port 8000

# Optional: standalone engine process
python -m engine

# 2) Frontend
cd frontend
npm install
npm run dev
```

Open http://localhost:3000 — Strategy settings → Save → Algo ON.

## Layout

```
engine/     # HOT PATH — orders only here
api/        # status / stream / settings / control
store/      # SQLite schema + fast queries + async writer
shared/     # config, types, timezone
backtest/   # trend_magic + run_red_candle_backtest (parity)
frontend/   # monitor UI
```

## Safety

- Browser never calls `order_send`
- API never blocks the engine tick loop
- DB writes are batched off the hot path
