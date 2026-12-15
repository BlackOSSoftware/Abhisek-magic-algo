"""Verify strict arms have zero false patterns on recent MT5 M1."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "backtest"), str(ROOT / "shared")]

from engine.arm_signals import strategy_arm_flags
from engine.magic import compute_full
from mt5_data import connect_mt5, fetch_ohlc  # type: ignore
import pandas as pd

assert connect_mt5(), "mt5 fail"
df = fetch_ohlc("XAUUSD", timeframe="M1", bars=500)
df["time"] = pd.to_datetime(df["time"], utc=True)
tm = compute_full(df, cci_period=20, atr_multiplier=1.0, atr_period=5)
buy, sell = strategy_arm_flags(tm)

false = 0
for i in range(len(tm)):
    if buy[i]:
        ok = (
            bool(tm["is_bull"].iloc[i])
            and float(tm["close"].iloc[i]) > float(tm["open"].iloc[i])
            and float(tm["close"].iloc[i]) > float(tm["magic_trend"].iloc[i])
        )
        if not ok:
            false += 1
            print("FALSE BUY", tm["time"].iloc[i], tm["close"].iloc[i], tm["magic_trend"].iloc[i], tm["is_bull"].iloc[i])
    if sell[i]:
        ok = (
            (not bool(tm["is_bull"].iloc[i]))
            and float(tm["close"].iloc[i]) < float(tm["open"].iloc[i])
            and float(tm["close"].iloc[i]) < float(tm["magic_trend"].iloc[i])
        )
        if not ok:
            false += 1
            print("FALSE SELL", tm["time"].iloc[i], tm["close"].iloc[i], tm["magic_trend"].iloc[i], tm["is_bull"].iloc[i])

print("buy_arms", int(buy.sum()), "sell_arms", int(sell.sum()), "false", false)
# compare vs magic cross
cross_b = int(tm["buy_signal"].fillna(False).sum())
cross_s = int(tm["sell_signal"].fillna(False).sum())
print("magic_cross buy/sell", cross_b, cross_s, "(must NOT be used on chart)")
