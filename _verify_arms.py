"""Verify arms match STEP/FLAT doc rules on recent MT5 M1."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "backtest"), str(ROOT / "shared")]

from engine.arm_signals import decide_arm, strategy_arm_flags, update_leg_dir
from engine.magic import compute_full
from mt5_data import connect_mt5, fetch_ohlc  # type: ignore
import numpy as np
import pandas as pd

assert connect_mt5(), "mt5 fail"
df = fetch_ohlc("XAUUSD", timeframe="M1", bars=500)
df["time"] = pd.to_datetime(df["time"], utc=True)
tm = compute_full(df, cci_period=20, atr_multiplier=1.0, atr_period=5)
buy, sell, *_ = strategy_arm_flags(tm)

opens = tm["open"].to_numpy(dtype=float)
highs = tm["high"].to_numpy(dtype=float)
closes = tm["close"].to_numpy(dtype=float)
magic = tm["magic_trend"].to_numpy(dtype=float)
bulls = tm["is_bull"].fillna(False).to_numpy(dtype=bool)
prev_magic = np.concatenate(([np.nan], magic[:-1]))
step_up = np.isfinite(magic) & np.isfinite(prev_magic) & (magic > prev_magic)
step_dn = np.isfinite(magic) & np.isfinite(prev_magic) & (magic < prev_magic)
lows = tm["low"].to_numpy(dtype=float)
prev_high = np.concatenate(([np.nan], highs[:-1]))
prev_low = np.concatenate(([np.nan], lows[:-1]))
green_break = (closes > opens) & (highs > prev_high)
red = (closes < opens) & (lows < prev_low)

false = 0
leg_dir = 0
for i in range(len(tm)):
    leg_dir = update_leg_dir(leg_dir, bool(step_up[i]), bool(step_dn[i]))
    side = decide_arm(
        leg_dir=leg_dir,
        step_up=bool(step_up[i]),
        step_dn=bool(step_dn[i]),
        is_bull=bool(bulls[i]),
        green_break=bool(green_break[i]),
        red=bool(red[i]),
        close=float(closes[i]),
        magic=float(magic[i]) if magic[i] == magic[i] else float("nan"),
    )
    if buy[i] and side != 1:
        false += 1
        print("FALSE BUY flag", tm["time"].iloc[i])
    if sell[i] and side != -1:
        false += 1
        print("FALSE SELL flag", tm["time"].iloc[i])
    # armed flags already gap-filtered; decide_arm alone may be True more often

print("buy_arms", int(buy.sum()), "sell_arms", int(sell.sum()), "flag_vs_decide mismatches", false)
cross_b = int(tm["buy_signal"].fillna(False).sum())
cross_s = int(tm["sell_signal"].fillna(False).sum())
print("magic_cross buy/sell", cross_b, cross_s, "(must NOT be used on chart)")
