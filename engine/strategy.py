"""
Live strategy — 1:1 rules with run_red_candle_backtest (incremental state).
Orders are NOT sent here; caller (loop) uses broker after decisions.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class PendingOrder:
    side: int  # 1 BUY, -1 SELL
    level: float
    bar_ts: int
    signal_id: Optional[int] = None
    broker_ticket: Optional[int] = None
    # True if pending cancelled without fill (adverse STEP only; no opposite-candle miss)
    missed: bool = False
    # Cross Break: SL fixed by the cross candle (None → settings SL mode)
    sl: Optional[float] = None


@dataclass
class PaperLeg:
    """In-memory leg before/with broker ticket."""

    side: int
    entry: float
    sl: float
    tp: float
    entry_ts: int
    lot: float = 0.01
    ticket: Optional[int] = None
    signal_bar_ts: Optional[int] = None
    idem_key: Optional[str] = None


@dataclass
class StrategyDecision:
    """Actions for the engine loop to execute."""

    cancel_pending_sides: list[int] = field(default_factory=list)
    step_close_sides: list[int] = field(default_factory=list)  # close @ market (bar open / bid-ask)
    # Opposite SIGNAL exit (BUY signal → flatten SELLs, and mirror)
    signal_close_sides: list[int] = field(default_factory=list)
    step_exit_price: Optional[float] = None
    fills: list[dict] = field(default_factory=list)  # {side, fill, sl, tp, signal_bar_ts, idem_key}
    sl_tp_closes: list[dict] = field(default_factory=list)  # {ticket|leg_idx, price, reason}
    new_pending: list[PendingOrder] = field(default_factory=list)
    clear_pending_sides: list[int] = field(default_factory=list)
    expired_pendings: list[PendingOrder] = field(default_factory=list)
    # Old standing stop replaced by a better stack level (cancel broker, not EXPIRED)
    replaced_pendings: list[PendingOrder] = field(default_factory=list)


@dataclass
class StrategyState:
    leg_dir: int = 0
    last_entry: dict = field(default_factory=lambda: {1: None, -1: None})
    # Last ARM/FILL price for gap (stops signal spam); reset on new step leg
    last_arm_px: dict = field(default_factory=lambda: {1: None, -1: None})
    pending: dict = field(default_factory=lambda: {1: None, -1: None})
    day_key: Optional[str] = None
    day_high: float = float("-inf")
    day_low: float = float("inf")
    prev_high: float = float("nan")
    prev_low: float = float("nan")
    prev_magic: float = float("nan")
    prev_close: float = float("nan")
    # Colour of previous closed candle — break only vs same-colour structure
    prev_was_green: bool = False
    prev_was_red: bool = False
    # Logic 2 flat setup (touch bar); trigger on later break of this level
    flat_setup_side: int = 0
    flat_setup_level: Optional[float] = None
    # Trend Break: after TG in a trend, re-entry on the same side needs a Magic touch
    need_touch_side: int = 0
    # Last armed side idea — blocks dual same-side until EXIT/TG
    signal_side: int = 0
    # Consecutive bars with same Magic color (1 = first turning bar)
    color_streak: int = 0
    magic: float = float("nan")
    is_bull: bool = False
    legs: list[PaperLeg] = field(default_factory=list)
    tp_count: int = 0
    sl_count: int = 0
    step_count: int = 0
    signals_today: int = 0
    today_pnl: float = 0.0
    sent_keys: set = field(default_factory=set)

    def reset_day(self, day_key: str) -> None:
        self.day_key = day_key
        self.day_high = float("-inf")
        self.day_low = float("inf")
        self.signals_today = 0
        self.today_pnl = 0.0
        # keep legs / pending across day if overnight; day H/L reset


class LiveStrategy:
    def __init__(
        self,
        *,
        reentry_gap: float = 3.0,
        profit_target: float = 15.0,
        lot: float = 0.01,
        buy_lot: Optional[float] = None,
        sell_lot: Optional[float] = None,
        point_value: float = 100.0,
        max_buy_legs: int = 9999,
        max_sell_legs: int = 9999,
        buy_enable: bool = True,
        sell_enable: bool = True,
        buy_sl_mode: str = "day_extreme",
        sell_sl_mode: str = "day_extreme",
        buy_sl_manual: Optional[float] = None,
        sell_sl_manual: Optional[float] = None,
        tp_mode: str = "fixed_points",
        tp_manual_price: Optional[float] = None,
        pending_expire_bars: int = 1,
        use_broker_pending: bool = True,
        strategy_mode: str = "classic",
    ):
        from engine.arm_signals import normalize_strategy_mode

        self.strategy_mode = normalize_strategy_mode(strategy_mode)
        self.reentry_gap = reentry_gap
        self.profit_target = profit_target
        self.lot = lot
        self.buy_lot = float(buy_lot) if buy_lot is not None else float(lot)
        self.sell_lot = float(sell_lot) if sell_lot is not None else float(lot)
        self.point_value = point_value
        self.max_buy_legs = max_buy_legs
        self.max_sell_legs = max_sell_legs
        self.buy_enable = buy_enable
        self.sell_enable = sell_enable
        self.buy_sl_mode = buy_sl_mode
        self.sell_sl_mode = sell_sl_mode
        self.buy_sl_manual = buy_sl_manual
        self.sell_sl_manual = sell_sl_manual
        self.tp_mode = tp_mode
        self.tp_manual_price = tp_manual_price
        self.pending_expire_bars = max(1, int(pending_expire_bars))
        # Live: MT5 BUY_STOP/SELL_STOP; sim keeps tick→market fills
        self.use_broker_pending = bool(use_broker_pending)
        self.state = StrategyState()

    def apply_settings(self, **kwargs: Any) -> None:
        for k, v in kwargs.items():
            if not hasattr(self, k) or v is None:
                continue
            if k in ("buy_enable", "sell_enable"):
                if isinstance(v, str):
                    v = v.strip().lower() in ("1", "true", "yes", "on")
                else:
                    v = bool(v)
            elif k in ("lot", "buy_lot", "sell_lot"):
                v = float(v)
            elif k == "strategy_mode":
                from engine.arm_signals import normalize_strategy_mode

                v = normalize_strategy_mode(v)
            setattr(self, k, v)
        # Keep legacy lot aligned if only one side lot was updated
        if "buy_lot" in kwargs and kwargs["buy_lot"] is not None and "lot" not in kwargs:
            self.lot = float(self.buy_lot)

    def lot_for(self, side: int) -> float:
        if int(side) == 1:
            return float(self.buy_lot if self.buy_lot is not None else self.lot)
        return float(self.sell_lot if self.sell_lot is not None else self.lot)

    def _sl_for(self, side: int, entry: Optional[float] = None) -> float:
        """
        Resolve stop-loss price.
        manual mode: buy_sl_manual / sell_sl_manual are POINTS from entry
          BUY  → entry - points
          SELL → entry + points
        day_extreme: today's IST day low (BUY) / day high (SELL).
        """
        if side == 1:
            if self.buy_sl_mode == "manual" and self.buy_sl_manual is not None:
                pts = abs(float(self.buy_sl_manual))
                if entry is None:
                    raise ValueError("manual BUY SL needs entry price")
                return float(entry) - pts
            return float(self.state.day_low)
        if self.sell_sl_mode == "manual" and self.sell_sl_manual is not None:
            pts = abs(float(self.sell_sl_manual))
            if entry is None:
                raise ValueError("manual SELL SL needs entry price")
            return float(entry) + pts
        return float(self.state.day_high)

    def _is_reverse_only(self) -> bool:
        return self.strategy_mode == "trend_break" and str(self.tp_mode or "").lower() == "reverse_only"

    def sl_for_pending(self, p: Optional["PendingOrder"], side: int, entry: float) -> float:
        if self._is_reverse_only():
            return 0.0
        if p is not None and getattr(p, "sl", None) is not None:
            return float(p.sl)
        return self._sl_for(side, entry)

    def _tp_for(self, side: int, fill: float) -> float:
        if self._is_reverse_only():
            return 0.0
        if self.tp_mode == "manual_price" and self.tp_manual_price is not None:
            return float(self.tp_manual_price)
        return fill + self.profit_target if side == 1 else fill - self.profit_target

    def _count_side(self, side: int) -> int:
        return sum(1 for leg in self.state.legs if leg.side == side)

    def on_closed_bar(
        self,
        *,
        bar_ts: int,
        open_: float,
        high: float,
        low: float,
        close: float,
        magic: float,
        step_up: bool,
        step_dn: bool,
        in_session: bool,
        day_key: str,
        arms_enabled: bool = True,
        is_bull: bool | None = None,
    ) -> StrategyDecision:
        """
        Order of ops (same as backtest):
        1) fills are tick-path in live; on bar we still process STEP + arm
        2) adverse STEP → flatten side
        3) update day H/L
        4) arm pendings if session
        """
        if self.strategy_mode in ("cross_break", "trend_break"):
            return self._on_closed_bar_cross(
                bar_ts=bar_ts,
                open_=open_,
                high=high,
                low=low,
                close=close,
                magic=magic,
                step_up=step_up,
                step_dn=step_dn,
                in_session=in_session,
                day_key=day_key,
                arms_enabled=arms_enabled,
                is_bull=is_bull,
            )

        st = self.state
        d = StrategyDecision()

        if st.day_key != day_key:
            st.reset_day(day_key)

        # Adverse STEP first (uses open as exit price) — only pending cancel path (doc)
        for adverse_side, event in ((-1, step_up), (1, step_dn)):
            if not event:
                continue
            old_p = st.pending.get(adverse_side)
            d.clear_pending_sides.append(adverse_side)
            st.pending[adverse_side] = None
            if old_p is not None:
                old_p.missed = True
                d.expired_pendings.append(old_p)
            if any(leg.side == adverse_side for leg in st.legs):
                d.step_close_sides.append(adverse_side)
                d.step_exit_price = float(open_)
            # Entry closed by adverse STEP → wipe that side's reentry gap
            st.last_entry[adverse_side] = None
            st.last_arm_px[adverse_side] = None
            if st.signal_side == adverse_side:
                st.signal_side = 0

        # Update day H/L
        if high > st.day_high:
            st.day_high = float(high)
        if low < st.day_low:
            st.day_low = float(low)

        # New step leg → reset that side's re-entry gap reference
        from engine.arm_signals import (
            decide_arm,
            flat_touch_setup_side,
            flat_touch_trigger,
            gap_allows,
            update_leg_dir,
        )

        prev_leg = st.leg_dir
        st.leg_dir = update_leg_dir(st.leg_dir, step_up, step_dn)
        leg_just_flipped = st.leg_dir != prev_leg
        # Reset gap only for a fresh side with NO open leg and NO standing pending.
        # Pending still live ⇒ keep last_arm_px so near re-arms stay gap-blocked
        # (21:37 BUY → 21:38 STEP UP must not wipe gap → 21:42 near BUY).
        if leg_just_flipped:
            if (
                st.leg_dir == 1
                and not any(leg.side == 1 for leg in st.legs)
                and st.pending.get(1) is None
            ):
                st.last_entry[1] = None
                st.last_arm_px[1] = None
            elif (
                st.leg_dir == -1
                and not any(leg.side == -1 for leg in st.legs)
                and st.pending.get(-1) is None
            ):
                st.last_entry[-1] = None
                st.last_arm_px[-1] = None

        st.magic = float(magic) if magic == magic else st.magic  # NaN-safe
        prev_bull = bool(st.is_bull)
        had_color = st.prev_magic == st.prev_magic  # prior bar had Magic
        # Prefer CCI Magic color from indicator; fall back to step
        if is_bull is not None:
            st.is_bull = bool(is_bull)
        elif step_up:
            st.is_bull = True
        elif step_dn:
            st.is_bull = False
        # First turning blue/red bar: no arm. Streak tracks established color.
        color_just_flipped = had_color and (st.is_bull != prev_bull)
        if color_just_flipped or st.color_streak <= 0:
            st.color_streak = 1
        else:
            st.color_streak = int(st.color_streak) + 1

        # Legs that STEP already marked closed this bar count as gone for "flat"
        closing = set(d.step_close_sides)
        is_flat = (
            not any(leg.side not in closing for leg in st.legs)
            and st.pending.get(1) is None
            and st.pending.get(-1) is None
        )

        # Arm: Logic2 flat-touch, else trend decide_arm; Logic1 opposite-signal exit
        if arms_enabled and in_session and magic == magic:  # finite magic
            import math

            if not math.isfinite(magic):
                st.prev_high = float(high)
                st.prev_low = float(low)
                st.prev_close = float(close)
                st.prev_was_green = bool(close > open_)
                st.prev_was_red = bool(close < open_)
                st.prev_magic = float(magic) if magic == magic else st.prev_magic
                return d

            # Trend: BUY breaks a GREEN bar's high; SELL breaks a RED bar's low
            prev_hi_ok = st.prev_high == st.prev_high
            prev_lo_ok = st.prev_low == st.prev_low
            green_break = (
                (close > open_)
                and bool(st.prev_was_green)
                and (high > st.prev_high if prev_hi_ok else False)
            )
            red_break = (
                (close < open_)
                and bool(st.prev_was_red)
                and (low < st.prev_low if prev_lo_ok else False)
            )

            # Logic 2 — WITH Magic color + touch setup, then later break
            want_setup = 1 if st.is_bull else -1
            if not is_flat or (
                st.flat_setup_side != 0 and st.flat_setup_side != want_setup
            ):
                st.flat_setup_side = 0
                st.flat_setup_level = None

            from_flat = False
            side = 0
            # Logic2 trigger may fire even on STEP bar if setup was already armed
            # (blue already on — STEP UP must not eat the green break).
            if not color_just_flipped:
                side = flat_touch_trigger(
                    is_flat=is_flat,
                    is_bull=bool(st.is_bull),
                    setup_side=int(st.flat_setup_side),
                    setup_level=st.flat_setup_level,
                    high=float(high),
                    low=float(low),
                    open_=float(open_),
                    close=float(close),
                    buy_enable=self.buy_enable,
                    sell_enable=self.sell_enable,
                )
                if side != 0:
                    from_flat = True
                    st.flat_setup_side = 0
                    st.flat_setup_level = None
                elif not leg_just_flipped:
                    setup_side, setup_lvl = flat_touch_setup_side(
                        is_flat=is_flat,
                        is_bull=bool(st.is_bull),
                        high=float(high),
                        low=float(low),
                        open_=float(open_),
                        close=float(close),
                        magic=float(magic),
                        buy_enable=self.buy_enable,
                        sell_enable=self.sell_enable,
                    )
                    if setup_side != 0 and setup_lvl is not None:
                        st.flat_setup_side = int(setup_side)
                        st.flat_setup_level = float(setup_lvl)

            if side == 0:
                side = decide_arm(
                    leg_dir=st.leg_dir,
                    step_up=step_up,
                    step_dn=step_dn,
                    is_bull=st.is_bull,
                    green_break=green_break,
                    red=red_break,
                    close=close,
                    magic=float(magic),
                    buy_enable=self.buy_enable,
                    sell_enable=self.sell_enable,
                    leg_just_flipped=leg_just_flipped,
                    color_just_flipped=color_just_flipped,
                    color_streak=int(st.color_streak),
                    prev_close=float(st.prev_close),
                    prev_magic=float(st.prev_magic),
                )

            if side != 0:
                # Logic 1 — opposite SIGNAL flattens the other side
                opp = -int(side)
                opp_open = any(
                    leg.side == opp and leg.side not in closing for leg in st.legs
                )
                old_opp = st.pending.get(opp)
                # BUY↔SELL (or SELL↔BUY): reset gap so first entry after flip is free
                side_flip = (
                    opp_open
                    or old_opp is not None
                    or st.last_entry.get(opp) is not None
                    or st.last_arm_px.get(opp) is not None
                )
                if opp_open:
                    d.signal_close_sides.append(opp)
                    d.step_exit_price = float(close)
                if old_opp is not None:
                    old_opp.missed = True
                    d.expired_pendings.append(old_opp)
                    d.clear_pending_sides.append(opp)
                    st.pending[opp] = None
                if side_flip:
                    st.last_entry[opp] = None
                    st.last_arm_px[opp] = None
                    st.last_entry[side] = None
                    st.last_arm_px[side] = None
                    if st.signal_side == opp:
                        st.signal_side = 0

                # One trade only: already in BUY → no second BUY (same for SELL)
                already_same = any(
                    leg.side == side and leg.side not in closing for leg in st.legs
                )
                if not already_same:
                    level = float(high if side == 1 else low)
                    existing = st.pending.get(side)
                    # Open signal idea (expired pending) → no dual same-side arm
                    if st.signal_side == side and existing is None:
                        better = False
                    else:
                        better = True
                    if existing is not None:
                        better = (
                            level < float(existing.level) - 1e-9
                            if side == 1
                            else level > float(existing.level) + 1e-9
                        )
                    if better:
                        ref = st.last_arm_px.get(side)
                        if ref is None:
                            ref = st.last_entry.get(side)
                        # Logic 2 from flat skips gap; trend reentry still needs gap
                        # (gap already wiped above on BUY↔SELL flip)
                        if from_flat or gap_allows(side, level, ref, self.reentry_gap):
                            if existing is not None:
                                d.replaced_pendings.append(existing)
                            armed = PendingOrder(side=side, level=level, bar_ts=bar_ts)
                            st.pending[armed.side] = armed
                            st.last_arm_px[side] = level
                            st.signal_side = int(side)
                            d.new_pending.append(armed)
                            st.signals_today += 1

        st.prev_high = float(high)
        st.prev_low = float(low)
        st.prev_close = float(close)
        st.prev_was_green = bool(close > open_)
        st.prev_was_red = bool(close < open_)
        if magic == magic:
            st.prev_magic = float(magic)
        return d

    def _on_closed_bar_cross(
        self,
        *,
        bar_ts: int,
        open_: float,
        high: float,
        low: float,
        close: float,
        magic: float,
        step_up: bool,
        step_dn: bool,
        in_session: bool,
        day_key: str,
        arms_enabled: bool,
        is_bull: bool | None,
    ) -> StrategyDecision:
        """
        Cross Break / Trend Break modes: no Logic1/Logic2, no gap, no STEP exit.
        Stop armed on the setup candle lives for the next candle only;
        legs exit by their SL / target. Trend Break SL comes from sl_mode
        settings and an opposite fill reverses (loop closes the other side).
        """
        import math

        from engine.arm_signals import cross_break_setup, trend_break_setup, update_leg_dir

        st = self.state
        d = StrategyDecision()
        if st.day_key != day_key:
            st.reset_day(day_key)

        # Cross Break: next candle closed without a fill → stop expires.
        # Trend Break: stop stays active for any later candle until Magic flips colour.
        if self.strategy_mode == "cross_break":
            for side in (1, -1):
                p = st.pending.get(side)
                if p is None or int(p.bar_ts) >= int(bar_ts):
                    continue
                p.missed = True
                d.expired_pendings.append(p)
                d.clear_pending_sides.append(side)
                st.pending[side] = None

        if high > st.day_high:
            st.day_high = float(high)
        if low < st.day_low:
            st.day_low = float(low)

        st.leg_dir = update_leg_dir(st.leg_dir, step_up, step_dn)
        st.magic = float(magic) if magic == magic else st.magic
        prev_bull = bool(st.is_bull)
        had_color = st.prev_magic == st.prev_magic
        if is_bull is not None:
            st.is_bull = bool(is_bull)
        elif step_up:
            st.is_bull = True
        elif step_dn:
            st.is_bull = False
        if (had_color and st.is_bull != prev_bull) or st.color_streak <= 0:
            st.color_streak = 1
        else:
            st.color_streak = int(st.color_streak) + 1
        st.flat_setup_side = 0
        st.flat_setup_level = None
        if st.need_touch_side != 0 and magic == magic and low <= magic <= high:
            # Price came back to the Magic line after TG → re-entries allowed again
            st.need_touch_side = 0
        if self.strategy_mode == "trend_break":
            for side in (1, -1):
                p = st.pending.get(side)
                if p is None:
                    continue
                if (side == 1 and not st.is_bull) or (side == -1 and st.is_bull):
                    p.missed = True
                    d.expired_pendings.append(p)
                    d.clear_pending_sides.append(side)
                    st.pending[side] = None

        if arms_enabled and in_session and magic == magic and math.isfinite(magic):
            trend = self.strategy_mode == "trend_break"
            if trend:
                req_touch = st.need_touch_side == (1 if st.is_bull else -1)
                side, level = trend_break_setup(
                    open_=float(open_),
                    high=float(high),
                    low=float(low),
                    close=float(close),
                    magic=float(magic),
                    is_bull=bool(st.is_bull),
                    buy_enable=self.buy_enable,
                    sell_enable=self.sell_enable,
                    require_touch=req_touch,
                )
                sl = None
            else:
                side, level, sl = cross_break_setup(
                    open_=float(open_),
                    high=float(high),
                    low=float(low),
                    close=float(close),
                    magic=float(magic),
                    prev_magic=float(st.prev_magic),
                    prev_close=float(st.prev_close),
                    buy_enable=self.buy_enable,
                    sell_enable=self.sell_enable,
                    is_bull=bool(st.is_bull),
                )
            already_same = any(leg.side == side for leg in st.legs)
            if side != 0 and level is not None and (trend or sl is not None) and not already_same:
                existing = st.pending.get(side)
                if existing is not None:
                    d.replaced_pendings.append(existing)
                armed = PendingOrder(
                    side=side,
                    level=float(level),
                    bar_ts=bar_ts,
                    sl=float(sl) if sl is not None else None,
                )
                st.pending[side] = armed
                st.signal_side = int(side)
                d.new_pending.append(armed)
                st.signals_today += 1

        st.prev_high = float(high)
        st.prev_low = float(low)
        st.prev_close = float(close)
        st.prev_was_green = bool(close > open_)
        st.prev_was_red = bool(close < open_)
        if magic == magic:
            st.prev_magic = float(magic)
        return d

    def on_tick(
        self,
        *,
        bid: float,
        ask: float,
        high_forming: Optional[float] = None,
        low_forming: Optional[float] = None,
        now_ts: Optional[int] = None,
    ) -> StrategyDecision:
        """Fill pendings (sim) + SL/TP. Live fills come from MT5 pending stops (loop)."""
        st = self.state
        d = StrategyDecision()
        h = high_forming if high_forming is not None else max(bid, ask)
        l = low_forming if low_forming is not None else min(bid, ask)

        for side in (1, -1):
            p = st.pending.get(side)
            if p is None:
                continue

            # Live: MT5 stop stays until fill or adverse STEP — fill via broker sync
            if self.use_broker_pending:
                continue

            # Sim: keep pending until price hits level (miss/STEP handled on closed bar)
            level = p.level
            hit = (h >= level) if side == 1 else (l <= level)
            if not hit:
                continue
            if side == 1:
                fill = ask if ask > level else level
            else:
                fill = bid if bid < level else level

            prev = st.last_entry[side]
            gap_ok = self.strategy_mode in ("cross_break", "trend_break") or prev is None or (
                (prev - fill >= self.reentry_gap) if side == 1 else (fill - prev >= self.reentry_gap)
            )
            max_ok = (
                self._count_side(side) < (self.max_buy_legs if side == 1 else self.max_sell_legs)
            )
            enabled = self.buy_enable if side == 1 else self.sell_enable
            idem = f"{side}:{level}:{p.bar_ts}"
            if idem in st.sent_keys:
                st.pending[side] = None
                d.clear_pending_sides.append(side)
                continue

            if gap_ok and max_ok and enabled:
                sl = self.sl_for_pending(p, side, fill)
                tp = self._tp_for(side, fill)
                d.fills.append(
                    {
                        "side": side,
                        "fill": float(fill),
                        "sl": float(sl),
                        "tp": float(tp),
                        "signal_bar_ts": p.bar_ts,
                        "idem_key": idem,
                        "lot": self.lot_for(side),
                    }
                )
            st.pending[side] = None
            d.clear_pending_sides.append(side)

        # SL / TP on open legs (use bid/ask)
        for idx, leg in enumerate(list(st.legs)):
            side = leg.side
            px_sl = bid if side == 1 else ask
            px_tp = bid if side == 1 else ask
            # more accurate: BUY SL when bid<=sl, TP when bid>=tp
            hit_sl = leg.sl > 0 and ((bid <= leg.sl) if side == 1 else (ask >= leg.sl))
            hit_tp = leg.tp > 0 and ((bid >= leg.tp) if side == 1 else (ask <= leg.tp))
            if hit_sl:
                d.sl_tp_closes.append(
                    {
                        "leg_idx": idx,
                        "ticket": leg.ticket,
                        "side": side,
                        "price": float(leg.sl),
                        "reason": "SL",
                    }
                )
            elif hit_tp:
                d.sl_tp_closes.append(
                    {
                        "leg_idx": idx,
                        "ticket": leg.ticket,
                        "side": side,
                        "price": float(leg.tp),
                        "reason": "TP",
                    }
                )
        return d

    def register_fill(self, fill: dict, ticket: Optional[int], entry_ts: int) -> PaperLeg:
        side = int(fill["side"])
        leg = PaperLeg(
            side=side,
            entry=float(fill["fill"]),
            sl=float(fill["sl"]),
            tp=float(fill["tp"]),
            entry_ts=entry_ts,
            lot=float(fill.get("lot", self.lot_for(side))),
            ticket=ticket,
            signal_bar_ts=fill.get("signal_bar_ts"),
            idem_key=fill.get("idem_key"),
        )
        self.state.legs.append(leg)
        self.state.last_entry[side] = leg.entry
        self.state.last_arm_px[side] = leg.entry
        if leg.idem_key:
            self.state.sent_keys.add(leg.idem_key)
        return leg

    def remove_legs_by_side(self, side: int) -> list[PaperLeg]:
        kept: list[PaperLeg] = []
        removed: list[PaperLeg] = []
        for leg in self.state.legs:
            if leg.side == side:
                removed.append(leg)
            else:
                kept.append(leg)
        self.state.legs = kept
        return removed

    def remove_leg_at(self, idx: int) -> Optional[PaperLeg]:
        if idx < 0 or idx >= len(self.state.legs):
            return None
        return self.state.legs.pop(idx)

    def remove_by_ticket(self, ticket: int) -> Optional[PaperLeg]:
        for i, leg in enumerate(self.state.legs):
            if leg.ticket == ticket:
                return self.state.legs.pop(i)
        return None

    def pnl_points(self, side: int, entry: float, exit_price: float, lot: float) -> float:
        return (exit_price - entry) * side * lot * self.point_value
