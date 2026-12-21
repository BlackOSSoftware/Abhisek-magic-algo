"""
Strategy ARM rules — single source of truth for LiveStrategy + chart + backtest.

Logic 1 — opposite exits:
  • BUY signal OR Step UP  → close all SELL
  • SELL signal OR Step DOWN → close all BUY

One trade only:
  • Max one open position: already in BUY → no second BUY; already in SELL → no second SELL
  • Opposite signal may close then reverse

  Logic 2 — WITH the STEP trend (not against it), Magic touch then break:
  • Down/red leg (leg_dir=-1): touch Magic + red → setup low; later bar that breaks
    that setup low → SELL (break bar itself — do not keep stale setup for a later bar)
  • Up/blue leg (leg_dir=+1): touch Magic + green → setup high; later bar that breaks
    that setup high → BUY
  • No open opposite needed; still skips reentry gap
  • Same-side dual arm blocked while prior signal idea still open (no EXIT/TG yet)
  • Against-trend arms (e.g. BUY while leg still DOWN) are NOT Logic 2
  • Logic2 SELL setup needs close < Magic; BUY setup needs close > Magic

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
  Chart EXIT (opposite SIGNAL) still follows last arm after unfilled expire —
  so SELL@10:40 → BUY@11:40 paints EXIT S (signal markers)
  Chart TP hit paints TG (not EXIT) and clears the side — later opposite
  arm does not need EXIT B/S after a completed target

Cross Break mode (strategy_mode="cross_break") — separate concept, none of
the rules above apply (no Logic1/Logic2, no gap, no STEP exit):
  • Candle crosses Magic and closes above → next candle breaks its high → BUY
    SL = cross candle low · target = profit_target
  • Candle crosses Magic and closes below → next candle breaks its low → SELL
    SL = cross candle high · target = profit_target
  • First bar where the line turns blue/red counts
  • BUY only while the line is blue, SELL only while it is red
  • Stop is valid for the next candle only

Trend Break mode (strategy_mode="trend_break") — two-candle rule:
  • Green candle closes above the blue Magic line → next candle breaks its high → BUY
  • Red candle closes below the red Magic line → next candle breaks its low → SELL
  • Stop is valid for the next candle only; SL from sl_mode settings, target = profit_target
  • One position at a time; an opposite fill reverses (closes the open leg)
  • Chart BUY/SELL marker sits on the candle where the stop actually fills
"""

from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

STRATEGY_MODES = ("classic", "cross_break", "trend_break")


def normalize_strategy_mode(mode: object) -> str:
    m = str(mode or "classic").strip().lower()
    return m if m in STRATEGY_MODES else "classic"


def cross_break_setup(
    *,
    open_: float,
    high: float,
    low: float,
    close: float,
    magic: float,
    prev_magic: float,
    prev_close: float,
    buy_enable: bool = True,
    sell_enable: bool = True,
    is_bull: Optional[bool] = None,
) -> tuple[int, Optional[float], Optional[float]]:
    """
    Cross Break mode setup bar → (side, stop_level, sl).

    BUY : candle crosses Magic upward and closes above it
          → BUY stop at its high, SL = its low.
    SELL: candle crosses Magic downward and closes below it
          → SELL stop at its low, SL = its high.

    The crossed line is the Magic standing when the candle opened (previous
    bar's value), so the first bar where the line turns blue/red still counts.
    Cross = opened (or previous close) on the other side of that line.
    Line colour on the cross bar must agree: BUY only on blue, SELL only on red.
    """
    if magic != magic:
        return 0, None, None
    ref = float(prev_magic) if prev_magic == prev_magic else float(magic)
    o, h, l, c = float(open_), float(high), float(low), float(close)
    if not h > l:
        return 0, None, None
    pc_ok = prev_close == prev_close
    if (
        buy_enable
        and is_bull is not False
        and c > ref + 1e-9
        and c > float(magic) + 1e-9
        and (o <= ref + 1e-9 or (pc_ok and float(prev_close) <= ref + 1e-9))
    ):
        return 1, h, l
    if (
        sell_enable
        and is_bull is not True
        and c < ref - 1e-9
        and c < float(magic) - 1e-9
        and (o >= ref - 1e-9 or (pc_ok and float(prev_close) >= ref - 1e-9))
    ):
        return -1, l, h
    return 0, None, None


