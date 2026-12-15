# Live Trend Magic Algo Bot — Master Project Document

Generated: 2026-12-15

This single document holds architecture, frontend UX, trade logic, indicator reference, and recent trade explain.

---

# Project Architecture — Live Trend Magic Algo Bot

**Goal:** Same trade logic as `run_red_candle_backtest`, live on MT5, **fastest possible hot path**.  
**Not in this doc:** UI layout, colors, chart chrome.

---

## 0. Hard rule (speed)

| Layer | Owns orders? | Latency budget |
|-------|--------------|----------------|
| **Live Engine** (same PC as MT5) | **YES — only** | tick → decide → order ≤ tens of ms |
| **API** | No | read/control only |
| **Frontend** | No | monitor only |
| **DB / Queue** | No | async, never on order path |

Browser never calls `order_send`. API never blocks the engine loop.

---

## 1. Recommended stack

### Why this stack

MT5 Python bridge is Windows + local process. Fastest design keeps **engine next to terminal**, everything else as thin satellite.

| Layer | Choice | Why |
|-------|--------|-----|
| **Live Engine** | Python 3.11+ · MetaTrader5 · numpy | Already matches indicator/backtest; MT5 API is Python; numpy for Magic/CCI/ATR |
| **API (control + stream)** | FastAPI · uvicorn · WebSocket | Async I/O, light, already in repo |
| **Frontend (monitor)** | Next.js 14 · TypeScript | Already present; only status/settings/chart |
| **Hot state** | **Redis** (or in-memory + Redis optional) | Snapshot / pub-sub without disk I/O on tick |
| **Durable store** | **SQLite** first → **Postgres** if multi-machine later | Trades, settings, events; write off hot path |
| **Queue** | **Not Redis/Celery for entries** | Tick path stays in-process; queue only for logs/audit |
| **Process model** | 2–3 processes on one Windows box | Engine \| API \| (optional) Frontend |

### Explicitly avoid on the hot path

- Django / heavy ORMs in the engine loop  
- Celery / RQ for arm → fill → order  
- Writing every tick to SQL  
- Cloud VPS for order send while MT5 is local (extra hop)  
- Putting strategy inside Next.js or browser  

---

## 2. Process layout (best for speed)

```
┌─────────────────────────────────────────────────────────────┐
│  Windows PC (MT5 Terminal)                                  │
│                                                             │
│  ┌──────────────────────┐   tick/M1 close   ┌────────────┐ │
│  │  live_engine.py      │◄─────────────────►│  MT5       │ │
│  │  • Magic state       │   order_send      │  Terminal  │ │
│  │  • arm / fill / exit │──────────────────►│            │ │
│  │  • kill / pause      │                   └────────────┘ │
│  └──────────┬───────────┘                                   │
│             │ publish snapshot (memory / Redis)             │
│             ▼                                               │
│  ┌──────────────────────┐                                   │
│  │  FastAPI api/        │◄──── REST/WS ──── Frontend        │
│  │  status · stream     │                                   │
│  │  settings · control  │──► engine control channel         │
│  │  history             │──► SQLite (async writer)          │
│  └──────────────────────┘                                   │
└─────────────────────────────────────────────────────────────┘
```

**One machine, same LAN/localhost.** Engine affinity: pin process, high priority optional.

---

## 3. Module split (backend)

```
engine/                     # HOT PATH — no FastAPI imports
  loop.py                   # main tick / bar loop
  magic.py                  # Trend Magic incremental (reuse trend_magic math)
  strategy.py               # arm / fill / gap / SL / TP / STEP  (= live port of backtest)
  session.py                # IST 06:00–00:30
  broker_mt5.py             # connect, ticks, rates, order_send, positions
  risk.py                   # max legs, daily loss, pause/kill
  state.py                  # in-memory LiveState (pending, legs, day H/L)
  control.py                # pause / resume / kill / sync / reload settings
  publisher.py              # push snapshot → Redis or shared memory / queue

api/                        # COLD PATH relative to orders
  main.py                   # FastAPI
  live_routes.py            # /live/status, stream, settings, control, chart
  persistence.py            # read/write trades & settings

store/
  schema.sql                # SQLite/Postgres
  writer.py                 # background batch inserts

shared/
  types.py / contracts      # snapshot, settings, event schemas (match frontend types)
  config.py                 # env: symbol, lot, gap, target, session, magic, mt5_path
```

**Backtest stays:** `trend_magic.py` + `trend_magic_mtf.run_red_candle_backtest`  
**Live must mirror that logic 1:1** in `engine/strategy.py` (same rules, incremental state).

---

## 4. Hot-path design (algo fastest)

### 4.1 Clock source

| Event | Use |
|-------|-----|
| New M1 **closed** bar | Recalc Magic step, arm pending, STEP exits |
| Tick (bid/ask) | Fill pending stops, SL/TP checks only |
| Timer (e.g. 50–100 ms) | Fallback poll if tick stream thin |

Do **not** recompute full-history Magic every tick. Keep rolling buffers (CCI/ATR windows) and update **O(1) / O(period)** per bar.

### 4.2 Per closed M1 bar (order of ops — same as backtest)

1. Update Magic → detect `step_up` / `step_dn`  
2. Adverse STEP → flatten that side @ market (or bar open equivalent live)  
3. Update IST day high/low  
4. If session: arm BUY/SELL pending levels  
5. Publish snapshot (non-blocking)

### 4.3 Per tick

1. If pending BUY and ask/bid hits level → gap check → `order_send`  
2. If open legs → SL/TP hit → close  
3. Update floating PnL in memory only  

**No DB. No HTTP. No chart.**

### 4.4 Broker I/O rules

| Do | Don’t |
|----|--------|
| Keep MT5 connection warm | Reconnect every order |
| Cache `symbol_info` (digits, stops, volume step) | Query info every tick |
| One magic number for algo positions | Mix manual tickets without filter |
| Measure `order_rtt_ms` | Fire-and-forget without result check |
| Reconcile positions on sync / startup | Trust memory only after restart |

### 4.5 Latency targets

| Metric | Target |
|--------|--------|
| Closed bar → Magic + arm decision | &lt; 5 ms CPU |
| Tick → fill decision | &lt; 1–2 ms CPU |
| Decision → `order_send` return | broker-bound (track RTT) |
| Snapshot publish | async, never await before order |
| API `/live/status` | read cache only |

---

## 5. State model (in-memory first)

Engine owns the source of truth:

```
LiveState
  engine: RUNNING | PAUSED | SYNCING | FLATTENING | ERROR
  symbol, magic, session, day_key
  magic_trend, is_bull, leg_dir
  day_high, day_low
  pending: { buy, sell }
  last_entry: { buy, sell }
  open_legs[]          # ticket, side, entry, sl, tp
  today_pnl, tp/sl/step counts
  settings snapshot
  last_tick, feed_age_ms, last_m1_lag_ms
```

