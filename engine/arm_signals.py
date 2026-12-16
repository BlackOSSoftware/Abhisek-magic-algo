"""
Strategy ARM rules — single source of truth for LiveStrategy + chart + backtest.

BUY arm (after leg_dir update):
  • Never arm on the bar where leg JUST flipped (STEP confirm + adverse exits only).
  • After red→blue (SELL→BUY) flip: first BUY only when a later green candle breaks
    the sticky post-flip high (flip-bar high, raised by later highs while waiting).
    Tiny reclaim of a rolled-down prev M1 high alone is NOT enough.
  Case 1 — Magic STEP UP (already on up-leg, not fresh flip): green break + close > magic
  Case 2 — Magic FLAT + up-leg: green break only
  Case 3 — Magic FLAT + no leg: green break only

SELL arm (mirror): post-flip sticky low; red + low break.

Gap (after TP / same-leg reentry — Magic is NOT part of gap):
  BUY  needs previous - new_level >= reentry_gap  (stack lower)
  SELL needs new_level - previous >= reentry_gap (stack higher)
  Previous = last ARM or last FILL; clears on new step leg for that side.
  After TP: take next signal only if gap distance OK.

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


def passes_post_flip_break(
    side: int,
    high: float,
    low: float,
    await_break: Optional[dict],
) -> bool:
    """First entry after trend flip must break sticky flip swing (not just prev M1)."""
    if not await_break:
        return True
    gate = await_break.get(side)
    if gate is None:
        return True
    if side == 1:
        return float(high) > float(gate) + 1e-9
    return float(low) < float(gate) - 1e-9


def seed_post_flip_break(
    await_break: dict,
    *,
    new_leg: int,
    high: float,
    low: float,
) -> None:
    """On leg flip: require reclaim of this bar's extreme before first arm."""
    if new_leg == 1:
        await_break[1] = float(high)
        await_break[-1] = None
    elif new_leg == -1:
        await_break[-1] = float(low)
        await_break[1] = None


def bump_post_flip_break(await_break: dict, high: float, low: float) -> None:
    """While waiting for first post-flip arm, track swing extreme."""
    if await_break.get(1) is not None:
        await_break[1] = max(float(await_break[1]), float(high))
    if await_break.get(-1) is not None:
        await_break[-1] = min(float(await_break[-1]), float(low))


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

    On the bar where leg flips (new STEP UP/DOWN confirm), return 0 — that bar
    only handles adverse STEP exits; arm waits for a later signal candle.
    ``is_bull`` kept for API compatibility.
    """
    if magic != magic:  # NaN
        return 0
    if leg_just_flipped:
        return 0

    tv = float(magic)
    cl = float(close)
    flat = (not step_up) and (not step_dn)
    _ = is_bull

    if buy_enable and green_break:
        # Case 1: STEP UP while already on up-leg (continuation step, not flip bar)
        if step_up and leg_dir == 1 and cl > tv:
            return 1
        # Case 2 / 3: FLAT + up-leg or no leg
        if flat and leg_dir in (0, 1):
            return 1

    if sell_enable and red:
        if step_dn and leg_dir == -1 and cl < tv:
            return -1
        if flat and leg_dir in (0, -1):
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
    green_break = (closes > opens) & (highs > prev_high)
    red = closes < opens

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
    await_break: dict[int, Optional[float]] = {1: None, -1: None}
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
            seed_post_flip_break(await_break, new_leg=leg_dir, high=h, low=l)

        # 3) Arm (skip flip bar — step confirm / exits only)
        armed_now = False
        if in_sess[i] and np.isfinite(magic[i]):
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
            if side != 0 and passes_post_flip_break(side, h, l, await_break):
                level = float(highs[i] if side == 1 else lows[i])
                existing = pend[side]
                better = True
                if existing is not None:
                    prev_lvl = float(existing[1])
                    better = (level < prev_lvl - 1e-9) if side == 1 else (level > prev_lvl + 1e-9)
                if better and gap_allows(side, level, last_px[side], reentry_gap):
                    pend[side] = (i, level)
                    last_px[side] = level
                    await_break[side] = None  # first post-flip entry done
                    armed_now = True
                    if side == 1:
                        buy_arm[i] = True
                    else:
                        sell_arm[i] = True

        # Track sticky swing while still waiting for first post-flip arm
        if not armed_now:
            bump_post_flip_break(await_break, h, l)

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
