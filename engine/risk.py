"""Risk gates — max legs, daily loss, pause new arms."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class RiskLimits:
    max_buy_legs: int = 9999
    max_sell_legs: int = 9999
    max_daily_loss: Optional[float] = None  # absolute PnL floor (negative)
    pause_on_stale_feed: bool = True


class RiskGate:
    def __init__(self, limits: Optional[RiskLimits] = None):
        self.limits = limits or RiskLimits()
        self.force_pause_arms: bool = False
        self.reason: Optional[str] = None

    def update_limits(self, **kwargs) -> None:
        for k, v in kwargs.items():
            if hasattr(self.limits, k) and v is not None:
                setattr(self.limits, k, v)

    def allow_new_arms(
        self,
        *,
        feed_age_ms: Optional[float],
        feed_stale_ms: int,
        today_pnl: float,
        engine_paused: bool,
    ) -> bool:
        if engine_paused or self.force_pause_arms:
            self.reason = "paused"
            return False
        if self.limits.pause_on_stale_feed and feed_age_ms is not None:
            if feed_age_ms > feed_stale_ms:
                self.reason = "stale_feed"
                return False
        if self.limits.max_daily_loss is not None and today_pnl <= self.limits.max_daily_loss:
            self.reason = "daily_loss"
            return False
        self.reason = None
        return True

    def allow_side(self, side: int, open_count: int) -> bool:
        cap = self.limits.max_buy_legs if side == 1 else self.limits.max_sell_legs
        return open_count < cap
