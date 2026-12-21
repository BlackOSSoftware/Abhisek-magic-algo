import json, urllib.request
from datetime import datetime, timezone, timedelta
import pandas as pd
from engine.arm_signals import strategy_arm_flags
IST = timezone(timedelta(hours=5, minutes=30))
# compare API candle flags at mismatch times
raw = json.loads(urllib.request.urlopen("http://127.0.0.1:8000/live/chart/tail?bars=800&timeframe=M15", timeout=60).read())
df = pd.DataFrame([{
    "time": pd.Timestamp(int(c["time"]), unit="s", tz="UTC"),
    "open": c["open"], "high": c["high"], "low": c["low"], "close": c["close"],
    "magic_trend": c["magic_trend"],
    "is_bull": c.get("is_bull", c["close"] >= c["magic_trend"]),
} for c in (raw.get("candles") or []) if c.get("magic_trend") is not None])
buy,sell,exb,exs,tpb,tps = strategy_arm_flags(df, reentry_gap=3.0, pending_expire_bars=1, profit_target=15.0)
# also try profit_target=5
b2,s2,_,_,_,_ = strategy_arm_flags(df, reentry_gap=3.0, pending_expire_bars=1, profit_target=5.0)
for c in raw.get("candles") or []:
    if c.get("magic_trend") is None: continue
    dt = datetime.fromtimestamp(int(c["time"]), IST)
    if dt.strftime("%Y-%m-%d %H:%M") != "2026-12-16 06:45": continue
    print("API candle", c.get("sell_signal"), c.get("buy_signal"), c.get("tp_sell"), "C", c["close"], "M", c["magic_trend"], "bull", c.get("is_bull"))
# find index
for i,r in df.iterrows():
    if r["time"].tz_convert(IST).strftime("%Y-%m-%d %H:%M")=="2026-12-16 06:45":
        print("local pt15 sell", bool(sell[i]), "pt5 sell", bool(s2[i]), "buy", bool(buy[i]))
        print("prev/next local sells", [(df.loc[j,"time"].tz_convert(IST).strftime("%H:%M"), bool(sell[j]), bool(s2[j])) for j in range(max(0,i-2), min(len(df),i+3))])