def trend_break_setup(
    *,
    open_: float,
    high: float,
    low: float,
    close: float,
    magic: float,
    is_bull: Optional[bool],
    buy_enable: bool = True,
    sell_enable: bool = True,
    require_touch: bool = False,
) -> tuple[int, Optional[float]]:
    """
    Trend Break setup bar → (side, stop_level).

    BUY : green candle, blue Magic, close above Magic → BUY stop at its high.
    SELL: red candle, red Magic, close below Magic → SELL stop at its low.
    When require_touch=True (after a target is hit in the same trend and price
    has not come back to the line yet), the setup candle must touch the Magic
    line (low <= magic <= high).
    """
    if magic != magic or is_bull is None:
        return 0, None
    o, h, l, c, m = float(open_), float(high), float(low), float(close), float(magic)
    if require_touch and not magic_line_touched(h, l, m):
        return 0, None
    if buy_enable and is_bull and c > o and c > m + 1e-9:
        return 1, h
    if sell_enable and (not is_bull) and c < o and c < m - 1e-9:
        return -1, l
    return 0, None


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
    Red regime → SELL setup only if close < Magic (not just wick-touch).
    Blue regime → BUY setup only if close > Magic.
    """
    if not is_flat or not magic_line_touched(high, low, magic):
        return 0, None
    tv = float(magic)
    # M15 18:15-style: red + touch but close still above Magic → not a SELL setup
    if sell_enable and (not is_bull) and close < open_ and float(close) < tv:
        return -1, float(low)
    if buy_enable and is_bull and close > open_ and float(close) > tv:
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

    Arms on the bar that first pierces the setup level (wick break counts).
    Requiring same-colour close here caused M15 17:45 false SELL: 17:15 setup,
    17:30 green already broke the setup low, setup stayed, 17:45 re-broke stale level.
    """
    if not is_flat or setup_side == 0 or setup_level is None:
        return 0
    if setup_side == -1 and is_bull:
        return 0
    if setup_side == 1 and not is_bull:
        return 0
    lvl = float(setup_level)
    _ = (open_, close)
    # First pierce of setup level consumes the setup (arm on this bar).
    if setup_side == -1 and sell_enable and low < lvl - 1e-9:
        return -1
    if setup_side == 1 and buy_enable and high > lvl + 1e-9:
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
    prev_close: float = float("nan"),
    prev_magic: float = float("nan"),
) -> int:
    """
    Return +1 BUY, -1 SELL, 0 none. Call AFTER leg_dir / color update.

    After Magic color is established (not first turn): blue → green break BUY,
    red → red break SELL. ``color_streak`` counts consecutive same-color bars
    (need >= 2 so the first color-flip bar does not arm, 2nd bar onward can).
    """
    if magic != magic:  # NaN
        return 0
    # First Magic color turn — no trade that bar
    if color_just_flipped:
        return 0
    # STEP flip only blocks on the 1st color-flip bar (streak 1)
    if leg_just_flipped and int(color_streak) < 2:
        return 0
    # First turning blue/red is streak 1; 2nd candle onward is allowed
    if int(color_streak) < 2:
        return 0

    _ = (leg_dir, step_up, step_dn)
    tv = float(magic)
    cl = float(close)
    # Setup candle (previous bar) must close on the trend side of Magic:
    # blue → previous close above Magic; red → previous close below Magic.
    pc = float(prev_close)
    pm = float(prev_magic)
    setup_above = pc == pc and pm == pm and pc > pm
    setup_below = pc == pc and pm == pm and pc < pm

    # Blue already on: green + high-break + close above Magic
    if buy_enable and is_bull and green_break and cl > tv and setup_above:
        return 1
    # Red already on: red + low-break + close below Magic
    if sell_enable and (not is_bull) and red and cl < tv and setup_below:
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
    strategy_mode: str = "classic",
    tp_mode: str = "fixed_points",
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """
    Returns (buy_arm, sell_arm, exit_buy, exit_sell, tp_buy, tp_sell).
    Simulates arm→fill→TP so flat / gap stay consistent with live logic.
    Chart markers = arms that passed rules (Logic2 skips gap).
    exit_buy / exit_sell = Logic1 flatten (adverse STEP or opposite arm).
    tp_buy / tp_sell = profit-target hit on that bar (chart TG marker).
    """
    mode = normalize_strategy_mode(strategy_mode)
    if mode == "trend_break":
        return trend_break_arm_flags(
            df,
            session_start_hour=session_start_hour,
            session_end_hour=session_end_hour,
            session_start_minute=session_start_minute,
            session_end_minute=session_end_minute,
            buy_enable=buy_enable,
            sell_enable=sell_enable,
            profit_target=profit_target,
            reverse_only=(str(tp_mode or "").strip().lower() == "reverse_only"),
        )
    if mode == "cross_break":
        return cross_break_arm_flags(
            df,
            session_start_hour=session_start_hour,
            session_end_hour=session_end_hour,
            session_start_minute=session_start_minute,
            session_end_minute=session_end_minute,
            buy_enable=buy_enable,
            sell_enable=sell_enable,
            profit_target=profit_target,
        )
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
                # Keep signal_side so a later opposite ARM still paints EXIT.
                # STEP EXIT stays gated on pend/in_pos (no phantom after miss).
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
        # EXIT marker only when pending/position exists (no phantom after miss).
        # Do NOT clear signal_side here when flat — keep it so a later opposite
        # ARM still paints EXIT (06:44 BUY expire → 06:46 STEP DN → 06:49 SELL).
        if step_up[i]:
            if in_pos[-1] or pend[-1] is not None:
                _mark_exit(-1, i)
            pend[-1] = None
            in_pos[-1] = False
            entry_px[-1] = None
            last_px[-1] = None  # entry closed → gap reset on that side
        if step_dn[i]:
            if in_pos[1] or pend[1] is not None:
                _mark_exit(1, i)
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

        # Flat = no open leg and no standing pending (pending = live trade idea)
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
                prev_close=float(closes[i - 1]) if i > 0 else float("nan"),
                prev_magic=float(magic[i - 1]) if i > 0 else float("nan"),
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
        # Open same-side signal idea (armed / expired unfilled) → no dual SELL/BUY
        # until EXIT or TG clears it (M15 17:30 active → block 18:30).
        if signal_side == side and pend[side] is None:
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