- **PAUSED:** no new arms; manage exits still  
- **KILL:** flatten all magic positions → PAUSED  
- **SYNC:** pull MT5 positions → rebuild `open_legs`

Settings reload: atomic swap of config object between bars (never mid-order).

---

## 6. Database (what + when)

### Use DB for

- Settings version history  
- Fills / closed trades  
- Control audit (pause/kill)  
- Daily PnL rollups  

### Do not use DB for

- Pending levels  
- Tick stream  
- Day high/low live  
- Order decisions  

### Schema (minimal)

```sql
settings (id, json, updated_at)
trades (
  id, ticket, symbol, side, entry, sl, tp, exit,
  pnl, reason, entry_ts, exit_ts, magic
)
events (
  id, ts, kind, payload_json
)
daily_stats (
  day_key, trades, tp, sl, step, net_pnl
)
```

**Writer pattern:** engine pushes events to an in-memory queue → `store/writer.py` batches INSERT every 0.5–2 s or on N events. Crash risk: last few events — acceptable if MT5 history is reconciler.

**SQLite** is enough on single PC (WAL mode). Move to Postgres only if API moves off-box.

---

## 7. Queues — what to use / skip

| Need | Tool | Notes |
|------|------|-------|
| Engine → API snapshot | Redis pub/sub **or** multiprocessing Queue **or** shared memory JSON | Prefer Redis if API/engine separate processes |
| Engine → DB writes | `asyncio.Queue` / `queue.Queue` | Local only |
| Order execution | **None** | Direct `broker_mt5.order_*` |
| Backtest jobs | Optional Redis/RQ later | Research only; never share workers with live loop |

**Rule:** If it can delay an order, it is not a queue consumer on the live process.

---

## 8. API surface (technical, not UI)

| Method | Path | Role |
|--------|------|------|
| GET | `/live/status` | Cached snapshot |
| WS | `/live/stream` | Snapshot + events + closed bars |
| GET/PUT | `/live/settings` | Persist + signal engine reload |
| POST | `/live/control/{pause,resume,kill,sync}` | Control channel → engine |
| GET | `/live/trades` | From DB |
| GET | `/live/chart/tail` | M1 OHLC (+ magic) for monitor |

Control channel: file socket / Redis command list / multiprocessing pipe — **engine polls commands between ticks**, never blocks `order_send` waiting for HTTP.

---

## 9. Frontend role (stack only)

| Keep | Skip for speed |
|------|----------------|
| Next.js + TS as monitor | Any order ticket in browser |
| WS client for snapshot | Polling &lt; 500 ms when WS up |
| Settings form → PUT API | Heavy backtest on Live process |

Chart data = separate endpoint; never stuff 10k candles into the engine loop.

---

## 10. Config & secrets

```
.env / config.yaml (engine machine)
  MT5_PATH=
  SYMBOL=XAUUSD
  MAGIC=...
  LOT=
  REENTRY_GAP=
  PROFIT_TARGET=
  SESSION_START=06:00
  SESSION_END=00:30
  REDIS_URL=redis://127.0.0.1:6379/0   # optional
  DB_PATH=./data/live.db
  API_HOST=127.0.0.1
  API_PORT=8000
```

No broker passwords in frontend or git. Investor login only if needed for read-only; trade account on engine host.

---

## 11. Reliability (still fast)

| Concern | Approach |
|---------|----------|
| Engine crash | On start: sync MT5 by magic → rebuild legs; cancel orphan pendings in memory |
| Duplicate orders | Local idempotency key: `(side, level, bar_ts)` before send |
| Partial fills / rejects | Log REJECTED event; keep pending or clear per rule |
| Clock / session | Always IST via corrected UTC (`timezone_utils`) |
| Stale feed | If `feed_age_ms` &gt; threshold → pause new arms, alert API |

---

## 12. Performance checklist (algo)

1. Engine process separate from uvicorn workers that run backtests  
2. Incremental Magic — no full `trend_magic(df)` every bar on live  
3. Numpy arrays / ring buffers for last N M1 bars only (warmup + today)  
4. Snapshot publish fire-and-forget  
5. DB writer in side thread  
6. Single-threaded strategy decisions (no lock contention on positions)  
7. `order_check` once on settings change; skip every tick if stops valid  
8. Log levels: DEBUG off in prod; structured events batched  
9. Antivirus / Windows Defender exclusions for MT5 + engine folder (ops)  
10. Measure: `m1_lag_ms`, `decision_ms`, `order_rtt_ms` in every snapshot  

---

## 13. Build order (technical)

1. `engine/broker_mt5.py` — ticks, M1, positions, send/close  
2. `engine/magic.py` + `strategy.py` — parity tests vs `run_red_candle_backtest`  
3. `engine/loop.py` + in-memory state + control  
4. Snapshot publisher + FastAPI `/live/*`  
5. SQLite writer for trades/events  
6. Wire frontend monitor to WS (existing Next app)  
7. Kill / pause / sync hardened  

Parity gate: same month of M1 data → live-sim mode (no orders) trade list ≈ backtest list.

---

## 14. What “best” means here

| Priority | Decision |
|----------|----------|
| Fastest fills | Local Python engine + MT5, no queue on orders |
| Correct logic | One strategy module mirrored from current backtest |
| Safe ops | API/FE for control & visibility only |
| Simple ops | SQLite + optional Redis on one PC first |
| Scale later | Split API/DB only after single-box is solid |

---

*Pair with trade rules in code: `trend_magic_mtf.run_red_candle_backtest`. Pair with FE contracts in `FRONTEND_ALGO.md` when building the monitor.*


---

# Trend Magic M1 – Frontend UI/UX Workflow

**Project Type:** Single-User Algo Trading Terminal

## 1. Application Layout

Application ek clean, modern Algo Trading Dashboard hoga.

### Sidebar

Sirf 3 navigation items:

1. Dashboard
2. Strategy
3. System Settings

### Header

Header har page par visible rahega.

Required elements:

- Trading Symbol
- Live Bid Price
- Live Ask Price
- Market Connection Status
- MT5 Connection Status
- Engine Status
- Algo ON/OFF Button

Engine status clearly show karega:

- Running
- Stopped
- Initializing
- Error
- Disconnected

---

## 2. Dashboard

Dashboard par saara running trading data ek hi screen par visible hona chahiye.

### A. Summary Cards

- Today's P&L
- Floating P&L
- Open Positions
- Pending Orders
- Today's Signals
- Day High
- Day Low

Day High aur Day Low live update hone chahiye.

### B. Trading Chart

Dashboard ka main focus interactive chart hoga.

Chart mein:

- Candlestick Chart
- Trend Magic Step Line
- BUY Signals
- SELL Signals

Chart Controls:

- Timeframe: M1, M5, M15, M30, H1, H4, D1
- Zoom In / Zoom Out
- Reset Zoom
- Crosshair
- Auto Scroll
- Fullscreen

**Important:**

