"""
Trend Magic — full batch (warmup) + O(period) incremental update per closed bar.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

# Allow importing backtest/trend_magic without packaging hassle
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / "backtest") not in sys.path:
    sys.path.insert(0, str(_ROOT / "backtest"))

from trend_magic import cci_fast, sma, trend_magic, true_range  # noqa: E402


@dataclass
class MagicIncremental:
    """Rolling buffers for live M1 closed bars."""

    cci_period: int = 20
    atr_period: int = 5
    atr_multiplier: float = 1.0
    capacity: int = 2048

    high: np.ndarray = field(init=False)
    low: np.ndarray = field(init=False)
    close: np.ndarray = field(init=False)
    tr: np.ndarray = field(init=False)
    times: np.ndarray = field(init=False)

    size: int = 0
    prev_magic: float = float("nan")
    last_magic: float = float("nan")
    last_is_bull: bool = False
    last_step_up: bool = False
    last_step_dn: bool = False

    def __post_init__(self) -> None:
        n = self.capacity
        self.high = np.full(n, np.nan)
        self.low = np.full(n, np.nan)
        self.close = np.full(n, np.nan)
        self.tr = np.full(n, np.nan)
        self.times = np.zeros(n, dtype=np.int64)

    def reset(self) -> None:
        self.size = 0
        self.prev_magic = float("nan")
        self.last_magic = float("nan")
        self.last_is_bull = False
        self.last_step_up = False
        self.last_step_dn = False

    def warmup(self, df: pd.DataFrame) -> None:
        """Load history via full trend_magic then seed buffers."""
        self.reset()
        if df is None or df.empty:
            return
        tm = trend_magic(
            df,
            cci_period=self.cci_period,
            atr_multiplier=self.atr_multiplier,
            atr_period=self.atr_period,
        )
        highs = tm["high"].to_numpy(dtype=float)
        lows = tm["low"].to_numpy(dtype=float)
        closes = tm["close"].to_numpy(dtype=float)
        magics = tm["magic_trend"].to_numpy(dtype=float)
        bulls = tm["is_bull"].to_numpy(dtype=bool)
        times = pd.to_datetime(tm["time"], utc=True)
        unix = (times.astype("int64") // 10**9).to_numpy(dtype=np.int64)

        n = len(tm)
        take = min(n, self.capacity)
        start = n - take
        self.high[:take] = highs[start:]
        self.low[:take] = lows[start:]
        self.close[:take] = closes[start:]
        self.times[:take] = unix[start:]
        # TR for buffer
        tr = true_range(highs[start:], lows[start:], closes[start:])
        self.tr[:take] = tr
        self.size = take

        # last valid magic
        for i in range(n - 1, -1, -1):
            if np.isfinite(magics[i]):
                self.last_magic = float(magics[i])
                self.last_is_bull = bool(bulls[i])
                if i > 0 and np.isfinite(magics[i - 1]):
                    self.prev_magic = float(magics[i - 1])
                    self.last_step_up = magics[i] > magics[i - 1]
                    self.last_step_dn = magics[i] < magics[i - 1]
                break

    def _ensure_capacity(self) -> None:
        if self.size < self.capacity:
            return
        # drop oldest half
        keep = self.capacity // 2
        self.high[:keep] = self.high[self.size - keep : self.size]
        self.low[:keep] = self.low[self.size - keep : self.size]
        self.close[:keep] = self.close[self.size - keep : self.size]
        self.tr[:keep] = self.tr[self.size - keep : self.size]
        self.times[:keep] = self.times[self.size - keep : self.size]
        self.size = keep

    def update_bar(self, *, time_ts: int, open_: float, high: float, low: float, close: float) -> dict:
        """
        Append one closed M1 bar and update Magic O(atr_period + cci_period).
        Returns {magic, is_bull, step_up, step_dn}.
        """
        self._ensure_capacity()
        i = self.size
        prev_close = self.close[i - 1] if i > 0 else close
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        self.high[i] = high
        self.low[i] = low
        self.close[i] = close
        self.tr[i] = tr
        self.times[i] = int(time_ts)
        self.size = i + 1

        need = max(self.cci_period, self.atr_period)
        if self.size < need:
            self.last_step_up = False
            self.last_step_dn = False
            return {
                "magic": self.last_magic,
                "is_bull": self.last_is_bull,
                "step_up": False,
                "step_dn": False,
            }

        # ATR = SMA(TR, atr_period) at tip
        atr = float(np.mean(self.tr[self.size - self.atr_period : self.size]))
        # CCI on close window
        window = self.close[self.size - self.cci_period : self.size]
        mean = float(window.mean())
        mad = float(np.mean(np.abs(window - mean)))
        cci = float("nan") if mad == 0 else (close - mean) / (0.015 * mad)

        up_t = low - atr * self.atr_multiplier
        down_t = high + atr * self.atr_multiplier
        prev = self.last_magic

        if not np.isfinite(cci) or not np.isfinite(atr):
            self.last_step_up = False
            self.last_step_dn = False
            return {
                "magic": self.last_magic,
                "is_bull": self.last_is_bull,
                "step_up": False,
                "step_dn": False,
            }

        if cci >= 0:
            val = up_t if not np.isfinite(prev) else (prev if up_t < prev else up_t)
            is_bull = True
        else:
            val = down_t if not np.isfinite(prev) else (prev if down_t > prev else down_t)
            is_bull = False

        step_up = np.isfinite(prev) and val > prev
        step_dn = np.isfinite(prev) and val < prev
        self.prev_magic = prev
        self.last_magic = float(val)
        self.last_is_bull = bool(is_bull)
        self.last_step_up = bool(step_up)
        self.last_step_dn = bool(step_dn)
        return {
            "magic": self.last_magic,
            "is_bull": self.last_is_bull,
            "step_up": self.last_step_up,
            "step_dn": self.last_step_dn,
        }


def compute_full(df: pd.DataFrame, **kwargs) -> pd.DataFrame:
    return trend_magic(df, **kwargs)