def cross_break_arm_flags(
    df: pd.DataFrame,
    *,
    session_start_hour: int = 6,
    session_end_hour: int = 0,
    session_start_minute: int = 0,
    session_end_minute: int = 30,
    buy_enable: bool = True,
    sell_enable: bool = True,
    profit_target: float = 5.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """
    Cross Break chart sim (no Logic1/Logic2, no gap, no STEP exit).

    Arm marker on the cross candle; stop lives for the next candle only.
    Leg exits only on SL (EXIT marker) or target (TG marker). When one bar
    touches both, SL is assumed first.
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
    bull_col = df["is_bull"].tolist() if "is_bull" in df.columns else [None] * n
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

    pt = float(profit_target) if profit_target and float(profit_target) > 0 else 0.0
    # side → (arm_bar, stop_level, sl)
    pend: dict[int, Optional[tuple[int, float, float]]] = {1: None, -1: None}
    # side → (entry, sl)
    pos: dict[int, Optional[tuple[float, float]]] = {1: None, -1: None}

    for i in range(n):
        h, l, o = float(highs[i]), float(lows[i]), float(opens[i])

        for side in (1, -1):
            p = pend[side]
            if p is None:
                continue
            sig_i, level, sl = p
            if i <= sig_i:
                continue
            pend[side] = None
            if i - sig_i > 1:
                continue
            hit = (h >= level) if side == 1 else (l <= level)
            if hit and pos[side] is None:
                fill = (o if o > level else level) if side == 1 else (o if o < level else level)
                pos[side] = (float(fill), float(sl))

        for side in (1, -1):
            leg = pos[side]
            if leg is None:
                continue
            ent, sl = leg
            hit_sl = (l <= sl) if side == 1 else (h >= sl)
            hit_tp = pt > 0 and ((h >= ent + pt) if side == 1 else (l <= ent - pt))
            if hit_sl:
                if side == 1:
                    exit_buy[i] = True
                else:
                    exit_sell[i] = True
                pos[side] = None
            elif hit_tp:
                if side == 1:
                    tp_buy[i] = True
                else:
                    tp_sell[i] = True
                pos[side] = None

        if not in_sess[i] or not np.isfinite(magic[i]):
            continue
        side, level, sl = cross_break_setup(
            open_=o,
            high=h,
            low=l,
            close=float(closes[i]),
            magic=float(magic[i]),
            prev_magic=float(magic[i - 1]) if i > 0 else float("nan"),
            prev_close=float(closes[i - 1]) if i > 0 else float("nan"),
            buy_enable=buy_enable,
            sell_enable=sell_enable,
            is_bull=None if pd.isna(bull_col[i]) else bool(bull_col[i]),
        )
        if side == 0 or level is None or sl is None or pos[side] is not None:
            continue
        pend[side] = (i, float(level), float(sl))
        if side == 1:
            buy_arm[i] = True
        else:
            sell_arm[i] = True

    return buy_arm, sell_arm, exit_buy, exit_sell, tp_buy, tp_sell


def trend_break_arm_flags(
    df: pd.DataFrame,
    *,
    session_start_hour: int = 6,
    session_end_hour: int = 0,
    session_start_minute: int = 0,
    session_end_minute: int = 30,
    buy_enable: bool = True,
    sell_enable: bool = True,
    profit_target: float = 5.0,
    reverse_only: bool = False,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """
    Trend Break chart sim — markers only for trades that actually happen.

    The setup candle arms a stop for the next candle only. BUY/SELL marker is
    drawn on the candle where the stop fills (nothing for unfilled setups).
    TG where the target is hit (fill candle included). EXIT where an opposite
    fill reverses the position, or the day-extreme SL is hit on a later candle
    (SL first when one candle touches both).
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
    bull_col = df["is_bull"].tolist() if "is_bull" in df.columns else [None] * n
    times = df["time"].tolist() if "time" in df.columns else [None] * n
    try:
        from shared.timezone_utils import in_ist_session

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
    try:
        from engine.session import ist_day_key

        day_keys = [ist_day_key(t, 0.0) if t is not None else "" for t in times]
    except Exception:
        day_keys = [""] * n

    pt = float(profit_target) if profit_target and float(profit_target) > 0 else 0.0
    # side → (setup_bar, stop_level)
    pend: dict[int, Optional[tuple[int, float]]] = {1: None, -1: None}
    # (side, entry, sl, tp)
    pos: Optional[tuple[int, float, float, float]] = None
    day = None
    day_hi, day_lo = float("-inf"), float("inf")
    need_touch_side = 0

    for i in range(n):
        o, h, l, c = float(opens[i]), float(highs[i]), float(lows[i]), float(closes[i])
        cur_bull = None if pd.isna(bull_col[i]) else bool(bull_col[i])
        if day_keys[i] != day:
            day = day_keys[i]
            day_hi, day_lo = float("-inf"), float("inf")
        # SL = day extreme of the closed candles before the fill candle (live parity)
        prev_hi, prev_lo = day_hi, day_lo
        day_hi, day_lo = max(day_hi, h), min(day_lo, l)

        filled_now = False
        for side in (1, -1):
            p = pend[side]
            if p is None or i <= p[0]:
                continue
            level = p[1]
            hit = (h >= level) if side == 1 else (l <= level)
            if not hit:
                continue
            pend[side] = None
            if pos is not None and pos[0] == side:
                continue
            fill = max(o, level) if side == 1 else min(o, level)
            if pos is not None:
                if pos[0] == 1:
                    exit_buy[i] = True
                else:
                    exit_sell[i] = True
            if side == 1:
                sl = prev_lo if np.isfinite(prev_lo) else l
                pos = (1, fill, sl, fill + pt)
                buy_arm[i] = True
            else:
                sl = prev_hi if np.isfinite(prev_hi) else h
                pos = (-1, fill, sl, fill - pt)
                sell_arm[i] = True
            filled_now = True

        # Cancel any still-unfilled stop if the Magic line flipped against it
        if cur_bull is not None:
            if not cur_bull and pend[1] is not None:
                pend[1] = None
            if cur_bull and pend[-1] is not None:
                pend[-1] = None

        if pos is not None and not reverse_only:
            side, ent, sl, tp = pos
            hit_sl = (not filled_now) and ((l <= sl) if side == 1 else (h >= sl))
            hit_tp = pt > 0 and ((h >= tp) if side == 1 else (l <= tp))
            if hit_sl:
                if side == 1:
                    exit_buy[i] = True
                else:
                    exit_sell[i] = True
                pos = None
            elif hit_tp:
                if side == 1:
                    tp_buy[i] = True
                else:
                    tp_sell[i] = True
                need_touch_side = side
                pos = None

        if need_touch_side != 0 and magic_line_touched(h, l, float(magic[i])):
            # Price came back to the Magic line after TG → re-entries allowed again
            need_touch_side = 0

        if not in_sess[i] or not np.isfinite(magic[i]):
            continue
        req_touch = cur_bull is not None and need_touch_side == (1 if cur_bull else -1)
        side, level = trend_break_setup(
            open_=o,
            high=h,
            low=l,
            close=c,
            magic=float(magic[i]),
            is_bull=cur_bull,
            buy_enable=buy_enable,
            sell_enable=sell_enable,
            require_touch=req_touch,
        )
        if side == 0 or level is None or (pos is not None and pos[0] == side):
            continue
        pend[side] = (i, float(level))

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
