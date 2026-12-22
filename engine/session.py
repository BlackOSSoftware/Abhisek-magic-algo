"""IST session helpers for the live engine."""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT / "shared") not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared.timezone_utils import IST, format_ist, in_ist_session, to_ist  # noqa: E402


def ist_day_key(t: Any, broker_offset_hours: float = 0.0) -> str:
    return to_ist(t, broker_offset_hours).strftime("%Y-%m-%d")


def session_active(
    t: Any,
    start_hour: int,
    start_minute: int,
    end_hour: int,
    end_minute: int,
    broker_offset_hours: float = 0.0,
) -> bool:
    return in_ist_session(
        t,
        start_hour=start_hour,
        end_hour=end_hour,
        start_minute=start_minute,
        end_minute=end_minute,
        broker_utc_offset_hours=broker_offset_hours,
    )


def now_ist() -> datetime:
    return datetime.now(tz=IST)


def detect_broker_session(df: Any) -> tuple[str, str] | None:
    """
    Detect daily open/close HH:MM (MT5 server clock) from recent M1 bars.

    Groups bars by MT5 calendar day, keeps full trading days (>= 600 M1 bars),
    and returns the most common (first_bar_HH:MM, last_bar_HH:MM).
    """
    if df is None or len(df) == 0 or "time" not in df.columns:
        return None
    from collections import Counter

    by_day: dict[str, list[datetime]] = {}
    for raw_t in df["time"]:
        dt_val = to_ist(raw_t, 0.0)
        by_day.setdefault(dt_val.strftime("%Y-%m-%d"), []).append(dt_val)

    days = sorted(by_day.keys())
    if len(days) < 2:
        return None
    # Skip the latest (potentially partial today) day; keep full trading days
    pairs: list[tuple[str, str]] = []
    for day in days[:-1]:
        ts = by_day[day]
        if len(ts) < 600:
            continue
        pairs.append((ts[0].strftime("%H:%M"), ts[-1].strftime("%H:%M")))
    if not pairs:
        return None
    return Counter(pairs).most_common(1)[0][0]


__all__ = [
    "ist_day_key",
    "session_active",
    "now_ist",
    "format_ist",
    "to_ist",
    "IST",
    "detect_broker_session",
]
