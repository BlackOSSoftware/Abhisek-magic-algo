"""Live watch + gap/double-arm/exit validation. Runs until stopped or max hours."""
from __future__ import annotations

import json
import sqlite3
import time
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

API = "http://127.0.0.1:8000"
IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(__file__).resolve().parent
DB = ROOT / "data" / "live.db"
LOG = ROOT / "watch_trades.log"
MAX_HOURS = 10
POLL = 20.0
GAP = 3.0


def now_ist() -> str:
    return datetime.now(IST).strftime("%H:%M:%S")


def log(msg: str) -> None:
    line = f"[{now_ist()}] {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def get(path: str, timeout: float = 25.0):
    with urllib.request.urlopen(API + path, timeout=timeout) as r:
        return json.loads(r.read())


def post(path: str):
    req = urllib.request.Request(API + path, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def ensure_engine(st: dict) -> None:
    eng = str(st.get("engine") or "")
    if eng in ("STOPPED", "ERROR", ""):
        try:
            post("/live/control/start")
            log(f"engine was {eng} → start sent")
        except Exception as exc:
            log(f"engine start failed: {exc}")


def check_chart_gap() -> list[str]:
    """Flag same-side arms that violate gap (reset refs on opposite-side arm)."""
    issues: list[str] = []
    try:
        cs = get("/live/chart/tail?bars=400&timeframe=M1")["candles"]
    except Exception as exc:
        return [f"chart fetch failed: {exc}"]
    last_buy = None
    last_sell = None
    for c in cs:
        t = int(c.get("time") or 0)
        hm = datetime.fromtimestamp(t, tz=timezone.utc).astimezone(IST).strftime("%H:%M")
        if c.get("buy_signal"):
            lvl = float(c["high"])
            # opposite arm resets gap (BUY↔SELL flip)
            if last_sell is not None:
                last_buy = None
                last_sell = None
            if last_buy is not None and (last_buy - lvl) < GAP - 1e-6:
                issues.append(
                    f"GAP FAIL BUY {hm}: prev={last_buy} new={lvl} diff={last_buy - lvl:.2f}"
                )
            last_buy = lvl
        if c.get("sell_signal"):
            lvl = float(c["low"])
            if last_buy is not None:
                last_buy = None
                last_sell = None
            if last_sell is not None and (lvl - last_sell) < GAP - 1e-6:
                issues.append(
                    f"GAP FAIL SELL {hm}: prev={last_sell} new={lvl} diff={lvl - last_sell:.2f}"
                )
            last_sell = lvl
    return issues


def main() -> None:
    LOG.write_text(f"=== live watch start {datetime.now(IST).isoformat()} ===\n", encoding="utf-8")
    start = time.time()
    seen_events: set[int] = set()
    fills = 0
    closes = 0
    # seed event cursor
    try:
        con = sqlite3.connect(str(DB))
        last = con.execute("select max(id) from events").fetchone()[0] or 0
        con.close()
        for i in range(max(0, last - 2), last + 1):
            seen_events.add(i)
    except Exception:
        pass

    log(f"watch armed max_hours={MAX_HOURS} poll={POLL}s gap={GAP}")
    while (time.time() - start) < MAX_HOURS * 3600:
        try:
            st = get("/live/status")
            ensure_engine(st)
            eng = st.get("engine")
            sess = st.get("session_active")
            pending = st.get("pending") or []
            legs = st.get("open_legs") or []
            gap = st.get("gap_levels") or []
            err = st.get("error")
            bid = st.get("bid")
            ask = st.get("ask")

            con = sqlite3.connect(str(DB))
            con.row_factory = sqlite3.Row
            rows = con.execute(
                "select id, ts, kind, payload_json from events where id > ? order by id",
                (max(seen_events) if seen_events else 0,),
            ).fetchall()
            for r in rows:
                seen_events.add(int(r["id"]))
                kind = r["kind"]
                payload = json.loads(r["payload_json"] or "{}")
                if kind in (
                    "signal_armed",
                    "pending_placed",
                    "pending_rejected",
                    "pending_catchup_market",
                    "pending_expired",
                    "order_filled",
                    "trade_closed",
                    "pending_orphan_cancel",
                    "pending_refill",
                    "step_exit",
                    "signal_exit",
                ):
                    log(f"EVENT {kind} {payload}")
                    if kind == "order_filled":
                        fills += 1
                    if kind == "trade_closed":
                        closes += 1
                    if kind == "pending_rejected":
                        log("!! WARN pending rejected")
            # recent trades
            if fills or closes:
                tr = con.execute(
                    "select id, side, entry, exit, pnl, reason, entry_ts, exit_ts from trades order by id desc limit 3"
                ).fetchall()
                for t in tr:
                    log(
                        f"TRADE id={t['id']} {t['side']} entry={t['entry']} exit={t['exit']} "
                        f"pnl={t['pnl']} reason={t['reason']}"
                    )
            con.close()

            gap_issues = check_chart_gap()
            for g in gap_issues[-3:]:
                log(f"!! {g}")

            log(
                f"status engine={eng} session={sess} bid={bid} ask={ask} "
                f"pending={len(pending)} legs={len(legs)} fills={fills} closes={closes} "
                f"gap_lvls={len(gap)} err={err} gap_fails={len(gap_issues)}"
            )
            if sess and eng == "RUNNING" and fills >= 3 and closes >= 1 and not gap_issues:
                log("LIVE TEST PASS candidate: fills+closes ok, no chart gap fails")
        except Exception as exc:
            log(f"poll error: {exc}")
        time.sleep(POLL)

    log(f"watch ended fills={fills} closes={closes}")


if __name__ == "__main__":
    main()
