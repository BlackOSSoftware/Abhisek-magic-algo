"""Dry-run Cross Break mode on live chart data (no orders)."""
from __future__ import annotations

import sys

from _audit_mtf_signals import IST, load_df
from engine.arm_signals import strategy_arm_flags

tf = sys.argv[1] if len(sys.argv) > 1 else "M15"
df = load_df(tf, bars=400)
buy, sell, exb, exs, tpb, tps = strategy_arm_flags(df, profit_target=5.0, strategy_mode="cross_break")
for i, r in df.iterrows():
    tags = [n for n, a in (("BUY", buy), ("SELL", sell), ("EXIT_B(SL)", exb), ("EXIT_S(SL)", exs),
                           ("B_TG", tpb), ("S_TG", tps)) if a[i]]
    if not tags:
        continue
    t = r["time"].tz_convert(IST).strftime("%m-%d %H:%M")
    pm = df["magic_trend"].iloc[i - 1] if i else float("nan")
    print(f"{t} {tags} O{r.open:.2f} H{r.high:.2f} L{r.low:.2f} C{r.close:.2f} "
          f"M{r.magic_trend:.2f} prevM{pm:.2f} {'blue' if r.is_bull else 'red'}")
