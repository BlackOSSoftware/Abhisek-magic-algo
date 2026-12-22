"""
MT5 bar time → true UTC → IST.

Bug fixed: many brokers' MT5 bars are NOT true UTC (often server GMT+2/+3
stored as unix). Treating them as UTC then +5:30 IST made chart ~2h ahead
(e.g. real 14:30 IST showed 16:30).

We detect shift vs wall-clock and correct timestamps once to true UTC.
Display IST = true UTC + 05:30.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import pandas as pd

IST = timezone(timedelta(hours=5, minutes=30))
UTC = timezone.utc


def detect_mt5_server_utc_offset_hours(symbol: Optional[str] = None) -> float:
    """
    Compare latest M1 bar open to PC UTC now.

    If MT5 bar unix is 2 hours ahead of real UTC → return -2.0
    (hours to ADD to MT5 timestamps to get true UTC).
    """
    try:
        import MetaTrader5 as mt5
        import time as _time

        if mt5.terminal_info() is None:
            return 0.0

        tf = mt5.TIMEFRAME_M1
        names = []
        if symbol:
            names.append(symbol)
        names.extend(["EURUSD", "XAUUSD", "GOLD.i#", "GBPUSD", "USDJPY"])

        rates = None
        for name in names:
            info = mt5.symbol_info(name)
            if info is None:
                continue
            mt5.symbol_select(name, True)
            rates = mt5.copy_rates_from_pos(name, tf, 0, 5)
            if rates is not None and len(rates) > 0:
                break

        if rates is None or len(rates) == 0:
            return 0.0

        # Use last closed-ish bar open (second last if available) to avoid
        # forming-bar edge noise; still OK with last
        bar_open = int(rates[-1]["time"])
        now = float(_time.time())
        # Bar open should not be far in the future vs true UTC
        delta_sec = bar_open - now
        # Round to nearest hour (broker offsets are whole hours)
        hours_ahead = round(delta_sec / 3600.0)
        if abs(hours_ahead) > 14:
            return 0.0
        # If bars are ahead by N hours, ADD -N to correct to UTC
        return float(-hours_ahead)
    except Exception:
        return 0.0


def correct_times_to_utc(df: pd.DataFrame, offset_hours: float) -> pd.DataFrame:
    """Shift dataframe `time` column so values are true UTC."""
    if not offset_hours or df is None or df.empty or "time" not in df.columns:
        return df
    out = df.copy()
    out["time"] = pd.to_datetime(out["time"]) + pd.Timedelta(hours=float(offset_hours))
    # preserve attrs
    if hasattr(df, "attrs"):
        out.attrs.update(dict(df.attrs))
    return out


def to_utc_aware(
    t: Any,
    broker_utc_offset_hours: float = 0.0,
) -> datetime:
    if isinstance(t, pd.Timestamp):
        dt = t.to_pydatetime()
    elif isinstance(t, datetime):
        dt = t
    elif isinstance(t, (int, float)):
        dt = datetime.fromtimestamp(float(t), tz=UTC)
        if broker_utc_offset_hours:
            dt = dt + timedelta(hours=broker_utc_offset_hours)
        return dt
    else:
        dt = pd.Timestamp(t).to_pydatetime()

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
        if broker_utc_offset_hours:
            dt = dt + timedelta(hours=broker_utc_offset_hours)
    else:
        dt = dt.astimezone(UTC)
        if broker_utc_offset_hours:
            dt = dt + timedelta(hours=broker_utc_offset_hours)
    return dt


def to_ist(t: Any, broker_utc_offset_hours: float = 0.0) -> datetime:
    """Return timestamp in MT5 server clock (no IST +05:30 shift)."""
    return to_utc_aware(t, broker_utc_offset_hours)


def format_ist(t: Any, broker_utc_offset_hours: float = 0.0) -> str:
    dt = to_ist(t, broker_utc_offset_hours)
    return dt.strftime("%Y-%m-%d %H:%M MT5")


def in_ist_session(
    t: Any,
    start_hour: int = 6,
    end_hour: int = 22,
    broker_utc_offset_hours: float = 0.0,
    start_minute: int = 0,
    end_minute: int = 0,
) -> bool:
    """True if time is inside [start, end) IST. Wraps midnight when end <= start."""
    ist = to_ist(t, broker_utc_offset_hours)
    minutes = ist.hour * 60 + ist.minute
    start_m = int(start_hour) * 60 + int(start_minute)
    end_m = int(end_hour) * 60 + int(end_minute)
    if start_m == end_m:
        return False
    if start_m < end_m:
        return start_m <= minutes < end_m
    return minutes >= start_m or minutes < end_m
