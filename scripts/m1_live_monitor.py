"""Live M1 monitor: compare engine signals/trades/open legs with chart markers."""
import datetime
import json
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:8000"
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=15) as r:
        return json.loads(r.read().decode())


def hm(ts):
    return datetime.datetime.fromtimestamp(int(ts), IST).strftime("%H:%M:%S")


def snapshot(since_ts):
    st = get("/live/status")
    tf = st.get("settings", {}).get("timeframe")
    cs = get("/live/chart/tail?bars=200&timeframe=M1")["candles"]
    by_t = {c["time"]: c for c in cs}
    sigs = [s for s in get("/live/signals")["signals"] if int(s.get("bar_ts") or 0) >= since_ts]
    trades = [t for t in get("/live/trades")["trades"] if int(t.get("exit_ts") or 0) >= since_ts]
    evs = [e for e in get("/live/events?limit=80")["events"] if int(e.get("ts") or 0) >= since_ts]
    return st, tf, cs, by_t, sigs, trades, evs


def main():
    minutes = float(sys.argv[1]) if len(sys.argv) > 1 else 10
    start = int(time.time()) - 60
    end = time.time() + minutes * 60
    seen = set()
    while time.time() < end:
        try:
            st, tf, cs, by_t, sigs, trades, evs = snapshot(start)
        except Exception as exc:
            print("ERR", exc, flush=True)
            time.sleep(5)
            continue
        last = cs[-1]
        legs = st.get("open_legs") or []
        print(
            f"[{datetime.datetime.now(IST).strftime('%H:%M:%S')}] tf={tf} bar={hm(last['time'])} "
            f"C={last['close']} M={last.get('magic_trend')} legs="
            + ",".join(f"{l['side']}@{l['entry']}" for l in legs)
            + f" pending={st.get('pending')}",
            flush=True,
        )
        for c in cs:
            if c["time"] < start:
                continue
            flags = [k for k in ("buy_signal", "sell_signal", "exit_buy", "exit_sell", "tp_buy", "tp_sell") if c.get(k)]
            key = ("chart", c["time"], tuple(flags))
            if flags and key not in seen:
                seen.add(key)
                print(f"   CHART  {hm(c['time'])} {flags}", flush=True)
        for s in sigs:
            key = ("sig", s["id"], s["status"])
            if key in seen:
                continue
            seen.add(key)
            c = by_t.get(int(s["bar_ts"]))
            mark = None
            if c:
                mark = c["buy_signal"] if s["side"] == "BUY" else c["sell_signal"]
            ok = "OK" if (s["status"] != "FILLED" or mark) else "MISSING-ON-CHART"
            print(f"   SIGNAL #{s['id']} {s['side']} {s['status']} bar={hm(s['bar_ts'])} lvl={s['level']} chart={mark} {ok}", flush=True)
        for t in trades:
            key = ("trade", t["id"])
            if key in seen:
                continue
            seen.add(key)
            print(f"   CLOSED {t['side']} entry={t['entry']} exit={t['exit']} pnl={t['pnl']} reason={t['reason']}", flush=True)
        for e in evs:
            key = ("ev", e["id"])
            if key in seen:
                continue
            seen.add(key)
            if e["kind"] in ("signal_armed", "order_filled", "trade_closed", "fill", "pending_placed", "engine_error", "timeframe_changed", "signal_closed", "pending_cancelled", "pending_expired"):
                print(f"   EVENT  {hm(e['ts'])} {e['kind']} {json.dumps(e.get('payload'))[:200]}", flush=True)
        time.sleep(15)


if __name__ == "__main__":
    main()