- Strategy calculation hamesha M1 timeframe par hogi.
- User chart ka timeframe change kar sakta hai, lekin strategy calculation M1 par hi rahegi.
- Historical BUY/SELL signals chart par visible hone chahiye.
- Chart par trade history, entry, SL, TP aur exit markers display nahi honge.

### C. Running Signals

Dashboard par currently running signals show honge.

Fields:

- Signal Time
- BUY / SELL
- Entry Price
- Signal Status

### D. Open Positions

Live running trades ki table:

- Ticket
- BUY / SELL
- Lot Size
- Entry Price
- Current Price
- Stop Loss
- Take Profit
- Floating P&L
- Close Action

### E. Pending Orders

- Ticket
- Order Type
- Entry Price
- Lot Size
- SL
- TP
- Status
- Cancel Action

---

## 3. Strategy Settings

Strategy page mein sirf user-editable trading parameters honge.

ATR, CCI aur Trend Magic indicator ki internal calculation values backend mein fixed rahengi. Frontend par inki settings nahi dikhani hain.

### A. General Settings

| Setting | Input Type |
|---|---|
| Strategy Name | Text Input |
| Trading Symbol | Dropdown |
| Lot Size | Number Input |
| BUY Enable | Toggle |
| SELL Enable | Toggle |

### B. Stop Loss Settings

**BUY Stop Loss:**
- Today's IST Day Low
- Manual Stop Loss

**SELL Stop Loss:**
- Today's IST Day High
- Manual Stop Loss

Manual option select karne par corresponding input field display hoga.

### C. Take Profit Settings

Options:

- Fixed Points
- Manual Target Price

Inputs:

- Target Points
- Manual Target Price

Default Gold Target: 15 Points.

BUY TP = Entry + Target

SELL TP = Entry - Target

### D. Re-entry Settings

| Setting | Default |
|---|---|
| Re-entry Gap | 3 Points |
| Maximum BUY Positions | Configurable |
| Maximum SELL Positions | Configurable |

Stacking Rules:

- BUY trades lower levels par stack honge.
- SELL trades upper levels par stack honge.
- Same-side entry configured gap ke according allow hogi.

### E. Trading Session

| Setting | Default |
|---|---|
| Timezone | Asia/Kolkata |
| Start Time | 06:00 |
| End Time | 00:30 |

Time inputs editable hone chahiye.

Session ke bahar new trades execute nahi honge, lekin existing positions ka SL/TP monitoring continue rahega.

### F. STEP Reversal

Ye fixed strategy behaviour hoga:

- Magic UP to DOWN: All BUY positions close.
- Magic DOWN to UP: All SELL positions close.

Exit process:

1. Relevant side ke pending orders cancel.
2. Relevant side ki open positions close.
3. Exit reason STEP record.

Iska koi unnecessary editable indicator configuration nahi dena hai.

### G. Save Settings

- Save Changes
- Reset to Default
- Last Saved Time

Configuration save karne se pehle validation honi chahiye.

Running strategy mein settings change karne se pehle confirmation show hona chahiye.

---

## 4. System Settings

### A. Algo OFF Behaviour

**Pending Orders:**

- Cancel All Pending Orders
- Keep Pending Orders Active

**Open Positions:**

- Close All Open Positions
- Keep Open Positions Active

Selected behaviour Algo OFF karne par apply hoga.

### B. Engine Settings

- Start Engine on System Startup – Toggle
- Auto Reconnect MT5 – Toggle
- Auto Restart Engine – Toggle

### C. MT5 Connection Status

Display:

- MT5 Connection
- Broker Connection
- Account Status
- Last Received Tick
- Engine Status

### D. Appearance Settings

Two options:

- Light Theme
- Dark Theme

Selected theme refresh ke baad bhi maintain rehna chahiye.

---

## 5. Notifications and Error Messages

All messages simple text-based hone chahiye.

**Success:**
- Algo Started Successfully
- Configuration Saved
- Order Placed Successfully
- Position Closed Successfully

**Errors:**
- MT5 Disconnected
- Order Execution Failed
- Invalid Stop Loss
- Insufficient Margin
- Invalid Trading Volume

**Warnings:**
- Algo is Running
- Pending Orders Will Be Cancelled
- Open Positions Will Be Closed
- Trading Session Has Ended

Use simple toast notifications and confirmation popups.

No AI-generated content, chatbot or unnecessary messages.

---

## 6. Design Requirements

- Clean and professional trading terminal UI.
- Minimal sidebar with only 3 sections.
- Persistent header.
- Large interactive chart.
- Clean strategy configuration forms.
- White and Dark themes.
- Green for BUY.
- Red for SELL.
- Teal or Blue for primary actions.
- Clear tables and readable inputs.
- No unnecessary cards or decorative content.

## 7. Frontend Technology

- Next.js
- TypeScript
- Tailwind CSS
- shadcn/ui
- TradingView Lightweight Charts
- Socket.IO Client

REST API configuration aur actions ke liye use hogi. WebSocket live prices, signals, positions, P&L, order updates aur engine status ke liye use hoga.

Frontend directly MT5 se connect nahi hoga.

---

## Final Workflow

1. Dashboard open hoga.
2. Header mein live price aur engine status dikhega.
3. Strategy page par user lot, SL, TP, gap aur session configure karega.
4. Settings save karega.
5. Dashboard se Algo ON karega.
6. Backend engine initialize hoga.
7. Chart par live signals dekhega.
8. Open positions aur pending orders monitor karega.
9. Algo OFF karne par System Settings mein selected behaviour apply hoga.

Chart par Trade History display nahi honi chahiye. Chart sirf Candlestick, Trend Magic Step Line aur BUY/SELL Signals dikhane ke liye hoga.


---

# Trade logic — simple understanding

Hum 1-minute chart pe Trend Magic line use karte hain. Ye line bataati hai market ab up jaa rahi hai ya down.

## Line kya karti hai
- Line upar step = bull / buy side ka mood
- Line neeche step = bear / sell side ka mood

## BUY kab
- Line up-leg pe ho (upar step / up direction)
- Green candle aaye
- Candle ka high pehle wali candle ke high se upar tode
- Close Magic line ke upar ho
- Entry: us candle ke high pe stop
- SL: aaj ka din ka sabse neeche ka low (IST day low)
- TP: entry se fixed points upar (jaise gold pe ~15)

## SELL kab
- Line down-leg pe ho
- Red candle aaye
- Close Magic line ke neeche ho
- Entry: us candle ke low pe stop
- SL: aaj ka din ka sabse upar ka high (IST day high)
- TP: entry se fixed points neeche

## Extra simple rules
- Trade sirf subah 6:00 se raat 12:30 IST tak
- Same side pe pehle trade ke paas naya trade mat lo — thoda gap chahiye
- Line ulta step kare (jaise buy side pe thi, ab down step) → us side ke saare open trades band (STEP)
- SL ya TP touch → trade band
- Ek side pe kai trades stack ho sakte hain (gap ke saath)


---

# Trend Magic indicator (reference source)

```python
# See: backtest/trend_magic.py and engine/magic.py
```


