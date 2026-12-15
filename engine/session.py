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


__all__ = ["ist_day_key", "session_active", "now_ist", "format_ist", "to_ist", "IST"]
