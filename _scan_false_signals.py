import datetime
import json
import urllib.request
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def ist(ts: int) -> str:
    return (
        datetime.datetime.fromtimestamp(int(ts), tz=datetime.timezone.utc)
        .astimezone(IST)
        .strftime("%H:%M")
    )


r = urllib.request.urlopen(
    "http://127.0.0.1:8000/live/chart/tail?bars=200&timeframe=M1", timeout=15
)
cs = json.loads(r.read()).get("candles") or []
print(f"candles={len(cs)}")

false = 0
ok = 0
print("\nAll BUY/SELL arms after fix:\n")
for c in cs:
    if not (c.get("buy_signal") or c.get("sell_signal")):
        continue
    t = ist(c["time"])
    m = c.get("magic_trend")
    bull = c.get("is_bull")
    cl = c["close"]
    o = c["open"]
    if c.get("buy_signal"):
        issues = []
        if bull is not True:
            issues.append("not bull Magic")
        if not (cl > o):
            issues.append("not green")
        if m is None or not (cl > float(m)):
            issues.append("close not above magic")
        tag = "FALSE" if issues else "OK"
        if issues:
            false += 1
        else:
            ok += 1
        print(f"{tag:5} BUY  {t} close={cl:.2f} magic={m} bull={bull} {issues}")
    if c.get("sell_signal"):
        issues = []
        if bull is not False:
            issues.append("not bear Magic")
        if not (cl < o):
            issues.append("not red")
        if m is None or not (cl < float(m)):
            issues.append("close not below magic")
        tag = "FALSE" if issues else "OK"
        if issues:
            false += 1
        else:
            ok += 1
        print(f"{tag:5} SELL {t} close={cl:.2f} magic={m} bull={bull} {issues}")

print(f"\nSUMMARY ok={ok} false={false}")
