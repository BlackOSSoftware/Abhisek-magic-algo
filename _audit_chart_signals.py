"""Audit chart BUY/SELL vs EXIT/TG pairing for today (IST). Exit non-zero on issues."""
from __future__ import annotations

import json
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
API = "http://127.0.0.1:8000"


def audit(tf: str, day: str | None = None) -> list[str]:
    day = day or datetime.now(IST).strftime("%Y-%m-%d")
    raw = json.loads(
        urllib.request.urlopen(
            f"{API}/live/chart/tail?bars=800&timeframe={tf}", timeout=60
        ).read()
    )
    side = 0
    issues: list[str] = []
    for c in raw.get("candles") or []:
        if c.get("magic_trend") is None:
            continue
        dt = datetime.fromtimestamp(int(c["time"]), IST)
        if dt.strftime("%Y-%m-%d") != day:
            continue
        t = dt.strftime("%H:%M")
        buy = bool(c.get("buy_signal"))
        sell = bool(c.get("sell_signal"))
        exb = bool(c.get("exit_buy"))
        exs = bool(c.get("exit_sell"))
        tpb = bool(c.get("tp_buy"))
        tps = bool(c.get("tp_sell"))
        if tpb:
            if side != 1:
                issues.append(f"{tf} {t}: B_TG with no open BUY idea")
            side = 0
        if tps:
            if side != -1:
                issues.append(f"{tf} {t}: S_TG with no open SELL idea")
            side = 0
        if buy and side == -1 and not exs:
            issues.append(f"{tf} {t}: BUY missing EXIT_S")
        if sell and side == 1 and not exb:
            issues.append(f"{tf} {t}: SELL missing EXIT_B")
        if exb and side == 1:
            side = 0
        if exs and side == -1:
            side = 0
        if buy:
            side = 1
        if sell:
            side = -1
    return issues


def main() -> int:
    st = json.loads(urllib.request.urlopen(f"{API}/live/status", timeout=10).read())
    tf = str((st.get("settings") or {}).get("timeframe") or "M1")
    print(f"engine={st.get('engine')} live_tf={tf} session={st.get('session_active')}")
    all_issues: list[str] = []
    for t in ("M1", "M5", tf):
        if t in {x.split()[0] for x in all_issues}:
            continue
        issues = audit(t)
        print(f"{t}: {len(issues)} issue(s)")
        for i in issues:
            print(" !!", i)
        all_issues.extend(issues)
    # de-dupe
    uniq = list(dict.fromkeys(all_issues))
    print(f"TOTAL={len(uniq)}")
    return 1 if uniq else 0


if __name__ == "__main__":
    raise SystemExit(main())
