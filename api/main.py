"""
FastAPI entry — control + stream only. Engine owns orders.
Run: uvicorn api.main:app --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from api.live_routes import router as live_router
from api.persistence import load_or_default_settings
from engine.control import ControlChannel
from engine.loop import LiveEngine, set_engine
from engine.publisher import SnapshotPublisher
from shared.config import ensure_data_dir, load_settings
from shared.types import EngineStatus
from store.db import init_db
from store.writer import EventWriter


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()
    ensure_data_dir(settings)
    init_db(settings.db_path)
    writer = EventWriter(settings.db_path, flush_s=1.0, batch_n=32)
    writer.start()

    control = ControlChannel()
    publisher = SnapshotPublisher(settings.redis_url)
    engine = LiveEngine(
        settings=settings,
        control=control,
        publisher=publisher,
        writer=writer,
    )
    # Load persisted settings into engine
    stored = load_or_default_settings()
    engine._apply_settings(stored)
    set_engine(engine)
    engine.state.set_engine(EngineStatus.STOPPED)
    # Connect MT5 + stream live bid/ask/chart even before Algo ON
    try:
        engine.ensure_market_data()
        engine.refresh_day_extremes()
        # Adopt open positions + pending stops so UI matches MT5 after full restart
        engine._resync_broker_orders(emit=True)
    except Exception:
        pass
    engine.start_market_feed()
    engine.publisher.publish(engine.state.snapshot_dict())

    app.state.engine = engine
    app.state.writer = writer
    yield
    engine.stop()
    writer.stop()


app = FastAPI(title="Trend Magic Live Algo", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    # credentials+wildcard is invalid in browsers; list local UI origins explicitly
    allow_origins=[
        "http://127.0.0.1:3000",
        "http://localhost:3000",
        "http://127.0.0.1:3001",
        "http://localhost:3001",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(live_router)


@app.get("/health")
def health():
    return {"ok": True}
