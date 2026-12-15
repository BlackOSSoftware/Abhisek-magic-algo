"""In-memory LiveState — source of truth for the engine."""

from __future__ import annotations

import threading
import time
from typing import Any, Optional

from shared.types import (
    BreakoutLevel,
    EngineStatus,
    GapLevel,
    LiveSnapshot,
    OpenLeg,
    PendingLevel,
)


class LiveState:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.engine: EngineStatus = EngineStatus.STOPPED
        self.symbol: str = "XAUUSD"
        self.magic: int = 0
        self.bid: Optional[float] = None
        self.ask: Optional[float] = None
        self.session_active: bool = False
        self.day_key: Optional[str] = None
        self.magic_trend: Optional[float] = None
        self.is_bull: Optional[bool] = None
        self.leg_dir: int = 0
        self.day_high: Optional[float] = None
        self.day_low: Optional[float] = None
        self.pending: list[PendingLevel] = []
        self.gap_levels: list[GapLevel] = []
        self.breakout_levels: list[BreakoutLevel] = []
        self.open_legs: list[OpenLeg] = []
        self.today_pnl: float = 0.0
        self.floating_pnl: float = 0.0
        self.tp_count: int = 0
        self.sl_count: int = 0
        self.step_count: int = 0
        self.signals_today: int = 0
        self.last_tick_ts: Optional[float] = None
        self.feed_age_ms: Optional[float] = None
        self.last_m1_lag_ms: Optional[float] = None
        self.decision_ms: Optional[float] = None
        self.order_rtt_ms: Optional[float] = None
        self.mt5_connected: bool = False
        self.broker_connected: bool = False
        self.account_login: Optional[int] = None
        self.error: Optional[str] = None
        self.settings: dict[str, Any] = {}
        self.updated_at: float = time.time()
        self._snapshot_cache: Optional[dict] = None

    def set_engine(self, status: EngineStatus, error: Optional[str] = None) -> None:
        with self._lock:
            self.engine = status
            if error is not None:
                self.error = error
            elif status != EngineStatus.ERROR:
                self.error = None
            self._bump()

    def _bump(self) -> None:
        self.updated_at = time.time()
        self._snapshot_cache = None

    def update(self, **kwargs: Any) -> None:
        with self._lock:
            for k, v in kwargs.items():
                if hasattr(self, k):
                    setattr(self, k, v)
            if self.last_tick_ts is not None:
                self.feed_age_ms = (time.time() - self.last_tick_ts) * 1000.0
            self._bump()

    def snapshot(self) -> LiveSnapshot:
        with self._lock:
            if self.last_tick_ts is not None:
                self.feed_age_ms = (time.time() - self.last_tick_ts) * 1000.0
            return LiveSnapshot(
                engine=self.engine,
                symbol=self.symbol,
                magic=self.magic,
                bid=self.bid,
                ask=self.ask,
                session_active=self.session_active,
                day_key=self.day_key,
                magic_trend=self.magic_trend,
                is_bull=self.is_bull,
                leg_dir=self.leg_dir,
                day_high=self.day_high if self.day_high != float("-inf") else None,
                day_low=self.day_low if self.day_low != float("inf") else None,
                pending=list(self.pending),
                gap_levels=list(self.gap_levels),
                breakout_levels=list(self.breakout_levels),
                open_legs=list(self.open_legs),
                today_pnl=self.today_pnl,
                floating_pnl=self.floating_pnl,
                tp_count=self.tp_count,
                sl_count=self.sl_count,
                step_count=self.step_count,
                signals_today=self.signals_today,
                last_tick_ts=self.last_tick_ts,
                feed_age_ms=self.feed_age_ms,
                last_m1_lag_ms=self.last_m1_lag_ms,
                decision_ms=self.decision_ms,
                order_rtt_ms=self.order_rtt_ms,
                mt5_connected=self.mt5_connected,
                broker_connected=self.broker_connected,
                account_login=self.account_login,
                error=self.error,
                settings=dict(self.settings),
                updated_at=self.updated_at,
            )

    def snapshot_dict(self) -> dict:
        with self._lock:
            if self._snapshot_cache is not None:
                # refresh feed age cheaply
                d = dict(self._snapshot_cache)
                if self.last_tick_ts is not None:
                    d["feed_age_ms"] = (time.time() - self.last_tick_ts) * 1000.0
                return d
            snap = self.snapshot()
            self._snapshot_cache = snap.to_cache_dict()
            return dict(self._snapshot_cache)