---

# Last 3 Days Trade Record — XAUUSD M1 Trend Magic

Generated IST: 2026-12-15 13:24:39
Params: CCI=20, ATR=5x1.0, gap=3.0, TP=15.0, lot=0.01, session=06:00-00:30 IST

**Total:** 39 trades | Net PnL **88.56** | TP 9 | SL 1 | STEP 28

Data source: MT5 live M1. Window = last 3 IST calendar days.

## 2026-12-13

Market closed (Sunday) — koi trade nahi.

## 2026-12-14

Trades: **26** | Day PnL: **61.43**

### Trade 1 — LONG | PnL -3.19 (SL)

- **Entry:** 2026-12-14 06:42:00 at 3731.09
- **SL / TP:** 3727.9 / 3746.09
- **Exit:** 2026-12-14 06:46:00 at 3727.9
- **Signal bar:** 2026-12-14 06:38:00

**Kyun entry:** Signal 2026-12-14 06:38:00: Flat magic, UP leg, green_break. Arm BUY @3731.09. Fill 2026-12-14 06:42:00: level 3731.09 hit, fill=3731.09. Pehla entry is side — gap OK. SL=3727.90, TP=3746.09.

**Kyun exit:** Price ne SL 3727.9 touch kiya — IST day extreme hit.

### Trade 2 — SHORT | PnL 15.0 (TP)

- **Entry:** 2026-12-14 08:06:00 at 3742.43
- **SL / TP:** 3747.74 / 3727.43
- **Exit:** 2026-12-14 08:47:00 at 3727.43
- **Signal bar:** 2026-12-14 08:05:00

**Kyun entry:** Signal 2026-12-14 08:05:00: Flat magic, DOWN leg, red. Arm SELL @3742.43. Fill 2026-12-14 08:06:00: level 3742.43 hit, fill=3742.43. Last 3739.14, gap 3.29 >= 3.0. SL=3747.74, TP=3727.43.

**Kyun exit:** Price ne TP 3727.43 touch kiya — fixed profit target hit.

### Trade 3 — SHORT | PnL 15.0 (TP)

- **Entry:** 2026-12-14 07:58:00 at 3739.14
- **SL / TP:** 3747.74 / 3724.14
- **Exit:** 2026-12-14 08:49:00 at 3724.14
- **Signal bar:** 2026-12-14 07:57:00

**Kyun entry:** Signal 2026-12-14 07:57:00: Magic STEP DOWN + red + close 3739.83 < magic 3743.37. Arm SELL @3739.14. Fill 2026-12-14 07:58:00: level 3739.14 hit, fill=3739.14. Pehla entry is side — gap OK. SL=3747.74, TP=3724.14.

**Kyun exit:** Price ne TP 3724.14 touch kiya — fixed profit target hit.

### Trade 4 — LONG | PnL -0.58 (STEP)

- **Entry:** 2026-12-14 09:45:00 at 3714.62
- **SL / TP:** 3703.63 / 3729.62
- **Exit:** 2026-12-14 10:17:00 at 3714.04
- **Signal bar:** 2026-12-14 09:43:00

**Kyun entry:** Signal 2026-12-14 09:43:00: Magic STEP UP + green_break (high 3714.62 > prev high 3711.06) + close 3713.40 > magic 3707.40. Arm BUY @3714.62. Fill 2026-12-14 09:45:00: level 3714.62 hit, fill=3714.62. Pehla entry is side — gap OK. SL=3703.63, TP=3729.62.

**Kyun exit:** Magic line ne ULTA step (DOWN) kiya. LONG adverse — STEP exit @ bar open.

### Trade 5 — SHORT | PnL 7.94 (STEP)

- **Entry:** 2026-12-14 10:18:00 at 3713.55
- **SL / TP:** 3747.74 / 3698.55
- **Exit:** 2026-12-14 12:36:00 at 3705.61
- **Signal bar:** 2026-12-14 10:17:00

**Kyun entry:** Signal 2026-12-14 10:17:00: Magic STEP DOWN + red + close 3713.99 < magic 3717.13. Arm SELL @3713.55. Fill 2026-12-14 10:18:00: level 3713.55 hit, fill=3713.55. Pehla entry is side — gap OK. SL=3747.74, TP=3698.55.

**Kyun exit:** Magic line ne ULTA step (UP) kiya. SHORT adverse — STEP exit @ bar open.

### Trade 6 — LONG | PnL 0.16 (STEP)

- **Entry:** 2026-12-14 12:37:00 at 3706.4
- **SL / TP:** 3699.92 / 3721.4
- **Exit:** 2026-12-14 13:11:00 at 3706.56
- **Signal bar:** 2026-12-14 12:36:00

**Kyun entry:** Signal 2026-12-14 12:36:00: Magic STEP UP + green_break (high 3706.40 > prev high 3706.35) + close 3705.84 > magic 3703.14. Arm BUY @3706.40. Fill 2026-12-14 12:37:00: level 3706.40 hit, fill=3706.40. Pehla entry is side — gap OK. SL=3699.92, TP=3721.40.

**Kyun exit:** Magic line ne ULTA step (DOWN) kiya. LONG adverse — STEP exit @ bar open.

### Trade 7 — SHORT | PnL -6.1 (STEP)

- **Entry:** 2026-12-14 13:13:00 at 3707.01
- **SL / TP:** 3747.74 / 3692.01
- **Exit:** 2026-12-14 13:36:00 at 3713.11
- **Signal bar:** 2026-12-14 13:12:00

**Kyun entry:** Signal 2026-12-14 13:12:00: Flat magic, DOWN leg, red. Arm SELL @3707.01. Fill 2026-12-14 13:13:00: level 3707.01 hit, fill=3707.01. Pehla entry is side — gap OK. SL=3747.74, TP=3692.01.

**Kyun exit:** Magic line ne ULTA step (UP) kiya. SHORT adverse — STEP exit @ bar open.

### Trade 8 — LONG | PnL -7.45 (STEP)

- **Entry:** 2026-12-14 13:37:00 at 3713.94
- **SL / TP:** 3699.92 / 3728.94
- **Exit:** 2026-12-14 13:50:00 at 3706.49
- **Signal bar:** 2026-12-14 13:36:00

**Kyun entry:** Signal 2026-12-14 13:36:00: Magic STEP UP + green_break (high 3713.94 > prev high 3713.26) + close 3713.84 > magic 3709.21. Arm BUY @3713.94. Fill 2026-12-14 13:37:00: level 3713.94 hit, fill=3713.94. Pehla entry is side — gap OK. SL=3699.92, TP=3728.94.

**Kyun exit:** Magic line ne ULTA step (DOWN) kiya. LONG adverse — STEP exit @ bar open.

### Trade 9 — LONG | PnL -2.22 (STEP)

- **Entry:** 2026-12-14 13:44:00 at 3708.71
- **SL / TP:** 3699.92 / 3723.71
- **Exit:** 2026-12-14 13:50:00 at 3706.49
- **Signal bar:** 2026-12-14 13:43:00

