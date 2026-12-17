"""
Strategy ARM rules — single source of truth for LiveStrategy + chart + backtest.

Logic 1 — opposite exits:
  • BUY signal OR Step UP  → close all SELL
  • SELL signal OR Step DOWN → close all BUY

One trade only:
  • Max one open position: already in BUY → no second BUY; already in SELL → no second SELL
  • Opposite signal may close then reverse

Logic 2 — WITH the STEP trend (not against it), Magic touch then break:
  • Down/red leg (leg_dir=-1): touch Magic + red → setup low; later red low-break → SELL
  • Up/blue leg (leg_dir=+1): touch Magic + green → setup high; later green high-break → BUY
  • No open opposite needed; still skips reentry gap
  • Against-trend arms (e.g. BUY while leg still DOWN) are NOT Logic 2

When Magic color is established (red→blue / blue→red):
  • First turning bar (color confirm) → NO trade
  • After blue is already on: green + high break + close > Magic → BUY
  • After red is already on: red + low break + close < Magic → SELL
  • Need a short color streak so one-bar CCI flicker does not arm
  • No arm on STEP leg-flip bar either

Gap (after TP / same-side reentry — Magic is NOT part of gap):
  BUY  needs previous - new_level >= reentry_gap
  SELL needs new_level - previous >= reentry_gap
  Step leg-flip clears that side's gap so first post-step green/red can arm
  — but NOT while a same-side pending/position is still live (keeps gap)
  BUY↔SELL flip (opposite signal / adverse STEP close) resets gap on both
  sides so first entry after side change is not blocked by old refs
  Chart EXIT (STEP) only when pending/position exists — not after unfilled expire
  Chart TP hit paints TG (not EXIT) and clears the side — later opposite
  arm does not need EXIT B/S after a completed target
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


def magic_line_touched(high: float, low: float, magic: float) -> bool:
    """True when candle range touches / crosses the Magic step line."""
    if magic != magic:
        return False
    return float(low) - 1e-9 <= float(magic) <= float(high) + 1e-9


def flat_touch_setup_side(
    *,
    is_flat: bool,
    is_bull: bool,
    high: float,
    low: float,
    open_: float,
    close: float,
    magic: float,
    buy_enable: bool = True,
    sell_enable: bool = True,
) -> tuple[int, Optional[float]]:
    """
    Logic 2 setup: WITH Magic color + touch + red/green close.
    Red regime → SELL setup; blue regime → BUY setup. No arm yet.
    """
    if not is_flat or not magic_line_touched(high, low, magic):
        return 0, None
    if sell_enable and (not is_bull) and close < open_:
        return -1, float(low)
    if buy_enable and is_bull and close > open_:
        return 1, float(high)
    return 0, None


def flat_touch_trigger(
    *,
    is_flat: bool,
    is_bull: bool,
    setup_side: int,
    setup_level: Optional[float],
    high: float,
    low: float,
    open_: float,
    close: float,
    buy_enable: bool = True,
    sell_enable: bool = True,
) -> int:
    """
    Logic 2 trigger: break setup high/low, still WITH same Magic color.
    """
    if not is_flat or setup_side == 0 or setup_level is None:
        return 0
    if setup_side == -1 and is_bull:
        return 0
    if setup_side == 1 and not is_bull:
        return 0
    lvl = float(setup_level)
    if setup_side == -1 and sell_enable and close < open_ and low < lvl - 1e-9:
        return -1
    if setup_side == 1 and buy_enable and close > open_ and high > lvl + 1e-9:
        return 1
    return 0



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
    color_just_flipped: bool = False,
    color_streak: int = 1,
) -> int:
    """
    Return +1 BUY, -1 SELL, 0 none. Call AFTER leg_dir / color update.

    After Magic color is established (not first turn): blue → green break BUY,
    red → red break SELL. ``color_streak`` counts consecutive same-color bars
    (need >= 3 so first-turn + one-bar flicker do not arm).
    """
    if magic != magic:  # NaN
        return 0
    # First Magic color turn — no trade that bar
    if color_just_flipped:
        return 0
    # STEP flip only blocks while color is still young (not yet established)
    if leg_just_flipped and int(color_streak) < 3:
        return 0
    # First turning blue/red is streak 1; wait until color is clearly on
    if int(color_streak) < 3:
        return 0

    _ = (leg_dir, step_up, step_dn)
    tv = float(magic)
    cl = float(close)

    # Blue already on: green + high-break + close above Magic
    if buy_enable and is_bull and green_break and cl > tv:
        return 1
    # Red already on: red + low-break + close below Magic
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
    profit_target: float = 5.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """
    Returns (buy_arm, sell_arm, exit_buy, exit_sell, tp_buy, tp_sell).
    Simulates arm→fill→TP so flat / gap stay consistent with live logic.
    Chart markers = arms that passed rules (Logic2 skips gap).
    exit_buy / exit_sell = Logic1 flatten (adverse STEP or opposite arm).
    tp_buy / tp_sell = profit-target hit on that bar (chart TG marker).
    """
    n = len(df)
    buy_arm = np.zeros(n, dtype=bool)
    sell_arm = np.zeros(n, dtype=bool)
    exit_buy = np.zeros(n, dtype=bool)
    exit_sell = np.zeros(n, dtype=bool)
    tp_buy = np.zeros(n, dtype=bool)
    tp_sell = np.zeros(n, dtype=bool)
    if n == 0 or "magic_trend" not in df.columns:
        return buy_arm, sell_arm, exit_buy, exit_sell, tp_buy, tp_sell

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
    # Trend: break only vs previous same-colour candle
    prev_was_green = np.concatenate(([False], closes[:-1] > opens[:-1]))
    prev_was_red = np.concatenate(([False], closes[:-1] < opens[:-1]))
    green_break = (closes > opens) & (highs > prev_high) & prev_was_green
    red = (closes < opens) & (lows < prev_low) & prev_was_red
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
    prev_bull: Optional[bool] = None
    color_streak = 0
    last_px: dict[int, Optional[float]] = {1: None, -1: None}
    pend: dict[int, Optional[tuple[int, float]]] = {1: None, -1: None}
    in_pos = {1: False, -1: False}
    entry_px: dict[int, Optional[float]] = {1: None, -1: None}
    flat_setup_side = 0
    flat_setup_level: Optional[float] = None
    # Last armed side (signal) — EXIT markers follow OUR signals, not MT5 fills.
    # e.g. SELL arm 16:34 → BUY arm 16:51 paints EXIT S on the BUY bar.
    signal_side = 0
    pt = float(profit_target) if profit_target and float(profit_target) > 0 else 0.0
    expire_after = max(1, int(pending_expire_bars))

    def _mark_exit(side: int, i: int) -> None:
        nonlocal signal_side
        if side == 1:
            exit_buy[i] = True
        elif side == -1:
            exit_sell[i] = True
        if signal_side == side:
            signal_side = 0

    for i in range(n):
        h, l, o = float(highs[i]), float(lows[i]), float(opens[i])
        cl = float(closes[i])

        # 1) Fill standing pendings when price hits level
        for side in (1, -1):
            p = pend[side]
            if p is None:
                continue
            sig_i, level = p
            if i <= sig_i:
                continue
            # Expire missed pending (same as live pending_expire_bars)
            if i - sig_i > expire_after:
                pend[side] = None
                # Unfilled miss — keep last_px for gap, drop signal so STEP
                # does not paint a phantom EXIT with no open trade.
                if signal_side == side and not in_pos[side]:
                    signal_side = 0
                continue
            hit = (h >= level) if side == 1 else (l <= level)
            if not hit:
                continue
            fill = (o if o > level else level) if side == 1 else (o if o < level else level)
            last_px[side] = float(fill)
            entry_px[side] = float(fill)
            pend[side] = None
            in_pos[side] = True

        # 1b) TP exit → paint TG, flat again; keep last_px for reentry gap
        if pt > 0:
            for side in (1, -1):
                if not in_pos[side] or entry_px[side] is None:
                    continue
                ent = float(entry_px[side])
                hit_tp = (h >= ent + pt) if side == 1 else (l <= ent - pt)
                if hit_tp:
                    if last_px[side] is None:
                        last_px[side] = ent
                    if side == 1:
                        tp_buy[i] = True
                    else:
                        tp_sell[i] = True
                    in_pos[side] = False
                    entry_px[side] = None
                    if signal_side == side:
                        signal_side = 0

        # 2) Adverse step → cancel that side pending + flatten (Logic 1 STEP)
        # EXIT only when a real pending/position exists (not stale signal_side).
        if step_up[i]:
            if in_pos[-1] or pend[-1] is not None:
                _mark_exit(-1, i)
            elif signal_side == -1:
                signal_side = 0
            pend[-1] = None
            in_pos[-1] = False
            entry_px[-1] = None
            last_px[-1] = None  # entry closed → gap reset on that side
        if step_dn[i]:
            if in_pos[1] or pend[1] is not None:
                _mark_exit(1, i)
            elif signal_side == 1:
                signal_side = 0
            pend[1] = None
            in_pos[1] = False
            entry_px[1] = None
            last_px[1] = None

        prev_leg = leg_dir
        leg_dir = update_leg_dir(leg_dir, bool(step_up[i]), bool(step_dn[i]))
        leg_just_flipped = leg_dir != prev_leg
        # Fresh step may clear gap for first post-step arm — but NEVER while a
        # same-side pending/position is live (21:37 arm → 21:38 STEP UP was
        # wiping last_px and allowing a near double BUY at 21:42).
        if leg_just_flipped:
            if leg_dir == 1 and not in_pos[1] and pend[1] is None:
                last_px[1] = None
            elif leg_dir == -1 and not in_pos[-1] and pend[-1] is None:
                last_px[-1] = None

        bull_now = bool(bulls[i])
        color_just_flipped = prev_bull is not None and bull_now != prev_bull
        if color_just_flipped or color_streak <= 0:
            color_streak = 1
        else:
            color_streak += 1
        prev_bull = bull_now

        if not in_sess[i] or not np.isfinite(magic[i]):
            continue

        is_flat = not in_pos[1] and not in_pos[-1]
        want_setup = 1 if bull_now else -1
        if not is_flat or (
            flat_setup_side != 0 and flat_setup_side != want_setup
        ):
            flat_setup_side = 0
            flat_setup_level = None
        from_flat = False
        side = 0
        if not color_just_flipped:
            side = flat_touch_trigger(
                is_flat=is_flat,
                is_bull=bull_now,
                setup_side=flat_setup_side,
                setup_level=flat_setup_level,
                high=h,
                low=l,
                open_=o,
                close=cl,
                buy_enable=buy_enable,
                sell_enable=sell_enable,
            )
            if side != 0:
                from_flat = True
                flat_setup_side = 0
                flat_setup_level = None
            elif not leg_just_flipped:
                setup_side, setup_lvl = flat_touch_setup_side(
                    is_flat=is_flat,
                    is_bull=bull_now,
                    high=h,
                    low=l,
                    open_=o,
                    close=cl,
                    magic=float(magic[i]),
                    buy_enable=buy_enable,
                    sell_enable=sell_enable,
                )
                if setup_side != 0 and setup_lvl is not None:
                    flat_setup_side = int(setup_side)
                    flat_setup_level = float(setup_lvl)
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
                buy_enable=buy_enable,
                sell_enable=sell_enable,
                leg_just_flipped=leg_just_flipped,
                color_just_flipped=color_just_flipped,
                color_streak=color_streak,
            )
        if side == 0:
            continue
        # Logic 1 — opposite SIGNAL exits other side (our arm, not MT5 history)
        opp = -int(side)
        side_flip = (
            in_pos[opp]
            or pend[opp] is not None
            or signal_side == opp
            or last_px[opp] is not None
        )
        if in_pos[opp] or pend[opp] is not None or signal_side == opp:
            _mark_exit(opp, i)
        in_pos[opp] = False
        pend[opp] = None
        entry_px[opp] = None
        # BUY↔SELL flip: wipe gap so first entry after side change is free
        if side_flip:
            last_px[opp] = None
            last_px[side] = None
        # One trade only: already in this side → no second entry
        if in_pos[side]:
            continue

        level = float(highs[i] if side == 1 else lows[i])
        existing = pend[side]
        if existing is not None:
            prev_lvl = float(existing[1])
            better = (level < prev_lvl - 1e-9) if side == 1 else (level > prev_lvl + 1e-9)
            if not better:
                continue
        # Logic 2 from flat skips gap; trend reentry still needs gap
        if not from_flat and not gap_allows(side, level, last_px[side], reentry_gap):
            continue

        pend[side] = (i, level)
        last_px[side] = level
        signal_side = int(side)
        if side == 1:
            buy_arm[i] = True
        else:
            sell_arm[i] = True

    return buy_arm, sell_arm, exit_buy, exit_sell, tp_buy, tp_sell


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
