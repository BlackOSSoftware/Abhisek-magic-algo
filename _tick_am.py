import json
import sqlite3
import urllib.request
from datetime import datetime, timezone, timedelta

IST = timezone(timedelta(hours=5, minutes=30))
cs = json.loads(
    urllib.request.urlopen(
        "http://127.0.0.1:8000/live/chart/tail?bars=80&timeframe=M1", timeout=30
    ).read()
)["candles"]
print("=== chart markers since 06:00 ===")
for c in cs:
    hm = datetime.fromtimestamp(int(c["time"]), tz=timezone.utc).astimezone(IST).strftime("%H:%M")
    if hm < "06:00":
        continue
    flags = []
    if c.get("buy_signal"):
        flags.append("BUY")
    if c.get("sell_signal"):
        flags.append("SELL")
    if c.get("exit_buy"):
        flags.append("EXIT_B")
    if c.get("exit_sell"):
        flags.append("EXIT_S")
    if c.get("tp_buy"):
        flags.append("B_TG")
    if c.get("tp_sell"):
        flags.append("S_TG")
    if flags:
        print(hm, flags, "H", c.get("high"), "L", c.get("low"), "bull", c.get("is_bull"))

con = sqlite3.connect("data/live.db")
print("=== latest signals ===")
for r in con.execute(
    "select id, ts, side, level, status from signals order by id desc limit 5"
):
    t = datetime.fromtimestamp(float(r[1]), tz=timezone.utc).astimezone(IST).strftime("%H:%M:%S")
    print(r[0], t, r[2], r[3], r[4])
print("=== latest events ===")
for r in con.execute(
    "select id, ts, kind, payload_json from events order by id desc limit 8"
):
    t = datetime.fromtimestamp(float(r[1]), tz=timezone.utc).astimezone(IST).strftime("%H:%M:%S")
    print(r[0], t, r[2], (r[3] or "")[:120])
con.close()

st = json.loads(urllib.request.urlopen("http://127.0.0.1:8000/live/status", timeout=20).read())
print(
    "status",
    st.get("engine"),
    "session",
    st.get("session_active"),
    "pending",
    st.get("pending"),
    "legs",
    st.get("open_legs"),
)