**Kyun entry:** Signal 2026-12-14 13:43:00: Flat magic, UP leg, green_break. Arm BUY @3708.71. Fill 2026-12-14 13:44:00: level 3708.71 hit, fill=3708.71. Last 3713.94, gap 5.23 >= 3.0. SL=3699.92, TP=3723.71.

**Kyun exit:** Magic line ne ULTA step (DOWN) kiya. LONG adverse — STEP exit @ bar open.

### Trade 10 — SHORT | PnL -1.34 (STEP)

- **Entry:** 2026-12-14 13:54:00 at 3709.3
- **SL / TP:** 3747.74 / 3694.3
- **Exit:** 2026-12-14 14:24:00 at 3710.64
- **Signal bar:** 2026-12-14 13:53:00

**Kyun entry:** Signal 2026-12-14 13:53:00: Flat magic, DOWN leg, red. Arm SELL @3709.30. Fill 2026-12-14 13:54:00: level 3709.30 hit, fill=3709.30. Pehla entry is side — gap OK. SL=3747.74, TP=3694.30.

**Kyun exit:** Magic line ne ULTA step (UP) kiya. SHORT adverse — STEP exit @ bar open.

### Trade 11 — LONG | PnL -3.22 (STEP)

- **Entry:** 2026-12-14 14:25:00 at 3713.29
- **SL / TP:** 3699.92 / 3728.29
- **Exit:** 2026-12-14 14:55:00 at 3710.07
- **Signal bar:** 2026-12-14 14:24:00

**Kyun entry:** Signal 2026-12-14 14:24:00: Magic STEP UP + green_break (high 3713.29 > prev high 3711.43) + close 3713.18 > magic 3708.76. Arm BUY @3713.29. Fill 2026-12-14 14:25:00: level 3713.29 hit, fill=3713.29. Pehla entry is side — gap OK. SL=3699.92, TP=3728.29.

**Kyun exit:** Magic line ne ULTA step (DOWN) kiya. LONG adverse — STEP exit @ bar open.

### Trade 12 — SHORT | PnL 15.0 (TP)

- **Entry:** 2026-12-14 14:56:00 at 3707.16
- **SL / TP:** 3747.74 / 3692.16
- **Exit:** 2026-12-14 15:47:00 at 3692.16
- **Signal bar:** 2026-12-14 14:55:00

**Kyun entry:** Signal 2026-12-14 14:55:00: Magic STEP DOWN + red + close 3707.49 < magic 3712.24. Arm SELL @3707.16. Fill 2026-12-14 14:56:00: level 3707.16 hit, fill=3707.16. Pehla entry is side — gap OK. SL=3747.74, TP=3692.16.

**Kyun exit:** Price ne TP 3692.16 touch kiya — fixed profit target hit.

### Trade 13 — LONG | PnL -4.8 (STEP)

- **Entry:** 2026-12-14 16:32:00 at 3694.86
- **SL / TP:** 3688.01 / 3709.86
- **Exit:** 2026-12-14 16:42:00 at 3690.06
- **Signal bar:** 2026-12-14 16:31:00

**Kyun entry:** Signal 2026-12-14 16:31:00: Flat magic, UP leg, green_break. Arm BUY @3694.86. Fill 2026-12-14 16:32:00: level 3694.86 hit, fill=3694.86. Pehla entry is side — gap OK. SL=3688.01, TP=3709.86.

**Kyun exit:** Magic line ne ULTA step (DOWN) kiya. LONG adverse — STEP exit @ bar open.

### Trade 14 — SHORT | PnL -1.85 (STEP)

- **Entry:** 2026-12-14 16:49:00 at 3692.93
- **SL / TP:** 3747.74 / 3677.93
- **Exit:** 2026-12-14 17:02:00 at 3694.78
- **Signal bar:** 2026-12-14 16:48:00

**Kyun entry:** Signal 2026-12-14 16:48:00: Flat magic, DOWN leg, red. Arm SELL @3692.93. Fill 2026-12-14 16:49:00: level 3692.93 hit, fill=3692.93. Pehla entry is side — gap OK. SL=3747.74, TP=3677.93.

**Kyun exit:** Magic line ne ULTA step (UP) kiya. SHORT adverse — STEP exit @ bar open.

### Trade 15 — LONG | PnL -2.88 (STEP)

- **Entry:** 2026-12-14 17:03:00 at 3696.07
- **SL / TP:** 3688.01 / 3711.07
- **Exit:** 2026-12-14 17:21:00 at 3693.19
- **Signal bar:** 2026-12-14 17:02:00

**Kyun entry:** Signal 2026-12-14 17:02:00: Magic STEP UP + green_break (high 3696.07 > prev high 3695.44) + close 3695.95 > magic 3692.95. Arm BUY @3696.07. Fill 2026-12-14 17:03:00: level 3696.07 hit, fill=3696.07. Pehla entry is side — gap OK. SL=3688.01, TP=3711.07.

**Kyun exit:** Magic line ne ULTA step (DOWN) kiya. LONG adverse — STEP exit @ bar open.

### Trade 16 — SHORT | PnL 15.0 (TP)

- **Entry:** 2026-12-14 17:22:00 at 3691.54
- **SL / TP:** 3747.74 / 3676.54
- **Exit:** 2026-12-14 18:05:00 at 3676.54
- **Signal bar:** 2026-12-14 17:21:00

**Kyun entry:** Signal 2026-12-14 17:21:00: Magic STEP DOWN + red + close 3692.35 < magic 3694.74. Arm SELL @3691.54. Fill 2026-12-14 17:22:00: level 3691.54 hit, fill=3691.54. Pehla entry is side — gap OK. SL=3747.74, TP=3676.54.

**Kyun exit:** Price ne TP 3676.54 touch kiya — fixed profit target hit.

### Trade 17 — LONG | PnL -5.72 (STEP)

- **Entry:** 2026-12-14 18:16:00 at 3686.49
- **SL / TP:** 3675.45 / 3701.49
- **Exit:** 2026-12-14 18:30:00 at 3680.77
- **Signal bar:** 2026-12-14 18:15:00

**Kyun entry:** Signal 2026-12-14 18:15:00: Magic STEP UP + green_break (high 3686.49 > prev high 3684.82) + close 3685.81 > magic 3682.71. Arm BUY @3686.49. Fill 2026-12-14 18:16:00: level 3686.49 hit, fill=3686.49. Pehla entry is side — gap OK. SL=3675.45, TP=3701.49.

**Kyun exit:** Magic line ne ULTA step (DOWN) kiya. LONG adverse — STEP exit @ bar open.

### Trade 18 — SHORT | PnL -4.21 (STEP)

- **Entry:** 2026-12-14 18:32:00 at 3679.9
- **SL / TP:** 3747.74 / 3664.9
- **Exit:** 2026-12-14 18:38:00 at 3684.11
- **Signal bar:** 2026-12-14 18:30:00

