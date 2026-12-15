"""
Trend Magic indicator — Python port of TradingView Pine Script v4.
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
    """CCI with mean absolute deviation — vectorized sliding windows."""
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
