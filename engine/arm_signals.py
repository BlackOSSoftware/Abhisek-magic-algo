"""
Strategy ARM rules — single source of truth for LiveStrategy + chart + backtest.

BUY (Magic blue / is_bull):
  • green candle + high > prev high + close > Magic (close above blue)
  • Opposite SELL stays open until adverse STEP / SL (arm does not flatten it)
  • Flip bar (leg just flipped): exits only — no new arm

SELL (mirror, Magic red / not bull):
  • red candle + low < prev low + close < Magic

Gap (after TP / same-side reentry — Magic is NOT part of gap):
  BUY  needs previous - new_level >= reentry_gap
  SELL needs new_level - previous >= reentry_gap
  Previous = last ARM or last FILL; resets on new step leg for that side.

Pending cancel: adverse STEP only (no opposite-candle miss).
"""

from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd


def gap_allows(side: int, level: float, last: Optional[float], reentry_gap: float) -> bool:
    """Directional reentry gap check."""
    if last is None:
        return True
    gap = float(reentry_gap)
    if gap <= 0:
        return True
    if side == 1:
        return (float(last) - float(level)) >= gap - 1e-9
    return (float(level) - float(last)) >= gap - 1e-9


def decide_arm(
    *,
    leg_dir: int,
    step_up: bool,
    step_dn: bool,
    is_bull: bool,
    green_break: bool,
    red: bool,
    close: float,
    magic: float,
    buy_enable: bool = True,
    sell_enable: bool = True,
    leg_just_flipped: bool = False,
) -> int:
    """
    Return +1 BUY, -1 SELL, 0 none. Call AFTER leg_dir update.

    Flip bar: return 0 (STEP exits only). ``red`` means red + low-break.
    ``leg_dir`` / step flags kept for callers; color + close vs Magic decide the arm.
    """
    if magic != magic:  # NaN
        return 0
    if leg_just_flipped:
        return 0

    _ = (leg_dir, step_up, step_dn)
    tv = float(magic)
    cl = float(close)

    # Blue line: green + high-break + close above Magic
    if buy_enable and is_bull and green_break and cl > tv:
        return 1
    # Red line: red + low-break + close below Magic
    if sell_enable and (not is_bull) and red and cl < tv:
        return -1

    return 0


def update_leg_dir(leg_dir: int, step_up: bool, step_dn: bool) -> int:
    if step_up and leg_dir != 1:
        return 1
    if step_dn and leg_dir != -1:
        return -1
    return leg_dir


def strategy_arm_flags(
    df: pd.DataFrame,
    *,
    session_start_hour: int = 6,
    session_end_hour: int = 0,
    session_start_minute: int = 0,
    session_end_minute: int = 30,
    buy_enable: bool = True,
    sell_enable: bool = True,
    reentry_gap: float = 3.0,
    pending_expire_bars: int = 1,
) -> tuple[np.ndarray, np.ndarray]:
    """
    Returns (buy_arm, sell_arm).
    Simulates arm→fill so gap / last price stay consistent with live logic.
    Chart markers = arms that passed GAP.
    """
    n = len(df)
    buy_arm = np.zeros(n, dtype=bool)
    sell_arm = np.zeros(n, dtype=bool)
    if n == 0 or "magic_trend" not in df.columns:
        return buy_arm, sell_arm

    opens = df["open"].to_numpy(dtype=float)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    closes = df["close"].to_numpy(dtype=float)
    magic = df["magic_trend"].to_numpy(dtype=float)
    if "is_bull" in df.columns:
        bulls = df["is_bull"].fillna(False).to_numpy(dtype=bool)
    else:
        bulls = np.zeros(n, dtype=bool)

    prev_magic = np.concatenate(([np.nan], magic[:-1]))
    step_up = np.isfinite(magic) & np.isfinite(prev_magic) & (magic > prev_magic)
    step_dn = np.isfinite(magic) & np.isfinite(prev_magic) & (magic < prev_magic)
    prev_high = np.concatenate(([np.nan], highs[:-1]))
    prev_low = np.concatenate(([np.nan], lows[:-1]))
    green_break = (closes > opens) & (highs > prev_high)
    red = (closes < opens) & (lows < prev_low)

    try:
        from shared.timezone_utils import in_ist_session

        times = df["time"].to_numpy() if "time" in df.columns else [None] * n
        in_sess = np.array(
            [
                in_ist_session(
                    t,
                    start_hour=session_start_hour,
                    end_hour=session_end_hour,
                    start_minute=session_start_minute,
                    end_minute=session_end_minute,
                )
                if t is not None
                else True
                for t in times
            ],
            dtype=bool,
        )
    except Exception:
        in_sess = np.ones(n, dtype=bool)

    leg_dir = 0
    last_px: dict[int, Optional[float]] = {1: None, -1: None}
    pend: dict[int, Optional[tuple[int, float]]] = {1: None, -1: None}
    _ = pending_expire_bars

    for i in range(n):
        h, l, o = float(highs[i]), float(lows[i]), float(opens[i])

        # 1) Fill standing pendings when price hits level
        for side in (1, -1):
            p = pend[side]
            if p is None:
                continue
            sig_i, level = p
            if i <= sig_i:
                continue
            hit = (h >= level) if side == 1 else (l <= level)
            if not hit:
                continue
            fill = (o if o > level else level) if side == 1 else (o if o < level else level)
            last_px[side] = float(fill)
            pend[side] = None

        # 2) Adverse step → cancel that side pending
        if step_up[i]:
            pend[-1] = None
        if step_dn[i]:
            pend[1] = None

        prev_leg = leg_dir
        leg_dir = update_leg_dir(leg_dir, bool(step_up[i]), bool(step_dn[i]))
        leg_just_flipped = leg_dir != prev_leg
        if leg_just_flipped:
            if leg_dir == 1:
                last_px[1] = None
            elif leg_dir == -1:
                last_px[-1] = None

        # 3) Arm (skip flip bar — step confirm / exits only)
        if not in_sess[i] or not np.isfinite(magic[i]):
            continue
        side = decide_arm(
            leg_dir=leg_dir,
            step_up=bool(step_up[i]),
            step_dn=bool(step_dn[i]),
            is_bull=bool(bulls[i]),
            green_break=bool(green_break[i]),
            red=bool(red[i]),
            close=float(closes[i]),
            magic=float(magic[i]),
            buy_enable=buy_enable,
            sell_enable=sell_enable,
            leg_just_flipped=leg_just_flipped,
        )
        if side == 0:
            continue
        level = float(highs[i] if side == 1 else lows[i])
        existing = pend[side]
        if existing is not None:
            prev_lvl = float(existing[1])
            better = (level < prev_lvl - 1e-9) if side == 1 else (level > prev_lvl + 1e-9)
            if not better:
                continue
        if not gap_allows(side, level, last_px[side], reentry_gap):
            continue

        pend[side] = (i, level)
        last_px[side] = level
        if side == 1:
            buy_arm[i] = True
        else:
            sell_arm[i] = True

    return buy_arm, sell_arm


def parse_session_hhmm(start: str, end: str) -> dict:
    def _p(s: str, default_h: int, default_m: int):
        try:
            parts = str(s).strip().split(":")
            return int(parts[0]), int(parts[1]) if len(parts) > 1 else 0
        except Exception:
            return default_h, default_m

    sh, sm = _p(start, 6, 0)
    eh, em = _p(end, 0, 30)
    return {
        "session_start_hour": sh,
        "session_start_minute": sm,
        "session_end_hour": eh,
        "session_end_minute": em,
    }