**Kyun entry:** Signal 2026-12-14 18:30:00: Magic STEP DOWN + red + close 3680.20 < magic 3682.49. Arm SELL @3679.90. Fill 2026-12-14 18:32:00: level 3679.90 hit, fill=3679.90. Pehla entry is side — gap OK. SL=3747.74, TP=3664.90.

**Kyun exit:** Magic line ne ULTA step (UP) kiya. SHORT adverse — STEP exit @ bar open.

### Trade 19 — LONG | PnL 15.0 (TP)

- **Entry:** 2026-12-14 18:44:00 at 3685.6
- **SL / TP:** 3675.45 / 3700.6
- **Exit:** 2026-12-14 19:56:00 at 3700.6
- **Signal bar:** 2026-12-14 18:42:00

**Kyun entry:** Signal 2026-12-14 18:42:00: Magic STEP UP + green_break (high 3685.60 > prev high 3684.43) + close 3684.77 > magic 3683.23. Arm BUY @3685.60. Fill 2026-12-14 18:44:00: level 3685.60 hit, fill=3685.60. Pehla entry is side — gap OK. SL=3675.45, TP=3700.60.

**Kyun exit:** Price ne TP 3700.6 touch kiya — fixed profit target hit.

### Trade 20 — SHORT | PnL -1.48 (STEP)

- **Entry:** 2026-12-14 20:33:00 at 3703.62
- **SL / TP:** 3747.74 / 3688.62
- **Exit:** 2026-12-14 20:51:00 at 3705.1
- **Signal bar:** 2026-12-14 20:32:00

**Kyun entry:** Signal 2026-12-14 20:32:00: Magic STEP DOWN + red + close 3703.62 < magic 3711.53. Arm SELL @3703.62. Fill 2026-12-14 20:33:00: level 3703.62 hit, fill=3703.62. Pehla entry is side — gap OK. SL=3747.74, TP=3688.62.

**Kyun exit:** Magic line ne ULTA step (UP) kiya. SHORT adverse — STEP exit @ bar open.

### Trade 21 — LONG | PnL 2.85 (STEP)

- **Entry:** 2026-12-14 20:56:00 at 3701.68
- **SL / TP:** 3675.45 / 3716.68
- **Exit:** 2026-12-14 21:34:00 at 3704.53
- **Signal bar:** 2026-12-14 20:55:00

**Kyun entry:** Signal 2026-12-14 20:55:00: Flat magic, UP leg, green_break. Arm BUY @3701.68. Fill 2026-12-14 20:56:00: level 3701.68 hit, fill=3701.68. Pehla entry is side — gap OK. SL=3675.45, TP=3716.68.

**Kyun exit:** Magic line ne ULTA step (DOWN) kiya. LONG adverse — STEP exit @ bar open.

### Trade 22 — SHORT | PnL 15.0 (TP)

- **Entry:** 2026-12-14 21:35:00 at 3703.49
- **SL / TP:** 3747.74 / 3688.49
- **Exit:** 2026-12-14 22:05:00 at 3688.49
- **Signal bar:** 2026-12-14 21:34:00

**Kyun entry:** Signal 2026-12-14 21:34:00: Magic STEP DOWN + red + close 3704.21 < magic 3707.32. Arm SELL @3703.49. Fill 2026-12-14 21:35:00: level 3703.49 hit, fill=3703.49. Pehla entry is side — gap OK. SL=3747.74, TP=3688.49.

**Kyun exit:** Price ne TP 3688.49 touch kiya — fixed profit target hit.

### Trade 23 — LONG | PnL -13.22 (STEP)

- **Entry:** 2026-12-14 22:16:00 at 3700.3
- **SL / TP:** 3675.45 / 3715.3
- **Exit:** 2026-12-14 22:23:00 at 3687.08
- **Signal bar:** 2026-12-14 22:15:00

**Kyun entry:** Signal 2026-12-14 22:15:00: Magic STEP UP + green_break (high 3700.30 > prev high 3697.03) + close 3699.47 > magic 3693.25. Arm BUY @3700.30. Fill 2026-12-14 22:16:00: level 3700.30 hit, fill=3700.30. Pehla entry is side — gap OK. SL=3675.45, TP=3715.30.

**Kyun exit:** Magic line ne ULTA step (DOWN) kiya. LONG adverse — STEP exit @ bar open.

### Trade 24 — SHORT | PnL 15.0 (TP)

- **Entry:** 2026-12-14 22:24:00 at 3685.04
- **SL / TP:** 3747.74 / 3670.04
- **Exit:** 2026-12-14 23:20:00 at 3670.04
- **Signal bar:** 2026-12-14 22:23:00

**Kyun entry:** Signal 2026-12-14 22:23:00: Magic STEP DOWN + red + close 3685.40 < magic 3691.33. Arm SELL @3685.04. Fill 2026-12-14 22:24:00: level 3685.04 hit, fill=3685.04. Pehla entry is side — gap OK. SL=3747.74, TP=3670.04.

**Kyun exit:** Price ne TP 3670.04 touch kiya — fixed profit target hit.

### Trade 25 — LONG | PnL -3.19 (STEP)

- **Entry:** 2026-12-14 23:41:00 at 3675.58
- **SL / TP:** 3665.03 / 3690.58
- **Exit:** 2026-12-14 23:53:00 at 3672.39
- **Signal bar:** 2026-12-14 23:40:00

**Kyun entry:** Signal 2026-12-14 23:40:00: Flat magic, UP leg, green_break. Arm BUY @3675.58. Fill 2026-12-14 23:41:00: level 3675.58 hit, fill=3675.58. Pehla entry is side — gap OK. SL=3665.03, TP=3690.58.

**Kyun exit:** Magic line ne ULTA step (DOWN) kiya. LONG adverse — STEP exit @ bar open.

### Trade 26 — SHORT | PnL 6.93 (STEP)

- **Entry:** 2026-12-14 23:54:00 at 3669.11
- **SL / TP:** 3747.74 / 3654.11
- **Exit:** 2026-12-15 01:03:00 at 3662.18
- **Signal bar:** 2026-12-14 23:53:00

**Kyun entry:** Signal 2026-12-14 23:53:00: Magic STEP DOWN + red + close 3669.21 < magic 3674.92. Arm SELL @3669.11. Fill 2026-12-14 23:54:00: level 3669.11 hit, fill=3669.11. Pehla entry is side — gap OK. SL=3747.74, TP=3654.11.

**Kyun exit:** Magic line ne ULTA step (UP) kiya. SHORT adverse — STEP exit @ bar open.

## 2026-12-15

Trades: **13** | Day PnL: **27.13**

### Trade 1 — SHORT | PnL -0.33 (STEP)

- **Entry:** 2026-12-15 06:33:00 at 3662.43
- **SL / TP:** 3672.33 / 3647.43
- **Exit:** 2026-12-15 07:20:00 at 3662.76
- **Signal bar:** 2026-12-15 06:32:00

