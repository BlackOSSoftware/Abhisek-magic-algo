"""
Audit M1/M5/M15 strategy signals vs user rules:
1) SELL/BUY must map to a valid prior setup→break (or Logic1 structure)
2) No dual same-side while prior signal open (no EXIT/TG between)
3) Logic2 SELL setup needs C < Magic; BUY setup needs C > Magic
4) After Logic2 setup, first pierce bar is the arm bar (no stale later arm)
"""
from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import pandas as pd

from engine.arm_signals import (
    decide_arm,
    flat_touch_setup_side,
    flat_touch_trigger,
    gap_allows,
    magic_line_touched,
    parse_session_hhmm,
    strategy_arm_flags,
    update_leg_dir,
)
from shared.timezone_utils import in_ist_session
import numpy as np

IST = timezone(timedelta(hours=5, minutes=30))
API = "http://127.0.0.1:8000"
DAYS = ("2026-12-16", "2026-12-17")


@dataclass
class Issue:
    tf: str
    day: str
    time: str
    kind: str
    detail: str


def load_df(tf: str, bars: int = 2000) -> pd.DataFrame:
    raw = json.loads(
        urllib.request.urlopen(
            f"{API}/live/chart/tail?bars={bars}&timeframe={tf}", timeout=90
        ).read()
    )
    rows = []
    for c in raw.get("candles") or []:
        if c.get("magic_trend") is None:
            continue
        rows.append(
            {
                "time": pd.Timestamp(int(c["time"]), unit="s", tz="UTC"),
                "open": float(c["open"]),
                "high": float(c["high"]),
                "low": float(c["low"]),
                "close": float(c["close"]),
                "magic_trend": float(c["magic_trend"]),
                "is_bull": bool(c.get("is_bull", c["close"] >= c["magic_trend"])),
                "api_buy": bool(c.get("buy_signal")),
                "api_sell": bool(c.get("sell_signal")),
                "api_exb": bool(c.get("exit_buy")),
                "api_exs": bool(c.get("exit_sell")),
                "api_tpb": bool(c.get("tp_buy")),
                "api_tps": bool(c.get("tp_sell")),
            }
        )
    return pd.DataFrame(rows)


def audit_tf(tf: str) -> tuple[list[Issue], list[str]]:
    issues: list[Issue] = []
    timeline: list[str] = []
    df = load_df(tf)
    if df.empty:
        return [Issue(tf, "-", "-", "DATA", "no candles")], []

    # Match live settings (default profit_target=5)
    buy, sell, exb, exs, tpb, tps = strategy_arm_flags(
        df, reentry_gap=3.0, pending_expire_bars=1, profit_target=5.0
    )

    # Pairing + dual + API vs local
    side = 0
    last_arm_hm: Optional[str] = None
    for i, r in df.iterrows():
        dt = r["time"].tz_convert(IST)
        day = dt.strftime("%Y-%m-%d")
        if day not in DAYS:
            continue
        hm = dt.strftime("%H:%M")
        flags = []
        if buy[i]:
            flags.append("BUY")
        if sell[i]:
            flags.append("SELL")
        if exb[i]:
            flags.append("EXIT_B")
        if exs[i]:
            flags.append("EXIT_S")
        if tpb[i]:
            flags.append("B_TG")
        if tps[i]:
            flags.append("S_TG")

        # API vs local mismatch
        if bool(r["api_buy"]) != bool(buy[i]) or bool(r["api_sell"]) != bool(sell[i]):
            issues.append(
                Issue(
                    tf,
                    day,
                    hm,
                    "API_MISMATCH",
                    f"api buy/sell={bool(r['api_buy'])}/{bool(r['api_sell'])} "
                    f"local={bool(buy[i])}/{bool(sell[i])}",
                )
            )

        if tpb[i]:
            if side != 1:
                issues.append(Issue(tf, day, hm, "TG", "B_TG without open BUY idea"))
            side = 0
            last_arm_hm = None
        if tps[i]:
            if side != -1:
                issues.append(Issue(tf, day, hm, "TG", "S_TG without open SELL idea"))
            side = 0
            last_arm_hm = None

        if buy[i] and side == -1 and not exs[i]:
            issues.append(Issue(tf, day, hm, "PAIR", "BUY missing EXIT_S"))
        if sell[i] and side == 1 and not exb[i]:
            issues.append(Issue(tf, day, hm, "PAIR", "SELL missing EXIT_B"))

        if exb[i] and side == 1:
            side = 0
            last_arm_hm = None
        if exs[i] and side == -1:
            side = 0
            last_arm_hm = None

        if buy[i]:
            if side == 1:
                issues.append(
                    Issue(
                        tf,
                        day,
                        hm,
                        "DUAL",
                        f"second BUY while prior BUY open (since {last_arm_hm})",
                    )
                )
            side = 1
            last_arm_hm = hm
        if sell[i]:
            if side == -1:
                issues.append(
                    Issue(
                        tf,
                        day,
                        hm,
                        "DUAL",
                        f"second SELL while prior SELL open (since {last_arm_hm})",
                    )
                )
            side = -1
            last_arm_hm = hm

        if flags:
            timeline.append(
                f"{tf} {day} {hm} {flags} "
                f"O{r['open']:.2f} H{r['high']:.2f} L{r['low']:.2f} C{r['close']:.2f} "
                f"M{r['magic_trend']:.2f}"
            )

    # Deep Logic2 setup validity walk (close vs Magic) + stale-break check
    issues.extend(_logic2_rule_walk(tf, df))

    return issues, timeline


