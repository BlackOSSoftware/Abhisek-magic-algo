import json
import urllib.request

urllib.request.urlopen(
    urllib.request.Request("http://127.0.0.1:8000/live/control/start", method="POST"),
    timeout=30,
).read()

cs = json.loads(
    urllib.request.urlopen(
        "http://127.0.0.1:8000/live/chart/tail?bars=300&timeframe=M1", timeout=30
    ).read()
)["candles"]

buys = [c for c in cs if c.get("buy_signal")]
sells = [c for c in cs if c.get("sell_signal")]
print("buy_signals", len(buys), "sell_signals", len(sells), "total", len(buys) + len(sells))

# Check consecutive same-side arm levels respect gap (default 3)
GAP = 3.0
bad = 0


def check(side_rows, side):
    global bad
    prev = None
    for c in side_rows:
        level = c["high"] if side == "BUY" else c["low"]
        if prev is not None:
            ok = (prev - level) >= GAP - 1e-6 if side == "BUY" else (level - prev) >= GAP - 1e-6
            if not ok:
                bad += 1
                print("GAP FAIL", side, "prev", prev, "level", level, "diff", abs(prev - level))
        prev = level


check(buys, "BUY")
check(sells, "SELL")
print("gap_violations", bad)