**Kyun entry:** Signal 2026-12-15 06:32:00: Magic STEP DOWN + red + close 3662.91 < magic 3665.47. Arm SELL @3662.43. Fill 2026-12-15 06:33:00: level 3662.43 hit, fill=3662.43. Pehla entry is side — gap OK. SL=3672.33, TP=3647.43.

**Kyun exit:** Magic line ne ULTA step (UP) kiya. SHORT adverse — STEP exit @ bar open.

### Trade 2 — LONG | PnL -5.86 (STEP)

- **Entry:** 2026-12-15 07:24:00 at 3663.78
- **SL / TP:** 3652.58 / 3678.78
- **Exit:** 2026-12-15 07:36:00 at 3657.92
- **Signal bar:** 2026-12-15 07:23:00

**Kyun entry:** Signal 2026-12-15 07:23:00: Magic STEP UP + green_break (high 3663.78 > prev high 3663.12) + close 3663.07 > magic 3660.07. Arm BUY @3663.78. Fill 2026-12-15 07:24:00: level 3663.78 hit, fill=3663.78. Pehla entry is side — gap OK. SL=3652.58, TP=3678.78.

**Kyun exit:** Magic line ne ULTA step (DOWN) kiya. LONG adverse — STEP exit @ bar open.

### Trade 3 — LONG | PnL 15.0 (TP)

- **Entry:** 2026-12-15 07:43:00 at 3667.42
- **SL / TP:** 3652.58 / 3682.42
- **Exit:** 2026-12-15 07:59:00 at 3682.42
- **Signal bar:** 2026-12-15 07:42:00

**Kyun entry:** Signal 2026-12-15 07:42:00: Magic STEP UP + green_break (high 3667.42 > prev high 3666.28) + close 3666.91 > magic 3663.68. Arm BUY @3667.42. Fill 2026-12-15 07:43:00: level 3667.42 hit, fill=3667.42. Pehla entry is side — gap OK. SL=3652.58, TP=3682.42.

**Kyun exit:** Price ne TP 3682.42 touch kiya — fixed profit target hit.

### Trade 4 — SHORT | PnL -4.31 (STEP)

- **Entry:** 2026-12-15 08:09:00 at 3674.72
- **SL / TP:** 3684.65 / 3659.72
- **Exit:** 2026-12-15 08:19:00 at 3679.03
- **Signal bar:** 2026-12-15 08:08:00

**Kyun entry:** Signal 2026-12-15 08:08:00: Flat magic, DOWN leg, red. Arm SELL @3674.72. Fill 2026-12-15 08:09:00: level 3674.72 hit, fill=3674.72. Pehla entry is side — gap OK. SL=3684.65, TP=3659.72.

**Kyun exit:** Magic line ne ULTA step (UP) kiya. SHORT adverse — STEP exit @ bar open.

### Trade 5 — LONG | PnL -8.09 (STEP)

- **Entry:** 2026-12-15 08:20:00 at 3680.7
- **SL / TP:** 3652.58 / 3695.7
- **Exit:** 2026-12-15 08:34:00 at 3672.61
- **Signal bar:** 2026-12-15 08:19:00

**Kyun entry:** Signal 2026-12-15 08:19:00: Magic STEP UP + green_break (high 3680.70 > prev high 3679.41) + close 3680.58 > magic 3677.30. Arm BUY @3680.70. Fill 2026-12-15 08:20:00: level 3680.70 hit, fill=3680.70. Pehla entry is side — gap OK. SL=3652.58, TP=3695.70.

**Kyun exit:** Magic line ne ULTA step (DOWN) kiya. LONG adverse — STEP exit @ bar open.

### Trade 6 — SHORT | PnL -2.15 (STEP)

- **Entry:** 2026-12-15 08:39:00 at 3675.63
- **SL / TP:** 3684.65 / 3660.63
- **Exit:** 2026-12-15 09:36:00 at 3677.78
- **Signal bar:** 2026-12-15 08:38:00

**Kyun entry:** Signal 2026-12-15 08:38:00: Flat magic, DOWN leg, red. Arm SELL @3675.63. Fill 2026-12-15 08:39:00: level 3675.63 hit, fill=3675.63. Pehla entry is side — gap OK. SL=3684.65, TP=3660.63.

**Kyun exit:** Magic line ne ULTA step (UP) kiya. SHORT adverse — STEP exit @ bar open.

### Trade 7 — LONG | PnL 15.0 (TP)

- **Entry:** 2026-12-15 09:46:00 at 3675.09
- **SL / TP:** 3652.58 / 3690.09
- **Exit:** 2026-12-15 10:03:00 at 3690.09
- **Signal bar:** 2026-12-15 09:45:00

**Kyun entry:** Signal 2026-12-15 09:45:00: Flat magic, UP leg, green_break. Arm BUY @3675.09. Fill 2026-12-15 09:46:00: level 3675.09 hit, fill=3675.09. Pehla entry is side — gap OK. SL=3652.58, TP=3690.09.

**Kyun exit:** Price ne TP 3690.09 touch kiya — fixed profit target hit.

### Trade 8 — SHORT | PnL -5.89 (STEP)

- **Entry:** 2026-12-15 10:31:00 at 3684.74
- **SL / TP:** 3695.68 / 3669.74
- **Exit:** 2026-12-15 10:36:00 at 3690.63
- **Signal bar:** 2026-12-15 10:30:00

**Kyun entry:** Signal 2026-12-15 10:30:00: Magic STEP DOWN + red + close 3684.99 < magic 3690.30. Arm SELL @3684.74. Fill 2026-12-15 10:31:00: level 3684.74 hit, fill=3684.74. Pehla entry is side — gap OK. SL=3695.68, TP=3669.74.

**Kyun exit:** Magic line ne ULTA step (UP) kiya. SHORT adverse — STEP exit @ bar open.

### Trade 9 — LONG | PnL 1.81 (STEP)

- **Entry:** 2026-12-15 10:37:00 at 3692.29
- **SL / TP:** 3652.58 / 3707.29
- **Exit:** 2026-12-15 11:10:00 at 3694.1
- **Signal bar:** 2026-12-15 10:36:00

**Kyun entry:** Signal 2026-12-15 10:36:00: Magic STEP UP + green_break (high 3692.29 > prev high 3690.61) + close 3691.53 > magic 3687.82. Arm BUY @3692.29. Fill 2026-12-15 10:37:00: level 3692.29 hit, fill=3692.29. Pehla entry is side — gap OK. SL=3652.58, TP=3707.29.

**Kyun exit:** Magic line ne ULTA step (DOWN) kiya. LONG adverse — STEP exit @ bar open.

### Trade 10 — SHORT | PnL -1.09 (STEP)

- **Entry:** 2026-12-15 11:15:00 at 3693.8
- **SL / TP:** 3700.45 / 3678.8
- **Exit:** 2026-12-15 11:46:00 at 3694.89
- **Signal bar:** 2026-12-15 11:14:00