def _logic2_rule_walk(tf: str, df: pd.DataFrame) -> list[Issue]:
    """Replay and flag illegal setups / stale arms relative to first pierce."""
    issues: list[Issue] = []
    n = len(df)
    highs = df["high"].to_numpy(float)
    lows = df["low"].to_numpy(float)
    opens = df["open"].to_numpy(float)
    closes = df["close"].to_numpy(float)
    magic = df["magic_trend"].to_numpy(float)
    bulls = df["is_bull"].to_numpy(bool)
    times = df["time"].to_numpy()
    prev_magic = np.concatenate(([np.nan], magic[:-1]))
    step_up = np.isfinite(magic) & np.isfinite(prev_magic) & (magic > prev_magic)
    step_dn = np.isfinite(magic) & np.isfinite(prev_magic) & (magic < prev_magic)
    prev_high = np.concatenate(([np.nan], highs[:-1]))
    prev_low = np.concatenate(([np.nan], lows[:-1]))
    prev_was_green = np.concatenate(([False], closes[:-1] > opens[:-1]))
    prev_was_red = np.concatenate(([False], closes[:-1] < opens[:-1]))
    green_break = (closes > opens) & (highs > prev_high) & prev_was_green
    red = (closes < opens) & (lows < prev_low) & prev_was_red
    sess = parse_session_hhmm("06:00", "00:30")
    in_sess = np.array(
        [
            in_ist_session(
                t,
                start_hour=sess["session_start_hour"],
                end_hour=sess["session_end_hour"],
                start_minute=sess["session_start_minute"],
                end_minute=sess["session_end_minute"],
            )
            for t in times
        ],
        dtype=bool,
    )

    leg_dir = 0
    prev_bull: Optional[bool] = None
    color_streak = 0
    last_px: dict[int, Optional[float]] = {1: None, -1: None}
    pend: dict[int, Optional[tuple[int, float]]] = {1: None, -1: None}
    in_pos = {1: False, -1: False}
    entry_px: dict[int, Optional[float]] = {1: None, -1: None}
    flat_setup_side = 0
    flat_setup_level: Optional[float] = None
    flat_setup_i: Optional[int] = None
    signal_side = 0
    pt = 5.0
    expire_after = 1

    for i in range(n):
        h, l, o, cl = float(highs[i]), float(lows[i]), float(opens[i]), float(closes[i])
        dt = pd.Timestamp(times[i]).tz_convert(IST)
        day = dt.strftime("%Y-%m-%d")
        hm = dt.strftime("%H:%M")
        track = day in DAYS

        for side in (1, -1):
            p = pend[side]
            if p is None:
                continue
            sig_i, level = p
            if i <= sig_i:
                continue
            if i - sig_i > expire_after:
                pend[side] = None
                continue
            hit = (h >= level) if side == 1 else (l <= level)
            if hit:
                fill = (
                    (o if o > level else level)
                    if side == 1
                    else (o if o < level else level)
                )
                last_px[side] = float(fill)
                entry_px[side] = float(fill)
                pend[side] = None
                in_pos[side] = True

        if pt > 0:
            for side in (1, -1):
                if not in_pos[side] or entry_px[side] is None:
                    continue
                ent = float(entry_px[side])
                hit_tp = (h >= ent + pt) if side == 1 else (l <= ent - pt)
                if hit_tp:
                    in_pos[side] = False
                    entry_px[side] = None
                    if signal_side == side:
                        signal_side = 0

        if step_up[i]:
            pend[-1] = None
            in_pos[-1] = False
            entry_px[-1] = None
            last_px[-1] = None
            if signal_side == -1:
                signal_side = 0
        if step_dn[i]:
            pend[1] = None
            in_pos[1] = False
            entry_px[1] = None
            last_px[1] = None
            if signal_side == 1:
                signal_side = 0

        prev_leg = leg_dir
        leg_dir = update_leg_dir(leg_dir, bool(step_up[i]), bool(step_dn[i]))
        leg_just = leg_dir != prev_leg
        if leg_just:
            if leg_dir == 1 and not in_pos[1] and pend[1] is None:
                last_px[1] = None
            elif leg_dir == -1 and not in_pos[-1] and pend[-1] is None:
                last_px[-1] = None

        bull_now = bool(bulls[i])
        color_flip = prev_bull is not None and bull_now != prev_bull
        color_streak = 1 if (color_flip or color_streak <= 0) else color_streak + 1
        prev_bull = bull_now

        if not in_sess[i] or not np.isfinite(magic[i]):
            continue

        is_flat = (
            not in_pos[1]
            and not in_pos[-1]
            and pend[1] is None
            and pend[-1] is None
        )
        want_setup = 1 if bull_now else -1
        if not is_flat or (
            flat_setup_side != 0 and flat_setup_side != want_setup
        ):
            flat_setup_side = 0
            flat_setup_level = None
            flat_setup_i = None

        from_flat = False
        side = 0
        if not color_flip:
            side = flat_touch_trigger(
                is_flat=is_flat,
                is_bull=bull_now,
                setup_side=flat_setup_side,
                setup_level=flat_setup_level,
                high=h,
                low=l,
                open_=o,
                close=cl,
            )
            if side != 0:
                from_flat = True
                # Validate: arm bar should be first pierce of setup
                if (
                    track
                    and flat_setup_level is not None
                    and flat_setup_i is not None
                ):
                    setup_hm = pd.Timestamp(times[flat_setup_i]).tz_convert(IST).strftime(
                        "%H:%M"
                    )
                    if side == -1:
                        # any bar between setup and now that already pierced?
                        for j in range(flat_setup_i + 1, i):
                            if float(lows[j]) < float(flat_setup_level) - 1e-9:
                                jhm = pd.Timestamp(times[j]).tz_convert(IST).strftime(
                                    "%H:%M"
                                )
                                issues.append(
                                    Issue(
                                        tf,
                                        day,
                                        hm,
                                        "STALE_BREAK",
                                        f"SELL arm but setup@{setup_hm} already pierced at {jhm}",
                                    )
                                )
                                break
                    if side == 1:
                        for j in range(flat_setup_i + 1, i):
                            if float(highs[j]) > float(flat_setup_level) + 1e-9:
                                jhm = pd.Timestamp(times[j]).tz_convert(IST).strftime(
                                    "%H:%M"
                                )
                                issues.append(
                                    Issue(
                                        tf,
                                        day,
                                        hm,
                                        "STALE_BREAK",
                                        f"BUY arm but setup@{setup_hm} already pierced at {jhm}",
                                    )
                                )
                                break
                flat_setup_side = 0
                flat_setup_level = None
                flat_setup_i = None
            elif not leg_just:
                # Raw illegal setup check (old rule without C vs M) for reporting
                touch = magic_line_touched(h, l, float(magic[i]))
                if (
                    track
                    and is_flat
                    and touch
                    and (not bull_now)
                    and cl < o
                    and cl >= float(magic[i]) - 1e-9
                ):
                    # Would have been illegal under close<Magic rule — confirm code rejects
                    ss, _ = flat_touch_setup_side(
                        is_flat=is_flat,
                        is_bull=bull_now,
                        high=h,
                        low=l,
                        open_=o,
                        close=cl,
                        magic=float(magic[i]),
                    )
                    if ss != 0:
                        issues.append(
                            Issue(
                                tf,
                                day,
                                hm,
                                "SETUP_CM",
                                f"SELL setup accepted with C>=M (C={cl:.2f} M={magic[i]:.2f})",
                            )
                        )
                if (
                    track
                    and is_flat
                    and touch
                    and bull_now
                    and cl > o
                    and cl <= float(magic[i]) + 1e-9
                ):
                    ss, _ = flat_touch_setup_side(
                        is_flat=is_flat,
                        is_bull=bull_now,
                        high=h,
                        low=l,
                        open_=o,
                        close=cl,
                        magic=float(magic[i]),
                    )
                    if ss != 0:
                        issues.append(
                            Issue(
                                tf,
                                day,
                                hm,
                                "SETUP_CM",
                                f"BUY setup accepted with C<=M (C={cl:.2f} M={magic[i]:.2f})",
                            )
                        )

                ss, sl = flat_touch_setup_side(
                    is_flat=is_flat,
                    is_bull=bull_now,
                    high=h,
                    low=l,
                    open_=o,
                    close=cl,
                    magic=float(magic[i]),
                )
                if ss != 0 and sl is not None:
                    flat_setup_side = int(ss)
                    flat_setup_level = float(sl)
                    flat_setup_i = i

        if side == 0:
            side = decide_arm(
                leg_dir=leg_dir,
                step_up=bool(step_up[i]),
                step_dn=bool(step_dn[i]),
                is_bull=bull_now,
                green_break=bool(green_break[i]),
                red=bool(red[i]),
                close=cl,
                magic=float(magic[i]),
                leg_just_flipped=leg_just,
                color_just_flipped=color_flip,
                color_streak=color_streak,
            )
        if side == 0:
            continue

        opp = -int(side)
        if in_pos[opp] or pend[opp] is not None or signal_side == opp:
            in_pos[opp] = False
            pend[opp] = None
            entry_px[opp] = None
            if signal_side == opp:
                signal_side = 0
        if side_flip := (
            in_pos.get(opp)
            or last_px[opp] is not None
        ):
            last_px[opp] = None
            last_px[side] = None

        if in_pos[side]:
            continue
        # Expected: open same-side signal blocks rearm — not an issue
        if signal_side == side and pend[side] is None:
            continue

        level = float(highs[i] if side == 1 else lows[i])
        if not from_flat and not gap_allows(side, level, last_px[side], 3.0):
            continue
        pend[side] = (i, level)
        last_px[side] = level
        signal_side = int(side)

    return issues


def main() -> int:
    try:
        st = json.loads(
            urllib.request.urlopen(f"{API}/live/status", timeout=10).read()
        )
        print(
            f"engine={st.get('engine')} tf={(st.get('settings') or {}).get('timeframe')}"
        )
    except Exception as e:
        print(f"status fail: {e}")
        return 2

    all_issues: list[Issue] = []
    for tf in ("M15", "M5", "M1"):
        print(f"\n======== {tf} ========")
        issues, timeline = audit_tf(tf)
        print(f"signals on {DAYS}: {len(timeline)}")
        for line in timeline:
            print(" ", line)
        # filter noise: DUAL_ATTEMPT already popped; keep real issues
        real = [x for x in issues if x.kind != "DUAL_ATTEMPT"]
        print(f"issues: {len(real)}")
        for x in real:
            print(f" !! [{x.kind}] {x.day} {x.time}: {x.detail}")
        all_issues.extend(real)

    print(f"\nTOTAL_ISSUES={len(all_issues)}")
    return 1 if all_issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
