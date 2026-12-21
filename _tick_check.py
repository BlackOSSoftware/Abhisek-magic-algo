import json
import sqlite3
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
st = json.loads(urllib.request.urlopen("http://127.0.0.1:8000/live/status", timeout=20).read())
if st.get("engine") in ("STOPPED", "ERROR", None, ""):
    urllib.request.urlopen(
        urllib.request.Request("http://127.0.0.1:8000/live/control/start", method="POST"),
        timeout=30,
    ).read()
    st = json.loads(urllib.request.urlopen("http://127.0.0.1:8000/live/status", timeout=20).read())

print(
    datetime.now(IST).strftime("%H:%M:%S"),
    "engine",
    st.get("engine"),
    "session",
    st.get("session_active"),
    "mt5",
    st.get("mt5_connected"),
)
print("pending", st.get("pending"), "legs", st.get("open_legs"))
print("bid/ask", st.get("bid"), st.get("ask"), "pnl", st.get("today_pnl"), "err", st.get("error"))
print("gap", st.get("gap_levels"))

con = sqlite3.connect("data/live.db")
con.row_factory = sqlite3.Row
rows = con.execute(
    "select id, ts, kind, payload_json from events order by id desc limit 20"
).fetchall()
for r in rows[::-1]:
    t = datetime.fromtimestamp(float(r["ts"]), tz=timezone.utc).astimezone(IST).strftime("%H:%M:%S")
    if t >= "05:55":
        print("EVT", t, r["kind"], (r["payload_json"] or "")[:140])
con.close()

for L in Path("watch_trades.log").read_text(encoding="utf-8").strip().splitlines()[-5:]:
    print(L)