**Kyun entry:** Signal 2026-12-15 11:14:00: Flat magic, DOWN leg, red. Arm SELL @3693.80. Fill 2026-12-15 11:15:00: level 3693.80 hit, fill=3693.80. Pehla entry is side — gap OK. SL=3700.45, TP=3678.80.

**Kyun exit:** Magic line ne ULTA step (UP) kiya. SHORT adverse — STEP exit @ bar open.

### Trade 11 — LONG | PnL 7.88 (STEP)

- **Entry:** 2026-12-15 11:47:00 at 3695.38
- **SL / TP:** 3652.58 / 3710.38
- **Exit:** 2026-12-15 12:57:00 at 3703.26
- **Signal bar:** 2026-12-15 11:46:00

**Kyun entry:** Signal 2026-12-15 11:46:00: Magic STEP UP + green_break (high 3695.38 > prev high 3694.71) + close 3695.13 > magic 3693.60. Arm BUY @3695.38. Fill 2026-12-15 11:47:00: level 3695.38 hit, fill=3695.38. Pehla entry is side — gap OK. SL=3652.58, TP=3710.38.

**Kyun exit:** Magic line ne ULTA step (DOWN) kiya. LONG adverse — STEP exit @ bar open.

### Trade 12 — SHORT | PnL 5.0 (STEP)

- **Entry:** 2026-12-15 12:58:00 at 3702.8
- **SL / TP:** 3708.39 / 3687.8
- **Exit:** 2026-12-15 14:02:00 at 3697.8
- **Signal bar:** 2026-12-15 12:57:00

**Kyun entry:** Signal 2026-12-15 12:57:00: Magic STEP DOWN + red + close 3703.21 < magic 3704.68. Arm SELL @3702.80. Fill 2026-12-15 12:58:00: level 3702.80 hit, fill=3702.80. Pehla entry is side — gap OK. SL=3708.39, TP=3687.80.

**Kyun exit:** Magic line ne ULTA step (UP) kiya. SHORT adverse — STEP exit @ bar open.

### Trade 13 — LONG | PnL 10.16 (EOD)

- **Entry:** 2026-12-15 14:18:00 at 3697.78
- **SL / TP:** 3652.58 / 3712.78
- **Exit:** 2026-12-15 15:24:00 at 3707.94
- **Signal bar:** 2026-12-15 14:17:00

**Kyun entry:** Signal 2026-12-15 14:17:00: Flat magic, UP leg, green_break. Arm BUY @3697.78. Fill 2026-12-15 14:18:00: level 3697.78 hit, fill=3697.78. Pehla entry is side — gap OK. SL=3652.58, TP=3712.78.

**Kyun exit:** EOD / data end — leftover last close pe band.

---

# Appendix � trend_magic.py source

```python
"""
Trend Magic indicator � Python port of TradingView Pine Script v4.
Kept light: numpy loops, no slow rolling.apply.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def true_range(high: np.ndarray, low: np.ndarray, close: np.ndarray) -> np.ndarray:
    prev_close = np.empty_like(close)
    prev_close[0] = close[0]
    prev_close[1:] = close[:-1]
    tr = np.maximum(high - low, np.maximum(np.abs(high - prev_close), np.abs(low - prev_close)))
    return tr


def sma(arr: np.ndarray, period: int) -> np.ndarray:
    out = np.full(len(arr), np.nan, dtype=float)
    if period <= 0 or len(arr) < period:
        return out
    csum = np.cumsum(arr, dtype=float)
    out[period - 1] = csum[period - 1] / period
    out[period:] = (csum[period:] - csum[:-period]) / period
    return out


def cci_fast(src: np.ndarray, period: int) -> np.ndarray:
    """CCI with mean absolute deviation � vectorized sliding windows."""
    from numpy.lib.stride_tricks import sliding_window_view

    n = len(src)
    out = np.full(n, np.nan, dtype=float)
    if period <= 0 or n < period:
        return out
    src = np.asarray(src, dtype=float)
    chunk = 20_000
    for end in range(period - 1, n, chunk):
        stop = min(end + chunk, n)
        windows = sliding_window_view(src[end - period + 1 : stop], period)
        mean = windows.mean(axis=1)
        mad = np.abs(windows - mean[:, None]).mean(axis=1)
        vals = np.full(stop - end, np.nan)
        np.divide(src[end:stop] - mean, 0.015 * mad, out=vals, where=mad != 0)
        out[end:stop] = vals
    return out


def trend_magic(
    df: pd.DataFrame,
    cci_period: int = 20,
    atr_multiplier: float = 1.0,
    atr_period: int = 5,
    src_col: str = "close",
) -> pd.DataFrame:
    """
    Pine logic:
      ATR = sma(tr, AP)
      upT = low - ATR * coeff
      downT = high + ATR * coeff
      MagicTrend := cci >= 0
          ? (upT < prev ? prev : upT)
          : (downT > prev ? prev : downT)
    """
    out = df.copy()
    high = out["high"].to_numpy(dtype=float, copy=False)
    low = out["low"].to_numpy(dtype=float, copy=False)
    close = out["close"].to_numpy(dtype=float, copy=False)
    src = out[src_col].to_numpy(dtype=float, copy=False)
    n = len(out)

    atr = sma(true_range(high, low, close), atr_period)
    cci = cci_fast(src, cci_period)

    up_t = low - atr * atr_multiplier
    down_t = high + atr * atr_multiplier

    magic = np.full(n, np.nan, dtype=float)
    is_bull = np.zeros(n, dtype=bool)

    prev = np.nan
    for i in range(n):
        if np.isnan(atr[i]) or np.isnan(cci[i]):
            continue
        if cci[i] >= 0:
            val = up_t[i] if np.isnan(prev) else (prev if up_t[i] < prev else up_t[i])
            is_bull[i] = True
        else:
            val = down_t[i] if np.isnan(prev) else (prev if down_t[i] > prev else down_t[i])
            is_bull[i] = False
        magic[i] = val
        prev = val

    out["atr"] = atr
    out["cci"] = cci
    out["magic_trend"] = magic
    out["is_bull"] = is_bull
    out["magic_color"] = np.where(is_bull, "#0022FC", "#FC0400")
    out.loc[np.isnan(magic), "magic_color"] = None

    magic_s = out["magic_trend"]
    low_s = out["low"]
    high_s = out["high"]
    close_s = out["close"]

    out["buy_signal"] = (low_s > magic_s) & (low_s.shift(1) <= magic_s.shift(1))
    out["sell_signal"] = (high_s < magic_s) & (high_s.shift(1) >= magic_s.shift(1))
    out["cross_signal"] = (
        ((close_s > magic_s) & (close_s.shift(1) <= magic_s.shift(1)))
        | ((close_s < magic_s) & (close_s.shift(1) >= magic_s.shift(1)))
    )
    out["buy_signal"] = out["buy_signal"].fillna(False)
    out["sell_signal"] = out["sell_signal"].fillna(False)
    out["cross_signal"] = out["cross_signal"].fillna(False)
    return out

```

