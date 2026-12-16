"""Watch live fills/arms for up to 10 trades or max_minutes. Logs misses."""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests

API = "http://127.0.0.1:8000"
IST = timezone(timedelta(hours=5, minutes=30))
DB = Path(__file__).resolve().parent / "data" / "live.db"
MAX_FILLS = 10
MAX_MINUTES = 120
POLL = 5.0


def ist(ts: int) -> str:
    try:
        return datetime.fromtimestamp(int(ts), IST).strftime("%H:%M:%S")
    except Exception:
        return str(ts)


def main() -> None:
    start = time.time()
    seen_ids: set[int] = set()
    fills = 0
    print(f"watch start {datetime.now(IST).strftime('%H:%M:%S')} max_fills={MAX_FILLS}")
    while fills < MAX_FILLS and (time.time() - start) < MAX_MINUTES * 60:
        try:
            st = requests.get(f"{API}/live/status", timeout=8).json()
            eng = st.get("engine")
            pending = st.get("pending") or []
            legs = st.get("open_legs") or []
            con = sqlite3.connect(str(DB))
            con.row_factory = sqlite3.Row
            rows = con.execute(
                "select id, ts, kind, payload_json from events where id > ? order by id",
                (max(seen_ids) if seen_ids else 0,),
            ).fetchall()
            # also seed last id
            if not seen_ids:
                last = con.execute("select max(id) from events").fetchone()[0] or 0
                for i in range(max(0, last - 5), last + 1):
                    seen_ids.add(i)
                rows = []
            for r in rows:
                seen_ids.add(int(r["id"]))
                p = json.loads(r["payload_json"] or "{}")
                k = r["kind"]
                t = ist(r["ts"])
                if k in (
                    "signal_armed",
                    "pending_placed",
                    "pending_rejected",
                    "pending_catchup_market",
                    "pending_expired",
                    "pending_startup_cleared",
                    "order_filled",
                    "trade_closed",
                    "pending_orphan_cancel",
                    "pending_refill",
                ):
                    print(f"{t} {k} {p}")
                    if k == "order_filled":
                        fills += 1
                        print(f"  >> fill count {fills}/{MAX_FILLS}")
                    if k == "pending_startup_cleared" and int(p.get("cancelled") or 0) > 0:
                        print("  !! WARN cold_start cancelled working stops")
                    if k == "pending_rejected":
                        print("  !! WARN pending rejected — check already_through/catchup")
            con.close()
            print(
                f"[{datetime.now(IST).strftime('%H:%M:%S')}] engine={eng} "
                f"pending={len(pending)} legs={len(legs)} fills={fills}"
            )
        except Exception as exc:
            print("watch err", exc)
        time.sleep(POLL)
    print(f"watch done fills={fills} elapsed_min={(time.time()-start)/60:.1f}")


if __name__ == "__main__":
    main()
