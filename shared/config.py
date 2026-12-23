"""Env / YAML-free settings — pydantic, atomic swap friendly."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:
    pass


def _parse_hhmm(value: str, default_h: int, default_m: int) -> tuple[int, int]:
    try:
        parts = value.strip().split(":")
        return int(parts[0]), int(parts[1]) if len(parts) > 1 else 0
    except Exception:
        return default_h, default_m


ALLOWED_TIMEFRAMES = ("M1", "M15")


def timeframe_seconds(tf: str) -> int:
    mapping = {
        "M1": 60,
        "M5": 300,
        "M15": 900,
        "M30": 1800,
        "H1": 3600,
        "H4": 14400,
        "D1": 86400,
    }
    return int(mapping.get(str(tf or "M1").upper().strip(), 60))


class Settings(BaseModel):
    strategy_name: str = "Trend Magic M1"
    # Chart + live arms run on this MT5 timeframe (same Magic indicator)
    timeframe: str = "M1"
    # trend_break = colour candle on Magic side → bar break
    strategy_mode: str = "trend_break"
    mt5_path: Optional[str] = None
    symbol: str = "XAUUSD"
    magic: int = 26041501
    # Legacy shared lot — kept in sync with buy_lot for older paths
    lot: float = 0.01
    buy_lot: float = 0.01
    sell_lot: float = 0.01
    reentry_gap: float = 3.0
    profit_target: float = 15.0
    # Auto-stop engine when today's SYSTEM profit (excludes MANUAL closes) reaches this ($); 0 = OFF
    daily_profit_target: float = 0.0
    # Armed stop dies after this many strategy-TF bars if not filled (1 = next bar only)
    pending_expire_bars: int = 1
    point_value: float = 100.0
    session_mode: str = "auto"  # "auto" (MT5 broker open/close) | "manual"
    session_start: str = "06:00"
    session_end: str = "00:30"
    # Soft caps only — UI no longer exposes these; keep high for "unlimited" stacking
    max_buy_legs: int = 9999
    max_sell_legs: int = 9999
    buy_enable: bool = True
    sell_enable: bool = True
    # SL modes: day_extreme | manual (manual = points from entry, not absolute price)
    buy_sl_mode: str = "day_extreme"
    sell_sl_mode: str = "day_extreme"
    buy_sl_manual: Optional[float] = None  # points when buy_sl_mode=manual
    sell_sl_manual: Optional[float] = None  # points when sell_sl_mode=manual
    # TP modes: fixed_points | manual_price
    tp_mode: str = "fixed_points"
    tp_manual_price: Optional[float] = None
    # Indicator (fixed in FE, editable in backend if needed)
    cci_period: int = 20
    atr_period: int = 5
    atr_multiplier: float = 1.0
    # Ops
    redis_url: Optional[str] = None
    db_path: str = "./data/live.db"
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    engine_poll_ms: int = 50
    feed_stale_ms: int = 5000
    sim_mode: bool = False
    # Algo OFF behaviour
    off_cancel_pending: bool = True
    off_close_positions: bool = False
    # Strategy mode switched (classic ↔ trend_break)
    mode_change_cancel_pending: bool = True
    mode_change_close_positions: bool = False
    # BUY or SELL side turned OFF — applies to that side's orders only
    side_off_cancel_pending: bool = True
    side_off_close_positions: bool = False
    auto_reconnect_mt5: bool = True
    auto_restart_engine: bool = False
    start_on_boot: bool = False

    @property
    def session_start_hm(self) -> tuple[int, int]:
        return _parse_hhmm(self.session_start, 6, 0)

    @property
    def session_end_hm(self) -> tuple[int, int]:
        return _parse_hhmm(self.session_end, 0, 30)

    def to_public_dict(self) -> dict[str, Any]:
        return self.model_dump()


def load_settings_from_env() -> Settings:
    sh, sm = _parse_hhmm(os.getenv("SESSION_START", "06:00"), 6, 0)
    eh, em = _parse_hhmm(os.getenv("SESSION_END", "00:30"), 0, 30)
    tf = (os.getenv("TIMEFRAME", "M1") or "M1").upper().strip()
    if tf not in ALLOWED_TIMEFRAMES:
        tf = "M1"
    return Settings(
        timeframe=tf,
        mt5_path=os.getenv("MT5_PATH") or None,
        symbol=os.getenv("SYMBOL", "XAUUSD"),
        magic=int(os.getenv("MAGIC", "26041501")),
        lot=float(os.getenv("LOT", "0.01")),
        buy_lot=float(os.getenv("BUY_LOT", os.getenv("LOT", "0.01"))),
        sell_lot=float(os.getenv("SELL_LOT", os.getenv("LOT", "0.01"))),
        reentry_gap=float(os.getenv("REENTRY_GAP", "3.0")),
        profit_target=float(os.getenv("PROFIT_TARGET", "15.0")),
        pending_expire_bars=int(os.getenv("PENDING_EXPIRE_BARS", "1")),
        point_value=float(os.getenv("POINT_VALUE", "100.0")),
        session_start=f"{sh:02d}:{sm:02d}",
        session_end=f"{eh:02d}:{em:02d}",
        max_buy_legs=int(os.getenv("MAX_BUY_LEGS", "9999")),
        max_sell_legs=int(os.getenv("MAX_SELL_LEGS", "9999")),
        buy_enable=os.getenv("BUY_ENABLE", "true").lower() in ("1", "true", "yes"),
        sell_enable=os.getenv("SELL_ENABLE", "true").lower() in ("1", "true", "yes"),
        redis_url=os.getenv("REDIS_URL") or None,
        db_path=os.getenv("DB_PATH", "./data/live.db"),
        api_host=os.getenv("API_HOST", "127.0.0.1"),
        api_port=int(os.getenv("API_PORT", "8000")),
        engine_poll_ms=int(os.getenv("ENGINE_POLL_MS", "50")),
        feed_stale_ms=int(os.getenv("FEED_STALE_MS", "5000")),
        sim_mode=os.getenv("SIM_MODE", "false").lower() in ("1", "true", "yes"),
    )


@lru_cache(maxsize=1)
def load_settings() -> Settings:
    return load_settings_from_env()


def reload_settings() -> Settings:
    load_settings.cache_clear()
    return load_settings()


def ensure_data_dir(settings: Settings) -> Path:
    p = Path(settings.db_path).parent
    p.mkdir(parents=True, exist_ok=True)
    return p
