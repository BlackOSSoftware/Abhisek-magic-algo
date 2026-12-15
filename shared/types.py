"""Snapshot / contract types shared by engine + API (+ FE mirror)."""

from __future__ import annotations

from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


class EngineStatus(str, Enum):
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    STOPPED = "STOPPED"
    INITIALIZING = "INITIALIZING"
    SYNCING = "SYNCING"
    FLATTENING = "FLATTENING"
    ERROR = "ERROR"
    DISCONNECTED = "DISCONNECTED"


class PendingLevel(BaseModel):
    side: str  # BUY | SELL
    level: float
    bar_ts: int
    armed_at: Optional[float] = None


class GapLevel(BaseModel):
    """Re-entry gap threshold — no new same-side arm until breakout clears this."""

    side: str  # BUY | SELL
    level: float
    ref: float
    kind: str = "gap"


class BreakoutLevel(BaseModel):
    """Armed stop or live watch line (e.g. prev high) on the chart."""

    side: str  # BUY | SELL
    level: float
    kind: str = "watch"  # armed | watch


class OpenLeg(BaseModel):
    ticket: int
    side: str
    lot: float
    entry: float
    sl: float
    tp: float
    current: Optional[float] = None
    floating_pnl: float = 0.0
    entry_ts: Optional[int] = None
    signal_bar_ts: Optional[int] = None


class LiveSnapshot(BaseModel):
    engine: EngineStatus = EngineStatus.STOPPED
    symbol: str = "XAUUSD"
    magic: int = 0
    bid: Optional[float] = None
    ask: Optional[float] = None
    session_active: bool = False
    day_key: Optional[str] = None
    magic_trend: Optional[float] = None
    is_bull: Optional[bool] = None
    leg_dir: int = 0  # 1 up, -1 down, 0 none
    day_high: Optional[float] = None
    day_low: Optional[float] = None
    pending: list[PendingLevel] = Field(default_factory=list)
    gap_levels: list[GapLevel] = Field(default_factory=list)
    breakout_levels: list[BreakoutLevel] = Field(default_factory=list)
    open_legs: list[OpenLeg] = Field(default_factory=list)
    today_pnl: float = 0.0
    floating_pnl: float = 0.0
    tp_count: int = 0
    sl_count: int = 0
    step_count: int = 0
    signals_today: int = 0
    last_tick_ts: Optional[float] = None
    feed_age_ms: Optional[float] = None
    last_m1_lag_ms: Optional[float] = None
    decision_ms: Optional[float] = None
    order_rtt_ms: Optional[float] = None
    mt5_connected: bool = False
    broker_connected: bool = False
    account_login: Optional[int] = None
    error: Optional[str] = None
    settings: dict[str, Any] = Field(default_factory=dict)
    updated_at: Optional[float] = None

    def to_cache_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
