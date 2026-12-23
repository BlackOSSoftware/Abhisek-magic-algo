"""
Main live loop — tick / strategy-TF close / control poll.
Hot path: no DB awaits, no HTTP, snapshot fire-and-forget.
"""

from __future__ import annotations

import math
import sys
import threading
import time
from pathlib import Path
from typing import Optional

import pandas as pd

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from engine.broker_mt5 import BrokerMT5
from engine.control import ControlChannel
from engine.magic import MagicIncremental
from engine.publisher import SnapshotPublisher
from engine.risk import RiskGate, RiskLimits
from engine.session import ist_day_key, session_active
from engine.state import LiveState
from engine.strategy import LiveStrategy
from shared.config import ALLOWED_TIMEFRAMES, Settings, load_settings, timeframe_seconds
from shared.types import EngineStatus, OpenLeg, PendingLevel
from store.writer import EventWriter


class LiveEngine:
    def __init__(
        self,
        settings: Optional[Settings] = None,
        control: Optional[ControlChannel] = None,
        publisher: Optional[SnapshotPublisher] = None,
        writer: Optional[EventWriter] = None,
        state: Optional[LiveState] = None,
    ):
        self.settings = settings or load_settings()
        self.control = control or ControlChannel()
        self.publisher = publisher or SnapshotPublisher(self.settings.redis_url)
        self.state = state or LiveState()
        self.writer = writer
        self.broker = BrokerMT5(path=self.settings.mt5_path, magic=self.settings.magic)
        self.magic = MagicIncremental(
            cci_period=self.settings.cci_period,
            atr_period=self.settings.atr_period,
            atr_multiplier=self.settings.atr_multiplier,
        )
        self.strategy = LiveStrategy(
            reentry_gap=self.settings.reentry_gap,
            profit_target=self.settings.profit_target,
            lot=self.settings.lot,
            buy_lot=getattr(self.settings, "buy_lot", self.settings.lot),
            sell_lot=getattr(self.settings, "sell_lot", self.settings.lot),
            point_value=self.settings.point_value,
            max_buy_legs=self.settings.max_buy_legs,
            max_sell_legs=self.settings.max_sell_legs,
            buy_enable=self.settings.buy_enable,
            sell_enable=self.settings.sell_enable,
            buy_sl_mode=self.settings.buy_sl_mode,
            sell_sl_mode=self.settings.sell_sl_mode,
            buy_sl_manual=self.settings.buy_sl_manual,
            sell_sl_manual=self.settings.sell_sl_manual,
            tp_mode=self.settings.tp_mode,
            tp_manual_price=self.settings.tp_manual_price,
            pending_expire_bars=getattr(self.settings, "pending_expire_bars", 1),
            use_broker_pending=False,
            strategy_mode=getattr(self.settings, "strategy_mode", "trend_break"),
        )
        self.risk = RiskGate(
            RiskLimits(
                max_buy_legs=self.settings.max_buy_legs,
                max_sell_legs=self.settings.max_sell_legs,
            )
        )
        self._thread: Optional[threading.Thread] = None
        self._feed_thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._feed_stop = threading.Event()
        self._last_bar_ts: Optional[int] = None
        self._last_m1_ts: Optional[int] = None  # alias kept for older log paths
        self._broker_offset = 0.0
        self._session_synced_symbol: Optional[str] = None
        self._paused = False
        self._chart_cache: Optional[pd.DataFrame] = None
        self._last_chart_refresh = 0.0
        self._last_refill_ts: dict[int, float] = {1: 0.0, -1: 0.0}
        self._last_reconcile = 0.0
        self._leg_miss_counts: dict[int, int] = {}
        # Feed thread + trading loop both mutate strategy.state / place orders
        self._state_lock = threading.RLock()

    def strategy_timeframe(self) -> str:
        tf = str(getattr(self.settings, "timeframe", "M1") or "M1").upper().strip()
        return tf if tf in ALLOWED_TIMEFRAMES else "M1"

    def bar_seconds(self) -> int:
        return timeframe_seconds(self.strategy_timeframe())

    def _d1_extremes(self) -> Optional[tuple[float, float]]:
        """Live day high/low = today's forming MT5 D1 candle."""
        if self.settings.sim_mode:
            return None
        try:
            d1 = self.broker.copy_rates("D1", bars=1)
        except Exception:
            return None
        if d1 is None or d1.empty:
            return None
        last = d1.iloc[-1]
        return float(last["high"]), float(last["low"])

    def _update_day_extremes_from_tick(self, bid: Optional[float]) -> None:
        """Instantly expand day_high / day_low on live ticks (0ms delay)."""
        if bid is None:
            return
        px = float(bid)
        if not math.isfinite(px) or px <= 0:
            return
        with self._state_lock:
            st = self.strategy.state
            changed = False
            if math.isfinite(st.day_high) and px > st.day_high:
                st.day_high = px
                changed = True
            if math.isfinite(st.day_low) and px < st.day_low:
                st.day_low = px
                changed = True
            if changed:
                self.state.update(day_high=st.day_high, day_low=st.day_low)

    def _copy_strategy_rates(self, bars: int = 500) -> pd.DataFrame:
        """OHLC for the configured strategy timeframe (Magic + arms)."""
        tf = self.strategy_timeframe()
        df = self.broker.copy_rates(tf, bars=int(bars))
        if self._broker_offset:
            df = df.copy()
            df["time"] = pd.to_datetime(df["time"], utc=True) + pd.Timedelta(
                hours=self._broker_offset
            )
        return df

    def _rewarm_magic_from_tf(self, *, bars: int = 1500) -> None:
        """Rebuild Magic + last closed bar pointer for current strategy TF."""
        df = self._copy_strategy_rates(bars=bars)
        closed = df.iloc[:-1].copy() if len(df) >= 2 else df.copy()
        self.magic = MagicIncremental(
            cci_period=self.settings.cci_period,
            atr_period=self.settings.atr_period,
            atr_multiplier=self.settings.atr_multiplier,
        )
        self.magic.warmup(closed)
        self._chart_cache = closed.tail(1000).copy() if len(closed) else None
        if len(closed):
            last = closed.iloc[-1]
            ts = int(pd.Timestamp(last["time"]).timestamp())
            self._last_bar_ts = ts
            self._last_m1_ts = ts
            self.strategy.state.prev_high = float(last["high"])
            self.strategy.state.prev_low = float(last["low"])
            self.strategy.state.prev_was_green = float(last["close"]) > float(last["open"])
            self.strategy.state.prev_was_red = float(last["close"]) < float(last["open"])
            self.strategy.state.magic = self.magic.last_magic
            self.strategy.state.is_bull = self.magic.last_is_bull
            if self.magic.last_step_up:
                self.strategy.state.leg_dir = 1
            elif self.magic.last_step_dn:
                self.strategy.state.leg_dir = -1

    # ── lifecycle ─────────────────────────────────────────────

    def start_market_feed(self) -> None:
        """Always-on MT5 tick + chart refresh (even when trading STOPPED)."""
        if self._feed_thread and self._feed_thread.is_alive():
            return
        self._feed_stop.clear()
        self._feed_thread = threading.Thread(
            target=self._market_feed_loop, name="market-feed", daemon=True
        )
        self._feed_thread.start()

    def start_background(self) -> None:
        self.start_market_feed()
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self.run, name="live-engine", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._feed_stop.set()
        if self._thread:
            self._thread.join(timeout=timeout)
        if self._feed_thread:
            self._feed_thread.join(timeout=min(2.0, timeout))

    def _market_feed_loop(self) -> None:
        """Poll ticks ~5Hz and strategy-TF chart ~2s — powers header + chart while idle."""
        while not self._feed_stop.is_set():
            try:
                if self.ensure_market_data():
                    now = time.time()
                    # Refresh chart cache periodically so UI sees new candles
                    if now - self._last_chart_refresh >= 2.0:
                        self._last_chart_refresh = now
                        try:
                            df = self._copy_strategy_rates(bars=500)
                            with self._state_lock:
                                if len(df) >= 2:
                                    closed = df.iloc[:-1]
                                    self._chart_cache = closed.tail(500).copy()
                                    # Watch breakout = last closed bar high/low
                                    last_c = closed.iloc[-1]
                                    self.strategy.state.prev_high = float(last_c["high"])
                                    self.strategy.state.prev_low = float(last_c["low"])
                                    self.strategy.state.prev_was_green = float(last_c["close"]) > float(
                                        last_c["open"]
                                    )
                                    self.strategy.state.prev_was_red = float(last_c["close"]) < float(
                                        last_c["open"]
                                    )
                                # keep day extremes + magic side fresh for UI
                                if self._chart_cache is not None and not self._chart_cache.empty:
                                    times = pd.to_datetime(self._chart_cache["time"], utc=True)
                                    days = times.dt.tz_convert("Asia/Kolkata").dt.strftime("%Y-%m-%d")
                                    day = str(days.iloc[-1])
                                    today = self._chart_cache[days == day]
                                    if len(today):
                                        # Must reset_day on IST rollover — assigning day_key
                                        # alone skipped strategy.reset_day and froze counters.
                                        if self.strategy.state.day_key != day:
                                            self.strategy.state.reset_day(day)
                                            try:
                                                self._restore_today_stats_from_db()
                                            except Exception:
                                                pass
                                        d1 = self._d1_extremes()
                                        hi, lo = d1 if d1 is not None else (
                                            float(today["high"].max()),
                                            float(today["low"].min()),
                                        )
                                        self.strategy.state.day_high = hi
                                        self.strategy.state.day_low = lo
                                        self.state.update(
                                            day_key=day,
                                            day_high=self.strategy.state.day_high,
                                            day_low=self.strategy.state.day_low,
                                            today_pnl=round(self.strategy.state.today_pnl, 2),
                                        )
                                    try:
                                        from engine.magic import compute_full

                                        tip = compute_full(
                                            self._chart_cache.tail(80),
                                            cci_period=self.settings.cci_period,
                                            atr_multiplier=self.settings.atr_multiplier,
                                            atr_period=self.settings.atr_period,
                                        )
                                        last = tip.iloc[-1]
                                        if pd.notna(last.get("magic_trend")):
                                            is_bull = bool(last["is_bull"])
                                            # leg_dir follows LAST STEP, not CCI is_bull
                                            # (is_bull alone caused false buy/sell arms)
                                            import numpy as np

                                            mag = tip["magic_trend"].to_numpy(dtype=float)
                                            leg_dir = 0
                                            for i in range(1, len(mag)):
                                                if not (
                                                    np.isfinite(mag[i]) and np.isfinite(mag[i - 1])
                                                ):
                                                    continue
                                                if mag[i] > mag[i - 1]:
                                                    leg_dir = 1
                                                elif mag[i] < mag[i - 1]:
                                                    leg_dir = -1
                                            self.state.update(
                                                magic_trend=float(last["magic_trend"]),
                                                is_bull=is_bull,
                                                leg_dir=leg_dir,
                                            )
                                            self.strategy.state.magic = float(last["magic_trend"])
                                            self.strategy.state.is_bull = is_bull
                                            if leg_dir != 0:
                                                self.strategy.state.leg_dir = leg_dir
                                    except Exception:
                                        pass
                        except Exception:
                            pass
                    # Keep open MT5 positions + pendings visible even when algo STOPPED
                    now_r = time.time()
                    with self._state_lock:
                        if now_r - self._last_reconcile >= 1.0:
                            self._last_reconcile = now_r
                            self._reconcile_broker_legs()
                            self._adopt_broker_pendings()
                        # Always push breakout/gap price lines to UI (even when STOPPED)
                        self._refresh_state_from_strategy()
                    self._publish()
            except Exception as exc:
                self.state.update(error=str(exc), mt5_connected=False)
                self._publish()
            self._feed_stop.wait(0.2)

    def run(self) -> None:
        self.state.set_engine(EngineStatus.INITIALIZING)
        self._publish()
        try:
            self._bootstrap()
            self.state.set_engine(EngineStatus.RUNNING)
            self._emit("engine_start", {"symbol": self.settings.symbol})
            self._loop()
        except Exception as exc:
            self.state.set_engine(EngineStatus.ERROR, error=str(exc))
            self._emit("engine_error", {"error": str(exc)})
            self._publish()
        finally:
            if self.state.engine != EngineStatus.ERROR:
                self.state.set_engine(EngineStatus.STOPPED)
            self._publish()

    def _bootstrap(self) -> None:
        s = self.settings
        self.state.update(symbol=s.symbol, magic=s.magic, settings=s.to_public_dict())
        if s.sim_mode:
            self.state.update(mt5_connected=False, broker_connected=False)
            # Warmup empty — sim waits for injected bars in tests
            return

        if not self.broker.connect():
            raise RuntimeError(f"MT5 connect failed: {self.broker.last_error}")
        resolved = self.broker.resolve_symbol(s.symbol)
        self.state.update(
            symbol=resolved,
            mt5_connected=True,
            broker_connected=True,
        )
        acct = self.broker.account_info()
        if acct:
            self.state.update(account_login=acct.get("login"))

        # Keep raw MT5 server clock (0 offset) so chart + session match MT5 terminal
        self._broker_offset = 0.0

        # Day extremes stay M1 (finer); Magic/arms warm on strategy timeframe
        try:
            m1 = self.broker.copy_rates_m1(bars=1500)
            if self._broker_offset:
                m1 = m1.copy()
                m1["time"] = pd.to_datetime(m1["time"], utc=True) + pd.Timedelta(
                    hours=self._broker_offset
                )
            m1_closed = m1.iloc[:-1].copy() if len(m1) >= 2 else m1.copy()
            if len(m1_closed):
                last_m1 = m1_closed.iloc[-1]
                day = ist_day_key(last_m1["time"], 0.0)
                times = pd.to_datetime(m1_closed["time"], utc=True)
                days = times.dt.tz_convert("Asia/Kolkata").dt.strftime("%Y-%m-%d")
                today = m1_closed[days == day]
                if len(today):
                    self.strategy.state.day_key = day
                    self.strategy.state.day_high = float(today["high"].max())
                    self.strategy.state.day_low = float(today["low"].min())
        except Exception:
            pass

        self._rewarm_magic_from_tf(bars=1500)
        closed = self._chart_cache
        if closed is not None and len(closed):
            last = closed.iloc[-1]
            day = ist_day_key(last["time"], 0.0)
            if not self.strategy.state.day_key:
                self.strategy.state.day_key = day
            # rebuild day H/L from strategy TF if M1 path did not set them
            if self.strategy.state.day_high == float("-inf") or self.strategy.state.day_low == float(
                "inf"
            ):
                times = pd.to_datetime(closed["time"], utc=True)
                days = times.dt.tz_convert("Asia/Kolkata").dt.strftime("%Y-%m-%d")
                today = closed[days == day]
                if len(today):
                    self.strategy.state.day_key = day
                    self.strategy.state.day_high = float(today["high"].max())
                    self.strategy.state.day_low = float(today["low"].min())
            self._chart_cache = closed.tail(500).copy()
        d1 = self._d1_extremes()
        if d1 is not None:
            self.strategy.state.day_high, self.strategy.state.day_low = d1

        # Pull open positions + adopt working magic pendings.
        # Clearing stops on cold start caused live misses (17:51 SELL cancelled
        # 14s after place). Orphans without a local arm still die in sync.
        self._resync_broker_orders(emit=True, adopt_pendings=True)
        try:
            self._sync_broker_pendings()
        except Exception:
            pass
        # Align open TPs to current profit_target (e.g. 15→5 after settings change)
        self._sync_open_legs_tp_from_settings()
        self._restore_gap_from_trades()
        self._restore_today_stats_from_db()
        try:
            self._restore_trend_break_pending()
        except Exception as exc:
            self._emit("pending_restore_failed", {"error": str(exc)})
        self._refresh_state_from_strategy()
        self._publish()

    def _trend_break_frame(self) -> Optional[pd.DataFrame]:
        from engine.magic import compute_full

        raw = self._copy_strategy_rates(bars=600)
        if len(raw) < 3:
            return None
        return compute_full(
            raw,
            cci_period=self.settings.cci_period,
            atr_multiplier=self.settings.atr_multiplier,
            atr_period=self.settings.atr_period,
        )

    def _chart_running_side(self, closed: pd.DataFrame) -> int:
        """Side whose chart signal is still open (not yet TP/exit) on the last closed bar; 0 if none."""
        from engine.arm_signals import trend_break_arm_flags

        sh, sm = self.settings.session_start_hm
        eh, em = self.settings.session_end_hm
        buy_a, sell_a, ex_b, ex_s, tp_b, tp_s = trend_break_arm_flags(
            closed,
            session_start_hour=sh,
            session_end_hour=eh,
            session_start_minute=sm,
            session_end_minute=em,
            buy_enable=bool(getattr(self.settings, "buy_enable", True)),
            sell_enable=bool(getattr(self.settings, "sell_enable", True)),
            profit_target=float(self.settings.profit_target),
            reverse_only=(str(getattr(self.settings, "tp_mode", "") or "").lower() == "reverse_only"),
            buy_sl_mode=str(getattr(self.settings, "buy_sl_mode", "day_extreme")),
            sell_sl_mode=str(getattr(self.settings, "sell_sl_mode", "day_extreme")),
            buy_sl_manual=getattr(self.settings, "buy_sl_manual", None),
            sell_sl_manual=getattr(self.settings, "sell_sl_manual", None),
        )
        chart_side = 0
        for idx in range(len(closed)):
            if buy_a[idx]:
                chart_side = 1
            if sell_a[idx]:
                chart_side = -1
            if ex_b[idx] or tp_b[idx]:
                if chart_side == 1:
                    chart_side = 0
            if ex_s[idx] or tp_s[idx]:
                if chart_side == -1:
                    chart_side = 0
        return chart_side

    def _drop_arms_during_chart_signal(self, new_pending: list) -> list:
        """
        Trend Break: the chart never arms a second same-side signal while its
        current one is still open. If the engine holds no leg on that side
        (started / restarted / TF switched mid-trend), such an arm is a late
        entry with no chart signal — drop it regardless of skip flags.
        """
        if not new_pending or self.strategy.strategy_mode != "trend_break" or self.settings.sim_mode:
            return new_pending
        st = self.strategy.state
        try:
            tm = self._trend_break_frame()
            running = self._chart_running_side(tm.iloc[:-1]) if tm is not None else 0
        except Exception as exc:
            self._emit("chart_check_failed", {"error": str(exc)})
            return new_pending
        keep = []
        for p in new_pending:
            if p.side == running and not any(leg.side == p.side for leg in st.legs):
                if st.pending.get(p.side) is p:
                    st.pending[p.side] = None
                st.signals_today = max(0, int(st.signals_today) - 1)
                st.skip_trend_side = p.side
                st.skip_from_chart = True
                self._emit(
                    "arm_blocked_chart_running",
                    {"side": "BUY" if p.side == 1 else "SELL", "level": p.level, "bar_ts": p.bar_ts},
                )
                continue
            keep.append(p)
        return keep

    def _release_chart_skip(self) -> None:
        """Lift a start/side-ON skip once the chart signal it was guarding has exited."""
        st = self.strategy.state
        if not st.skip_from_chart or st.skip_trend_side == 0:
            st.skip_from_chart = False
            return
        if self.strategy.strategy_mode != "trend_break" or self.settings.sim_mode:
            return
        try:
            tm = self._trend_break_frame()
            if tm is None:
                return
            running = self._chart_running_side(tm.iloc[:-1])
        except Exception as exc:
            self._emit("chart_check_failed", {"error": str(exc)})
            return
        if running == st.skip_trend_side:
            return
        side = st.skip_trend_side
        st.skip_trend_side = 0
        st.skip_from_chart = False
        self._emit(
            "trend_signal_done",
            {"side": "BUY" if side == 1 else "SELL", "action": "take_next_signal"},
        )

    def _restore_trend_break_pending(self) -> None:
        """
        Trend Break stops stay live across candles until Magic flips colour, so a
        restart must re-arm the latest untouched setup of the current colour run.
        A setup already broken by a later candle (or the forming one) is not chased.
        """
        if self.strategy.strategy_mode != "trend_break" or self.settings.sim_mode:
            return
        from engine.arm_signals import trend_break_setup
        from engine.strategy import PendingOrder

        tm = self._trend_break_frame()
        if tm is None:
            return
        closed, forming = tm.iloc[:-1], tm.iloc[-1]
        last_bull = closed["is_bull"].iloc[-1]
        if pd.isna(last_bull):
            return
        bull = bool(last_bull)
        side = 1 if bull else -1
        st = self.strategy.state
        if st.pending.get(side) is not None or any(leg.side == side for leg in st.legs):
            return

        sh, sm = self.settings.session_start_hm
        eh, em = self.settings.session_end_hm

        # If a chart signal is already active on this side (started mid-trend),
        # do NOT enter late — wait for the next fresh signal (opposite flip).
        if self._chart_running_side(closed) == side:
            st.skip_trend_side = side
            st.skip_from_chart = True
            self._emit(
                "trend_already_active",
                {"side": "BUY" if side == 1 else "SELL", "action": "wait_next_signal"},
            )
            return
        st.skip_trend_side = 0
        setup_i, level = None, None
        for i in range(len(closed) - 1, -1, -1):
            row = closed.iloc[i]
            if pd.isna(row["is_bull"]) or bool(row["is_bull"]) != bull:
                break
            if not session_active(row["time"], sh, sm, eh, em, 0.0):
                continue
            s, lv = trend_break_setup(
                open_=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                magic=float(row["magic_trend"]),
                is_bull=bull,
                buy_enable=bool(getattr(self.settings, "buy_enable", True)),
                sell_enable=bool(getattr(self.settings, "sell_enable", True)),
            )
            if s == side and lv is not None:
                setup_i, level = i, float(lv)
                break
        if setup_i is None:
            return

        after = pd.concat([closed.iloc[setup_i + 1 :], forming.to_frame().T])
        if side == 1 and (after["high"].astype(float) >= level).any():
            return
        if side == -1 and (after["low"].astype(float) <= level).any():
            return

        bar_ts = int(pd.Timestamp(closed.iloc[setup_i]["time"]).timestamp())
        p = PendingOrder(side=side, level=level, bar_ts=bar_ts)
        st.pending[side] = p
        st.signal_side = side
        self._emit(
            "signal_restored",
            {"side": "BUY" if side == 1 else "SELL", "level": level, "bar_ts": bar_ts},
        )

    def _loop(self) -> None:
        poll = max(0.01, self.settings.engine_poll_ms / 1000.0)
        while not self._stop.is_set():
            t0 = time.perf_counter()
            for cmd in self.control.poll():
                self._handle_command(cmd)

            if self.state.engine in (EngineStatus.STOPPED, EngineStatus.ERROR):
                time.sleep(poll)
                continue

            if not self.settings.sim_mode:
                self._poll_mt5()

            self.state.update(decision_ms=(time.perf_counter() - t0) * 1000.0)
            # Publish at most ~10 Hz unless something important changed
            self._publish()
            elapsed = time.perf_counter() - t0
            time.sleep(max(0.0, poll - elapsed))

    def _poll_mt5(self) -> None:
        if not self.broker.ensure():
            self.state.update(mt5_connected=False, broker_connected=False)
            if self.settings.auto_reconnect_mt5:
                self.broker.connect()
            return

        # Strategy-TF rates: forming bar OHLC + closed-bar arms
        rates = None
        try:
            rates = self._copy_strategy_rates(bars=5)
        except Exception as exc:
            self.state.update(error=str(exc))

        tick = self.broker.tick()
        if tick:
            self._update_day_extremes_from_tick(tick.get("bid"))
            self.state.update(
                bid=tick["bid"],
                ask=tick["ask"],
                last_tick_ts=time.time(),
                mt5_connected=True,
                broker_connected=True,
            )
            if not self._paused and self.state.engine == EngineStatus.RUNNING:
                form_h = form_l = None
                if rates is not None and len(rates) >= 1:
                    form_h = float(rates.iloc[-1]["high"])
                    form_l = float(rates.iloc[-1]["low"])
                # Same clock as bar_ts (MT5 tick time + broker offset)
                if tick.get("time"):
                    now_ts = int(float(tick["time"]) + float(self._broker_offset or 0) * 3600)
                else:
                    now_ts = int(time.time())
                with self._state_lock:
                    self._on_tick(tick["bid"], tick["ask"], form_h, form_l, now_ts)

        # Drop ghost legs if user closed them manually in MT5
        now_r = time.time()
        with self._state_lock:
            if now_r - self._last_reconcile >= 1.0:
                self._last_reconcile = now_r
                self._reconcile_broker_legs()

            if rates is None or len(rates) < 2:
                return
            # second last = last closed
            closed = rates.iloc[-2]
            bar_ts = int(pd.Timestamp(closed["time"]).timestamp())
            now = time.time()
            self.state.update(last_m1_lag_ms=(now - bar_ts) * 1000.0)

            if self._last_bar_ts is None or bar_ts > self._last_bar_ts:
                self._last_bar_ts = bar_ts
                self._last_m1_ts = bar_ts
                self._on_closed_bar(closed)

    def _on_closed_bar(self, bar: pd.Series) -> None:
        bar_ts = int(pd.Timestamp(bar["time"]).timestamp())
        o, h, l, c = float(bar["open"]), float(bar["high"]), float(bar["low"]), float(bar["close"])
        upd = self.magic.update_bar(time_ts=bar_ts, open_=o, high=h, low=l, close=c)

        sh, sm = self.settings.session_start_hm
        eh, em = self.settings.session_end_hm
        in_sess = session_active(bar["time"], sh, sm, eh, em, 0.0)
        day = ist_day_key(bar["time"], 0.0)

        arms_ok = self.risk.allow_new_arms(
            feed_age_ms=self.state.feed_age_ms,
            feed_stale_ms=self.settings.feed_stale_ms,
            today_pnl=self.strategy.state.today_pnl,
            engine_paused=self._paused or self.state.engine == EngineStatus.PAUSED,
        )

        self._release_chart_skip()

        decision = self.strategy.on_closed_bar(
            bar_ts=bar_ts,
            open_=o,
            high=h,
            low=l,
            close=c,
            magic=upd["magic"],
            step_up=upd["step_up"],
            step_dn=upd["step_dn"],
            in_session=in_sess,
            day_key=day,
            arms_enabled=arms_ok,
            is_bull=bool(upd.get("is_bull", False)),
        )

        # STEP closes first, then opposite-SIGNAL exits (Logic 1)
        for side in decision.step_close_sides:
            self._close_side(
                side,
                reason="STEP",
                fallback_price=decision.step_exit_price or o,
                exit_ts=bar_ts,
            )
        for side in getattr(decision, "signal_close_sides", []) or []:
            self._close_side(
                side,
                reason="SIGNAL",
                fallback_price=decision.step_exit_price or o,
                exit_ts=bar_ts,
            )

        # Cancel MT5 stops for every clear (STEP / miss / invalidate).
        # Must cancel BEFORE nulling — otherwise orphan BUY_STOP can fill later (19:42 false trade).
        cancelled_tickets: set[int] = set()
        for p in list(getattr(decision, "expired_pendings", []) or []):
            self._cancel_broker_pending(p)
            t = getattr(p, "broker_ticket", None)
            if t:
                cancelled_tickets.add(int(t))
            self._emit(
                "pending_expired",
                {
                    "side": "BUY" if p.side == 1 else "SELL",
                    "level": p.level,
                    "bar_ts": p.bar_ts,
                    "missed": bool(getattr(p, "missed", False)),
                },
            )
            if self.writer and p.bar_ts:
                self.writer.push_signal_status(
                    bar_ts=int(p.bar_ts),
                    side="BUY" if p.side == 1 else "SELL",
                    status="EXPIRED",
                )

        for old in getattr(decision, "replaced_pendings", []) or []:
            self._cancel_broker_pending(old)
            t = getattr(old, "broker_ticket", None)
            if t:
                cancelled_tickets.add(int(t))
            self._emit(
                "pending_replaced",
                {
                    "side": "BUY" if old.side == 1 else "SELL",
                    "level": old.level,
                    "bar_ts": old.bar_ts,
                },
            )

        for side in decision.clear_pending_sides:
            # Safety: if expire list missed this side, still kill broker stop
            orphan = self.strategy.state.pending.get(side)
            if orphan is not None:
                t = getattr(orphan, "broker_ticket", None)
                if not t or int(t) not in cancelled_tickets:
                    self._cancel_broker_pending(orphan)
            self.strategy.state.pending[side] = None

        decision.new_pending = self._drop_arms_during_chart_signal(decision.new_pending)

        for p in decision.new_pending:
            self._emit(
                "signal_armed",
                {"side": "BUY" if p.side == 1 else "SELL", "level": p.level, "bar_ts": p.bar_ts},
            )
            if self.writer:
                self.writer.push_signal(
                    {
                        "ts": bar_ts,
                        "side": "BUY" if p.side == 1 else "SELL",
                        "level": p.level,
                        "status": "ARMED",
                        "bar_ts": p.bar_ts,
                        "magic_trend": upd["magic"],
                    }
                )
            self._place_broker_pending(p)

        self.state.update(
            magic_trend=upd["magic"],
            is_bull=upd["is_bull"],
            session_active=in_sess,
            day_key=day,
        )
        self._refresh_state_from_strategy()
        if self._chart_cache is not None:
            row = {
                "time": pd.Timestamp(bar["time"]),
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "tick_volume": int(bar.get("tick_volume", 0) or 0),
            }
            self._chart_cache = pd.concat([self._chart_cache, pd.DataFrame([row])], ignore_index=True).tail(1000)

    def _on_tick(
        self,
        bid: float,
        ask: float,
        high_forming: float | None = None,
        low_forming: float | None = None,
        now_ts: int | None = None,
    ) -> None:
        decision = self.strategy.on_tick(
            bid=bid,
            ask=ask,
            high_forming=high_forming,
            low_forming=low_forming,
            now_ts=int(now_ts if now_ts is not None else time.time()),
        )

        for p in decision.expired_pendings:
            self._cancel_broker_pending(p)
            self._emit(
                "pending_expired",
                {
                    "side": "BUY" if p.side == 1 else "SELL",
                    "level": p.level,
                    "bar_ts": p.bar_ts,
                    "missed": bool(getattr(p, "missed", False)),
                },
            )
            if self.writer and p.bar_ts:
                self.writer.push_signal_status(
                    bar_ts=int(p.bar_ts),
                    side="BUY" if p.side == 1 else "SELL",
                    status="EXPIRED",
                )

        for side in getattr(decision, "signal_close_sides", []) or []:
            self._close_side(
                side,
                reason="SIGNAL",
                fallback_price=decision.step_exit_price or (bid if side == 1 else ask),
                exit_ts=int(now_ts if now_ts is not None else time.time()),
            )

        for fill in decision.fills:
            self._execute_fill(fill)

        # Live: sync MT5 pending stops (fill detect + miss refill)
        if not self.settings.sim_mode:
            self._sync_broker_pendings()

        # Process SL/TP from highest index to avoid shift issues
        closes = sorted(decision.sl_tp_closes, key=lambda x: x.get("leg_idx", 0), reverse=True)
        for cl in closes:
            self._close_leg(cl)

        # Floating PnL
        float_pnl = 0.0
        for leg in self.strategy.state.legs:
            px = bid if leg.side == 1 else ask
            float_pnl += self.strategy.pnl_points(leg.side, leg.entry, px, leg.lot)
        self.state.update(floating_pnl=round(float_pnl, 2))
        self._refresh_state_from_strategy()
        self._check_daily_profit_target(float_pnl)

    def _check_daily_profit_target(self, float_pnl: float = 0.0) -> None:
        """Auto-stop engine once today's SYSTEM profit (excluding MANUAL closes) hits target."""
        if self.state.engine != EngineStatus.RUNNING:
            return
        target = float(getattr(self.settings, "daily_profit_target", 0.0) or 0.0)
        if target <= 0:
            return
        sys_pnl = float(self.strategy.state.today_system_pnl)
        total_sys = sys_pnl + float(float_pnl)
        if total_sys < target:
            return
        self._emit(
            "daily_profit_target_hit",
            {
                "target": round(target, 2),
                "system_pnl": round(sys_pnl, 2),
                "floating_pnl": round(float(float_pnl), 2),
                "total": round(total_sys, 2),
            },
        )
        # Close open system positions + cancel all pending stops, then STOP engine
        if self.strategy.state.legs:
            self.state.set_engine(EngineStatus.FLATTENING)
            if not self.settings.sim_mode:
                self.broker.close_all_magic()
            for leg in list(self.strategy.state.legs):
                px = self.state.bid or leg.entry
                if leg.side == -1 and self.state.ask:
                    px = self.state.ask
                self._close_leg(
                    {"ticket": leg.ticket, "side": leg.side, "price": px, "reason": "TP"}
                )
        for side in (1, -1):
            p = self.strategy.state.pending.get(side)
            if p is not None:
                self._cancel_broker_pending(p)
            elif not self.settings.sim_mode:
                self.broker.cancel_pending_side(side)
        self.strategy.state.pending = {1: None, -1: None}
        self._paused = True
        self.state.set_engine(EngineStatus.STOPPED)
        self._refresh_state_from_strategy()
        self._publish()
        self._emit("stop", {"reason": "daily_profit_target"})

    def _pending_sl_tp(self, side: int, level: float, p=None) -> tuple[float, float]:
        # Manual SL uses points from entry/breakout level (not absolute price)
        sl = self.strategy.sl_for_pending(p, side, float(level))
        tp = self.strategy._tp_for(side, float(level))
        return float(sl), float(tp)

    def _place_broker_pending(self, p) -> None:
        """Place MT5 BUY_STOP / SELL_STOP at breakout level (not market)."""
        if self.settings.sim_mode or not getattr(self.strategy, "use_broker_pending", True):
            return
        side = int(p.side)
        level = float(p.level)
        enabled = self.strategy.buy_enable if side == 1 else self.strategy.sell_enable
        if not enabled:
            self.strategy.state.pending[side] = None
            return
        # Ensure only one working stop per side
        try:
            self.broker.cancel_pending_side(side)
        except Exception:
            pass
        sl, tp = self._pending_sl_tp(side, level, p)
        lot = float(self.strategy.lot_for(side))
        res = self.broker.order_pending_stop(
            side=side,
            price=level,
            lot=lot,
            sl=sl,
            tp=tp,
            comment=f"TM{'B' if side == 1 else 'S'}",
        )
        self.state.update(order_rtt_ms=res.rtt_ms)
        if not res.ok:
            comment = str(res.comment or "")
            # Stop already through (bar closed after breakout) — catch at market
            # so the live signal is not missed (restart / late place).
            if "already_through" in comment and not any(
                leg.side == side for leg in self.strategy.state.legs
            ):
                mkt = self.broker.order_market(
                    side=side,
                    lot=lot,
                    sl=sl,
                    tp=tp,
                    comment=f"TM{'B' if side == 1 else 'S'}X",
                )
                self.state.update(order_rtt_ms=mkt.rtt_ms)
                if mkt.ok:
                    fill_px = float(mkt.price or level)
                    sl2, tp2 = self._pending_sl_tp(side, fill_px, p)
                    fill = {
                        "side": side,
                        "fill": fill_px,
                        "sl": float(sl2),
                        "tp": float(tp2),
                        "signal_bar_ts": p.bar_ts,
                        "idem_key": f"{side}:{level}:{p.bar_ts}:catch",
                        "lot": lot,
                    }
                    self.strategy.state.pending[side] = None
                    self._book_fill(fill, ticket=mkt.ticket, price=fill_px)
                    self._emit(
                        "pending_catchup_market",
                        {
                            "side": "BUY" if side == 1 else "SELL",
                            "level": level,
                            "fill": fill_px,
                            "ticket": mkt.ticket,
                            "comment": comment,
                        },
                    )
                    return
            # Clear memory pending so sync does not refill-spam every 2s
            if self.strategy.state.pending.get(side) is p or (
                self.strategy.state.pending.get(side) is not None
                and abs(float(self.strategy.state.pending[side].level) - level) < 1e-9
            ):
                self.strategy.state.pending[side] = None
            self._emit(
                "pending_rejected",
                {"side": "BUY" if side == 1 else "SELL", "level": level, "comment": res.comment},
            )
            return

        # Must remain a working pending stop — never treat as instant market fill.
        live_orders = {int(o["ticket"]) for o in (self.broker.pending_orders(magic_only=True) or [])}
        if res.ticket and int(res.ticket) not in live_orders:
            # Broker returned an order id that is not a pending (unexpected) — do not chase-book
            self._emit(
                "pending_not_working",
                {
                    "side": "BUY" if side == 1 else "SELL",
                    "level": level,
                    "ticket": res.ticket,
                    "comment": res.comment,
                },
            )
            if self.strategy.state.pending.get(side) is p:
                self.strategy.state.pending[side] = None
            return

        p.broker_ticket = int(res.ticket) if res.ticket else None
        if side in self.strategy.state.pending and self.strategy.state.pending[side] is not None:
            self.strategy.state.pending[side].broker_ticket = p.broker_ticket
        self._emit(
            "pending_placed",
            {
                "side": "BUY" if side == 1 else "SELL",
                "level": float(res.price or level),
                "ticket": p.broker_ticket,
                "bar_ts": p.bar_ts,
            },
        )

    def _cancel_broker_pending(self, p) -> None:
        if self.settings.sim_mode:
            return
        ticket = getattr(p, "broker_ticket", None)
        if ticket:
            self.broker.cancel_order(int(ticket))
        else:
            self.broker.cancel_pending_side(int(p.side))

    def _sync_broker_pendings(self) -> None:
        """Detect stop fills; refill only while local pending still armed; kill orphans."""
        if (
            self.settings.sim_mode
            or not self.broker.connected
            or not getattr(self.strategy, "use_broker_pending", True)
        ):
            return
        orders = self.broker.pending_orders(magic_only=True)
        if orders is None:
            return
        order_by_ticket = {int(o["ticket"]): o for o in orders}
        positions = self.broker.positions(magic_only=True)
        if positions is None:
            return
        known_pos = {int(l.ticket or 0) for l in self.strategy.state.legs}

        # Orphan MT5 stops (no local arm) must die — prevents false late fills
        for o in orders:
            side_i = int(o.get("side_i") or 0)
            if side_i not in (1, -1):
                continue
            local = self.strategy.state.pending.get(side_i)
            if local is not None:
                continue
            try:
                self.broker.cancel_order(int(o["ticket"]))
                self._emit(
                    "pending_orphan_cancel",
                    {"side": "BUY" if side_i == 1 else "SELL", "ticket": int(o["ticket"]), "level": o.get("price")},
                )
            except Exception:
                pass

        for side in (1, -1):
            p = self.strategy.state.pending.get(side)
            if p is None:
                continue
            ticket = getattr(p, "broker_ticket", None)
            if ticket and int(ticket) in order_by_ticket:
                continue  # still working

            # Ticket gone — filled into a new position?
            new_pos = [
                pos
                for pos in positions
                if pos["side_i"] == side and int(pos["ticket"]) not in known_pos
            ]
            if new_pos:
                pos = new_pos[0]
                level = float(p.level)
                sl, tp = self._pending_sl_tp(side, float(pos["price_open"]), p)
                fill = {
                    "side": side,
                    "fill": float(pos["price_open"]),
                    "sl": float(pos["sl"] or sl),
                    "tp": float(pos["tp"] or tp),
                    "signal_bar_ts": p.bar_ts,
                    "idem_key": f"{side}:{level}:{p.bar_ts}",
                    "lot": float(pos["volume"]),
                }
                self.strategy.state.pending[side] = None
                self._book_fill(fill, ticket=int(pos["ticket"]), price=pos["price_open"])
                continue

            # Broker reject / brief gap — refill only if still armed locally
            enabled = self.strategy.buy_enable if side == 1 else self.strategy.sell_enable
            if not enabled:
                self.strategy.state.pending[side] = None
                continue
            now = time.time()
            if now - float(self._last_refill_ts.get(side, 0.0)) < 2.0:
                continue
            self._last_refill_ts[side] = now
            self._emit(
                "pending_refill",
                {"side": "BUY" if side == 1 else "SELL", "level": p.level, "bar_ts": p.bar_ts},
            )
            p.broker_ticket = None
            self._place_broker_pending(p)

    def _book_fill(self, fill: dict, ticket: Optional[int], price: Optional[float]) -> None:
        """Register a fill that already happened on the broker (pending triggered)."""
        side = int(fill["side"])
        fill = dict(fill)
        if price:
            fill["fill"] = float(price)
            if self.strategy._is_reverse_only():
                fill["tp"] = 0.0
            elif self.settings.tp_mode == "fixed_points":
                fill["tp"] = (
                    fill["fill"] + self.settings.profit_target
                    if side == 1
                    else fill["fill"] - self.settings.profit_target
                )
        tick_ts = None
        try:
            t = self.broker.tick()
            if t and t.get("time"):
                tick_ts = int(float(t["time"]) + float(self._broker_offset) * 3600)
        except Exception:
            tick_ts = None
        sig_ts = fill.get("signal_bar_ts")
        if tick_ts:
            entry_ts = tick_ts
        elif sig_ts:
            entry_ts = int(sig_ts) + self.bar_seconds()
        elif self._last_bar_ts:
            entry_ts = int(self._last_bar_ts) + self.bar_seconds()
        else:
            entry_ts = int(time.time())
        self.strategy.register_fill(fill, ticket=ticket, entry_ts=entry_ts)
        self._emit(
            "order_filled",
            {
                "ticket": ticket,
                "side": "BUY" if side == 1 else "SELL",
                "entry": fill["fill"],
                "sl": fill["sl"],
                "tp": fill["tp"],
            },
        )
        if self.writer and sig_ts:
            self.writer.push_signal_status(
                bar_ts=int(sig_ts),
                side="BUY" if side == 1 else "SELL",
                status="FILLED",
            )
        self._reverse_on_fill(side, float(fill["fill"]), entry_ts)

    def _reverse_on_fill(self, side: int, price: float, exit_ts: int) -> None:
        """Trend Break: a fill on one side closes any open opposite leg."""
        if self.strategy.strategy_mode != "trend_break":
            return
        if any(leg.side == -side for leg in self.strategy.state.legs):
            self._close_side(-side, reason="SIGNAL", fallback_price=price, exit_ts=exit_ts)

    def _execute_fill(self, fill: dict) -> None:
        side = int(fill["side"])
        sent_sl, sent_tp = float(fill["sl"]), float(fill["tp"])
        if self.settings.sim_mode:
            ticket = int(time.time() * 1000) % 2_000_000_000
            price = float(fill["fill"])
            rtt = 0.0
            ok = True
            comment = "sim"
        else:
            # Market order on live breakout
            res = self.broker.order_market(
                side=side,
                lot=float(fill.get("lot", self.strategy.lot_for(side))),
                sl=sent_sl,
                tp=sent_tp,
                comment=f"TM{'B' if side == 1 else 'S'}",
            )
            ok, ticket, price, rtt, comment = res.ok, res.ticket, res.price, res.rtt_ms, res.comment
            self.state.update(order_rtt_ms=rtt)

        if not ok:
            self._emit(
                "order_rejected",
                {"side": side, "level": fill["fill"], "comment": comment},
            )
            return

        # Chart uses broker-corrected bar time — keep entry_ts on same clock
        fill = dict(fill)
        sig_ts = fill.get("signal_bar_ts")
        tick_ts = None
        try:
            t = self.broker.tick()
            if t and t.get("time"):
                tick_ts = int(float(t["time"]) + float(self._broker_offset) * 3600)
        except Exception:
            tick_ts = None
        if tick_ts:
            entry_ts = tick_ts
        elif sig_ts:
            entry_ts = int(sig_ts) + self.bar_seconds()
        elif self._last_bar_ts:
            entry_ts = int(self._last_bar_ts) + self.bar_seconds()
        else:
            entry_ts = int(time.time())
        if price:
            fill["fill"] = float(price)
            # recompute TP relative to actual fill if fixed points
            if self.strategy._is_reverse_only():
                fill["tp"] = 0.0
            elif self.settings.tp_mode == "fixed_points":
                fill["tp"] = (
                    fill["fill"] + self.settings.profit_target
                    if side == 1
                    else fill["fill"] - self.settings.profit_target
                )
        # Slippage moved the fill → keep MT5 TP equal to the TP the engine tracks
        if (
            not self.settings.sim_mode
            and ticket
            and abs(float(fill["tp"]) - sent_tp) > 1e-6
        ):
            mod = self.broker.modify_position_sl_tp(int(ticket), sl=float(fill["sl"]), tp=float(fill["tp"]))
            if not mod.ok:
                self._emit("tp_sync_failed", {"ticket": int(ticket), "tp": fill["tp"], "comment": mod.comment})
        self.strategy.register_fill(fill, ticket=ticket, entry_ts=entry_ts)
        self._emit(
            "order_filled",
            {
                "ticket": ticket,
                "side": "BUY" if side == 1 else "SELL",
                "entry": fill["fill"],
                "sl": fill["sl"],
                "tp": fill["tp"],
            },
        )
        if self.writer and sig_ts:
            self.writer.push_signal_status(
                bar_ts=int(sig_ts),
                side="BUY" if side == 1 else "SELL",
                status="FILLED",
            )
        self._reverse_on_fill(side, float(fill["fill"]), entry_ts)

    def _close_leg(self, cl: dict) -> None:
        ticket = cl.get("ticket")
        reason = cl.get("reason", "SL")
        price = float(cl.get("price") or 0)
        leg = None
        if ticket:
            # find before remove
            for lg in self.strategy.state.legs:
                if lg.ticket == ticket:
                    leg = lg
                    break
        elif "leg_idx" in cl:
            idx = cl["leg_idx"]
            if 0 <= idx < len(self.strategy.state.legs):
                leg = self.strategy.state.legs[idx]

        if leg is None:
            return

        # Already closed on MT5 — only clear memory, don't re-send close.
        # Keep caller reason (STEP/SL/TP/KILL); only unknown external closes → MANUAL.
        if not self.settings.sim_mode and leg.ticket and reason != "MANUAL":
            res = self.broker.close_position(leg.ticket)
            self.state.update(order_rtt_ms=res.rtt_ms)
            if res.ok and res.price:
                price = float(res.price)
            elif not res.ok:
                comment = (res.comment or "").lower()
                gone = "not found" in comment or "no position" in comment or "unknown" in comment
                if not gone:
                    self._emit("close_failed", {"ticket": leg.ticket, "comment": res.comment})
                    return
                if reason not in ("STEP", "SL", "TP", "KILL"):
                    reason = "MANUAL"

        pnl = self.strategy.pnl_points(leg.side, leg.entry, price, leg.lot)
        self.strategy.state.today_pnl += pnl
        if reason != "MANUAL":
            self.strategy.state.today_system_pnl += pnl
        if reason == "TP":
            self.strategy.state.tp_count += 1
            if self.strategy.strategy_mode == "trend_break":
                self.strategy.state.need_touch_side = int(leg.side)
        elif reason == "MANUAL":
            if self.strategy.strategy_mode == "trend_break":
                self.strategy.state.skip_trend_side = int(leg.side)
                self.strategy.state.skip_from_chart = False
        elif reason == "SL":
            self.strategy.state.sl_count += 1
        elif reason == "STEP":
            self.strategy.state.step_count += 1

        if leg.ticket:
            self.strategy.remove_by_ticket(leg.ticket)
        elif "leg_idx" in cl:
            self.strategy.remove_leg_at(cl["leg_idx"])
        if getattr(self.strategy.state, "signal_side", 0) == leg.side:
            if not any(x.side == leg.side for x in self.strategy.state.legs):
                self.strategy.state.signal_side = 0

        trade = {
            "ticket": leg.ticket,
            "symbol": self.state.symbol,
            "side": "BUY" if leg.side == 1 else "SELL",
            "entry": leg.entry,
            "sl": leg.sl,
            "tp": leg.tp,
            "exit": price,
            "pnl": round(pnl, 2),
            "lot": leg.lot,
            "reason": reason,
            "entry_ts": leg.entry_ts,
            # Prefer bar/deal ts so chart EXIT markers land on the right M1 candle
            "exit_ts": int(cl.get("exit_ts") or time.time()),
            "magic": self.settings.magic,
            "signal_bar_ts": leg.signal_bar_ts,
            "day_key": self.strategy.state.day_key,
        }
        if self.writer:
            self.writer.push_trade(trade)
        self._emit("trade_closed", trade)

    def _close_side(
        self,
        side: int,
        reason: str,
        fallback_price: float,
        exit_ts: int | None = None,
    ) -> None:
        # Close known legs by ticket so the booked trade keeps the real fill price + reason
        for leg in list(self.strategy.state.legs):
            if leg.side != side:
                continue
            price = fallback_price
            if not self.settings.sim_mode and self.state.bid and self.state.ask:
                price = self.state.bid if side == 1 else self.state.ask
            payload = {
                "ticket": leg.ticket,
                "side": side,
                "price": price,
                "reason": reason,
            }
            if exit_ts is not None:
                payload["exit_ts"] = int(exit_ts)
            self._close_leg(payload)
        # Sweep any magic positions on this side the engine does not track
        if not self.settings.sim_mode:
            self.broker.close_side(side)

    def _clear_all_magic_pendings(self, *, reason: str) -> int:
        """Cancel every magic pending on MT5 and clear local arms."""
        cancelled = 0
        if not self.settings.sim_mode and self.broker.connected:
            for side in (1, -1):
                try:
                    results = self.broker.cancel_pending_side(side) or []
                    cancelled += sum(1 for r in results if getattr(r, "ok", False))
                except Exception:
                    pass
        self.strategy.state.pending = {1: None, -1: None}
        self._emit("pending_startup_cleared", {"reason": reason, "cancelled": cancelled})
        return cancelled

    def _adopt_broker_pendings(self) -> bool:
        """Rebuild in-memory pending stops from live MT5 working orders."""
        if self.settings.sim_mode or not self.broker.connected:
            return False
        orders = self.broker.pending_orders(magic_only=True)
        if orders is None:
            return False
        from engine.strategy import PendingOrder

        by_side: dict[int, dict] = {}
        for o in orders:
            side = int(o["side_i"])
            # Prefer stop over limit if both exist; first wins otherwise
            prev = by_side.get(side)
            if prev is None:
                by_side[side] = o
                continue
            # Keep BUY_STOP / SELL_STOP preferentially
            typ = int(o.get("type") or 0)
            if typ in (4, 5):  # common MT5 stop type ints; also matched by name below
                by_side[side] = o

        bar_ts = int(self._last_bar_ts or self._last_m1_ts or time.time())
        changed = False
        for side in (1, -1):
            o = by_side.get(side)
            local = self.strategy.state.pending.get(side)
            if o is None:
                # Do NOT clear local armed pending here — empty broker is often a
                # brief miss/cancel window; _sync_broker_pendings refills or books fill.
                # Clearing here raced refill and dropped valid breakout stops.
                continue
            ticket = int(o["ticket"])
            level = float(o["price"])
            if (
                local is not None
                and int(getattr(local, "broker_ticket", 0) or 0) == ticket
                and abs(float(local.level) - level) < 1e-9
            ):
                continue
            self.strategy.state.pending[side] = PendingOrder(
                side=side,
                level=level,
                bar_ts=int(getattr(local, "bar_ts", None) or bar_ts),
                broker_ticket=ticket,
            )
            # Seed gap so restart+adopt doesn't allow spam arms near this level
            self.strategy.state.last_arm_px[side] = level
            changed = True
            self._emit(
                "pending_adopted",
                {
                    "ticket": ticket,
                    "side": "BUY" if side == 1 else "SELL",
                    "level": level,
                },
            )
        return changed

    def _resync_broker_orders(self, *, emit: bool = False, adopt_pendings: bool = True) -> None:
        """Full reload of open positions from MT5; optionally adopt or clear pendings."""
        if self.settings.sim_mode or not self.broker.connected:
            return
        positions = self.broker.positions(magic_only=True)
        if positions is None:
            return
        from engine.strategy import PaperLeg

        self.strategy.state.legs.clear()
        for p in positions:
            self.strategy.state.legs.append(
                PaperLeg(
                    side=p["side_i"],
                    entry=p["price_open"],
                    sl=p["sl"],
                    tp=p["tp"],
                    entry_ts=p["time"],
                    lot=p["volume"],
                    ticket=p["ticket"],
                )
            )
            self.strategy.state.last_entry[int(p["side_i"])] = float(p["price_open"])
            self.strategy.state.last_arm_px[int(p["side_i"])] = float(p["price_open"])
            if emit:
                self._emit(
                    "position_adopted",
                    {
                        "ticket": int(p["ticket"]),
                        "side": p["side"],
                        "entry": p["price_open"],
                        "lot": p["volume"],
                    },
                )
        self._leg_miss_counts.clear()
        if adopt_pendings:
            self._adopt_broker_pendings()
        else:
            self._clear_all_magic_pendings(reason="cold_start")
        self._refresh_state_from_strategy()
        if emit:
            self._emit(
                "sync",
                {
                    "legs": len(positions),
                    "pending": sum(1 for p in self.strategy.state.pending.values() if p is not None),
                },
            )

    def _reconcile_broker_legs(self) -> None:
        """Adopt open MT5 positions; drop local legs only after confirmed broker close."""
        if self.settings.sim_mode or not self.broker.connected:
            return
        live = self.broker.positions(magic_only=True)
        if live is None:
            # Query failed — never treat as flat (avoids false MANUAL closes)
            return
        live_tickets = {int(p["ticket"]) for p in live}
        changed = False
        for leg in list(self.strategy.state.legs):
            ticket = int(leg.ticket or 0)
            if ticket and ticket not in live_tickets:
                # Double-check by exact ticket — symbol-filtered list can miss briefly
                still_open = False
                try:
                    if self.broker.ensure() and self.broker._mt5 is not None:
                        exact = self.broker._mt5.positions_get(ticket=ticket)
                        still_open = bool(exact)
                except Exception:
                    still_open = False
                if still_open:
                    self._leg_miss_counts.pop(ticket, None)
                    continue
                misses = self._leg_miss_counts.get(ticket, 0) + 1
                self._leg_miss_counts[ticket] = misses
                # Require 5 consecutive misses (~5s) before booking MANUAL close
                if misses < 5:
                    continue
                px = self.state.bid if leg.side == 1 else self.state.ask
                if px is None:
                    px = leg.entry
                reason = "MANUAL"
                try:
                    info = self.broker.position_close_info(ticket)
                except Exception:
                    info = None
                if info:
                    px = float(info.get("price") or px)
                    reason = str(info.get("reason") or "MANUAL")
                self._emit(
                    "reconcile_manual_close",
                    {
                        "ticket": ticket,
                        "side": "BUY" if leg.side == 1 else "SELL",
                        "entry": leg.entry,
                        "exit": float(px),
                        "misses": misses,
                        "reason": reason,
                    },
                )
                self._close_leg(
                    {
                        "ticket": ticket,
                        "side": leg.side,
                        "price": float(px),
                        "reason": reason,
                    }
                )
                self._leg_miss_counts.pop(ticket, None)
                changed = True
            elif ticket:
                self._leg_miss_counts.pop(ticket, None)
            elif not ticket and not live_tickets:
                # Paper leg without ticket and broker flat → drop
                self.strategy.state.legs = [
                    x for x in self.strategy.state.legs if x is not leg
                ]
                changed = True
        # Adopt any broker legs we are missing (also heals STOPPED / restart desync)
        known = {int(l.ticket or 0) for l in self.strategy.state.legs}
        from engine.strategy import PaperLeg

        for p in live:
            tid = int(p["ticket"])
            if tid in known:
                continue
            self.strategy.state.legs.append(
                PaperLeg(
                    side=p["side_i"],
                    entry=p["price_open"],
                    sl=p["sl"],
                    tp=p["tp"],
                    entry_ts=p["time"],
                    lot=p["volume"],
                    ticket=p["ticket"],
                )
            )
            self.strategy.state.last_entry[int(p["side_i"])] = float(p["price_open"])
            self.strategy.state.last_arm_px[int(p["side_i"])] = float(p["price_open"])
            self._leg_miss_counts.pop(tid, None)
            changed = True
            self._emit(
                "position_adopted",
                {
                    "ticket": tid,
                    "side": p["side"],
                    "entry": p["price_open"],
                    "lot": p["volume"],
                },
            )
        if changed:
            self._refresh_state_from_strategy()

    def _sync_positions(self) -> None:
        prev = self.state.engine
        self.state.set_engine(EngineStatus.SYNCING)
        if self.settings.sim_mode:
            self.state.set_engine(EngineStatus.RUNNING if not self._paused else EngineStatus.PAUSED)
            return
        self._resync_broker_orders(emit=True)
        if prev == EngineStatus.STOPPED:
            self.state.set_engine(EngineStatus.STOPPED)
        else:
            self.state.set_engine(EngineStatus.PAUSED if self._paused else EngineStatus.RUNNING)

    def _handle_command(self, cmd) -> None:
        with self._state_lock:
            self._handle_command_locked(cmd)

    def _handle_command_locked(self, cmd) -> None:
        name = cmd.name
        if name == "pause":
            self._paused = True
            self.state.set_engine(EngineStatus.PAUSED)
            self._refresh_state_from_strategy()
            self._publish()
            self._emit("pause", {})
        elif name == "resume":
            # resume only unpauses — never restart from full STOPPED (use start)
            if self.state.engine == EngineStatus.STOPPED:
                self._emit("resume_ignored", {"reason": "STOPPED — use start"})
                self._publish()
                return
            self._paused = False
            self._resync_broker_orders(emit=True)
            self.state.set_engine(EngineStatus.RUNNING)
            self._refresh_state_from_strategy()
            self._publish()
            self._emit("resume", {})
        elif name == "kill":
            self.state.set_engine(EngineStatus.FLATTENING)
            # Cancel working stops first — clearing memory alone left orphan MT5 pendings
            for side in (1, -1):
                p = self.strategy.state.pending.get(side)
                if p is not None:
                    self._cancel_broker_pending(p)
                elif not self.settings.sim_mode:
                    try:
                        self.broker.cancel_pending_side(side)
                    except Exception:
                        pass
            self.strategy.state.pending = {1: None, -1: None}
            if not self.settings.sim_mode:
                self.broker.close_all_magic()
            # book all remaining
            for leg in list(self.strategy.state.legs):
                px = self.state.bid or leg.entry
                if leg.side == -1 and self.state.ask:
                    px = self.state.ask
                self._close_leg(
                    {"ticket": leg.ticket, "side": leg.side, "price": px, "reason": "KILL"}
                )
            self._paused = True
            self.state.set_engine(EngineStatus.PAUSED)
            self._refresh_state_from_strategy()
            self._publish()
            self._emit("kill", {})
        elif name == "sync":
            self._sync_positions()
        elif name == "reload_settings":
            payload = cmd.payload.get("settings") or self.control.take_pending_settings()
            if payload:
                self._apply_settings(payload)
        elif name == "stop":
            # Algo OFF behaviour from settings
            if self.settings.off_close_positions:
                self.state.set_engine(EngineStatus.FLATTENING)
                if not self.settings.sim_mode:
                    self.broker.close_all_magic()
                for leg in list(self.strategy.state.legs):
                    px = self.state.bid or leg.entry
                    if leg.side == -1 and self.state.ask:
                        px = self.state.ask
                    self._close_leg(
                        {"ticket": leg.ticket, "side": leg.side, "price": px, "reason": "KILL"}
                    )
            if self.settings.off_cancel_pending:
                for side in (1, -1):
                    p = self.strategy.state.pending.get(side)
                    if p is not None:
                        self._cancel_broker_pending(p)
                    elif not self.settings.sim_mode:
                        self.broker.cancel_pending_side(side)
                self.strategy.state.pending = {1: None, -1: None}
            self._paused = True
            self.state.set_engine(EngineStatus.STOPPED)
            self._refresh_state_from_strategy()
            self._publish()
            self._emit("stop", {})
        elif name == "start":
            self._paused = False
            # Re-detect open MT5 positions and keep working magic stop orders
            self._resync_broker_orders(emit=True, adopt_pendings=True)
            try:
                self._sync_broker_pendings()
            except Exception:
                pass
            # Refresh session flag immediately (otherwise UI stays False until next M1 close)
            try:
                sh, sm = self.settings.session_start_hm
                eh, em = self.settings.session_end_hm
                from datetime import datetime, timezone

                # Use aware UTC — naive local was treated as UTC (+5:30 skew)
                self.state.update(
                    session_active=session_active(
                        datetime.now(timezone.utc), sh, sm, eh, em, 0.0
                    )
                )
            except Exception:
                pass
            self.state.set_engine(EngineStatus.RUNNING)
            self._refresh_state_from_strategy()
            self._publish()
            self._emit("start", {})

    def _switch_cleanup(
        self,
        *,
        sides: tuple[int, ...],
        cancel_pending: bool,
        close_positions: bool,
        reason: str,
        event: str,
        detail: dict,
    ) -> None:
        """Mode change / side OFF: cancel pendings and/or close positions per System settings."""
        with self._state_lock:
            st = self.strategy.state
            cancelled: list[str] = []
            closed: list[str] = []
            for side in sides:
                label = "BUY" if side == 1 else "SELL"
                if cancel_pending:
                    p = st.pending.get(side)
                    if p is not None:
                        self._cancel_broker_pending(p)
                        st.pending[side] = None
                        cancelled.append(label)
                if close_positions:
                    has_local = any(leg.side == side for leg in st.legs)
                    if has_local or not self.settings.sim_mode:
                        quote = self.state.bid if side == 1 else self.state.ask
                        entry = next((leg.entry for leg in st.legs if leg.side == side), 0.0)
                        self._close_side(
                            side,
                            reason=reason,
                            fallback_price=float(quote or entry or 0.0),
                            exit_ts=int(time.time()),
                        )
                        closed.append(label)
            self._emit(
                event,
                {
                    **detail,
                    "cancel_pending": bool(cancel_pending),
                    "close_positions": bool(close_positions),
                    "pending_cancelled": cancelled,
                    "positions_closed": closed,
                },
            )

    def _apply_settings(self, payload: dict, *, user_change: bool = False) -> None:
        """``user_change`` = Save from UI; startup/control replays never cancel or close."""
        # Atomic swap between bars — never mid-order critical fields mid-send is OK via new object
        clean = {k: v for k, v in payload.items() if hasattr(self.settings, k)}
        # Coerce side toggles (JSON / form may send "true"/"false"/0/1)
        if "buy_enable" in clean:
            v = clean["buy_enable"]
            if isinstance(v, str):
                clean["buy_enable"] = v.strip().lower() in ("1", "true", "yes", "on")
            else:
                clean["buy_enable"] = bool(v)
        if "sell_enable" in clean:
            v = clean["sell_enable"]
            if isinstance(v, str):
                clean["sell_enable"] = v.strip().lower() in ("1", "true", "yes", "on")
            else:
                clean["sell_enable"] = bool(v)
        for lk in ("lot", "buy_lot", "sell_lot"):
            if lk in clean and clean[lk] is not None:
                clean[lk] = float(clean[lk])
        if "buy_lot" in clean and "lot" not in clean:
            clean["lot"] = float(clean["buy_lot"])
        prev_tf = self.strategy_timeframe()
        if "timeframe" in clean:
            tf = str(clean["timeframe"] or "M1").upper().strip()
            if tf not in ALLOWED_TIMEFRAMES:
                tf = "M1"
            clean["timeframe"] = tf
            clean["strategy_name"] = f"Trend Magic {tf}"
        from engine.arm_signals import normalize_strategy_mode

        prev_mode = normalize_strategy_mode(getattr(self.settings, "strategy_mode", "trend_break"))
        prev_enabled = {1: bool(self.settings.buy_enable), -1: bool(self.settings.sell_enable)}
        if "strategy_mode" in clean:
            clean["strategy_mode"] = normalize_strategy_mode(clean["strategy_mode"])
        s = self.settings.model_copy(update=clean)
        self.settings = s
        new_mode = normalize_strategy_mode(getattr(s, "strategy_mode", "trend_break"))
        if new_mode != prev_mode:
            st = self.strategy.state
            st.flat_setup_side = 0
            st.flat_setup_level = None
            st.signal_side = 0
            st.skip_trend_side = 0
            if user_change:
                self._switch_cleanup(
                    sides=(1, -1),
                    cancel_pending=bool(s.mode_change_cancel_pending),
                    close_positions=bool(s.mode_change_close_positions),
                    reason="MODE",
                    event="strategy_mode_changed",
                    detail={"mode": new_mode, "prev": prev_mode},
                )
            else:
                self._emit("strategy_mode_changed", {"mode": new_mode, "prev": prev_mode})
        self.strategy.apply_settings(
            strategy_mode=new_mode,
            reentry_gap=s.reentry_gap,
            profit_target=s.profit_target,
            lot=s.lot,
            buy_lot=getattr(s, "buy_lot", s.lot),
            sell_lot=getattr(s, "sell_lot", s.lot),
            point_value=s.point_value,
            max_buy_legs=s.max_buy_legs,
            max_sell_legs=s.max_sell_legs,
            buy_enable=bool(s.buy_enable),
            sell_enable=bool(s.sell_enable),
            buy_sl_mode=s.buy_sl_mode,
            sell_sl_mode=s.sell_sl_mode,
            buy_sl_manual=s.buy_sl_manual,
            sell_sl_manual=s.sell_sl_manual,
            tp_mode=s.tp_mode,
            tp_manual_price=s.tp_manual_price,
            pending_expire_bars=getattr(s, "pending_expire_bars", 1),
            use_broker_pending=False,
        )
        # Side turned ON while engine is running: if that side's chart signal is
        # still running (no TP/exit yet) and we have no open leg on it, wait for
        # the next signal instead of jumping in mid-trend. If that signal already
        # hit TP/exit, no lock — the next fresh signal of this trend is taken.
        turned_on = tuple(
            side
            for side, enabled in ((1, s.buy_enable), (-1, s.sell_enable))
            if enabled and not prev_enabled[side]
        )
        if user_change and turned_on:
            st = self.strategy.state
            cur_side = 1 if st.is_bull else -1
            running_side: Optional[int] = None
            if new_mode == "trend_break" and not s.sim_mode:
                try:
                    tm = self._trend_break_frame()
                    if tm is not None:
                        running_side = self._chart_running_side(tm.iloc[:-1])
                except Exception as exc:
                    self._emit("chart_check_failed", {"error": str(exc)})
            for side in turned_on:
                if cur_side == side and not any(leg.side == side for leg in st.legs):
                    if running_side is not None and running_side != side:
                        st.skip_trend_side = 0
                        self._emit(
                            "trend_signal_done",
                            {"side": "BUY" if side == 1 else "SELL", "action": "take_next_signal"},
                        )
                        continue
                    st.skip_trend_side = side
                    st.skip_from_chart = True
                    p = st.pending.get(side)
                    if p is not None:
                        self._cancel_broker_pending(p)
                        st.pending[side] = None
                    self._emit(
                        "trend_already_active",
                        {"side": "BUY" if side == 1 else "SELL", "action": "wait_next_signal"},
                    )

        # Side turned OFF: pendings / positions of that side per System settings
        turned_off = tuple(
            side
            for side, enabled in ((1, s.buy_enable), (-1, s.sell_enable))
            if not enabled and prev_enabled[side]
        )
        if user_change and turned_off:
            self._switch_cleanup(
                sides=turned_off,
                cancel_pending=bool(s.side_off_cancel_pending),
                close_positions=bool(s.side_off_close_positions),
                reason="SIDE_OFF",
                event="side_disabled",
                detail={"sides": ["BUY" if x == 1 else "SELL" for x in turned_off]},
            )
        elif bool(s.side_off_cancel_pending):
            for side, enabled in ((1, s.buy_enable), (-1, s.sell_enable)):
                if enabled:
                    continue
                p = self.strategy.state.pending.get(side)
                if p is not None:
                    self._cancel_broker_pending(p)
                    self.strategy.state.pending[side] = None
        self.risk.update_limits(max_buy_legs=s.max_buy_legs, max_sell_legs=s.max_sell_legs)
        self.broker.magic = s.magic
        # Re-bind broker symbol if Strategy symbol changed
        if not self.settings.sim_mode and getattr(s, "symbol", None):
            try:
                if self.broker.ensure():
                    resolved = self.broker.resolve_symbol(str(s.symbol))
                    self.state.update(symbol=resolved)
            except Exception as exc:
                self._emit("symbol_resolve_failed", {"symbol": s.symbol, "error": str(exc)})
        # profit_target change must move open MT5 TPs — else chart never sees B TG / S TG at 5pts
        if "profit_target" in clean or "tp_mode" in clean or "tp_manual_price" in clean:
            self._sync_open_legs_tp_from_settings()
        # Timeframe change → rebuild Magic on the new TF (arms follow that chart)
        new_tf = self.strategy_timeframe()
        if "timeframe" in clean and new_tf != prev_tf and not self.settings.sim_mode:
            try:
                if self.broker.ensure():
                    self._rewarm_magic_from_tf(bars=1500)
                    self._emit("timeframe_changed", {"timeframe": new_tf, "prev": prev_tf})
            except Exception as exc:
                self.state.update(error=f"timeframe warm: {exc}")
        if not user_change and (new_mode != prev_mode or new_tf != prev_tf):
            try:
                if self.settings.sim_mode or self.broker.ensure():
                    self._restore_trend_break_pending()
            except Exception as exc:
                self._emit("pending_restore_failed", {"error": str(exc)})
        self.state.update(settings=self.settings.to_public_dict(), magic=self.settings.magic)
        if str(getattr(self.settings, "session_mode", "auto") or "auto").lower() == "auto":
            self._session_synced_symbol = None
            self._auto_sync_broker_session()
        self._emit("settings_reloaded", {"symbol": self.settings.symbol})
        self._refresh_state_from_strategy()
        self._publish()

    def _sync_open_legs_tp_from_settings(self) -> None:
        """Push current profit_target onto open legs + MT5 (settings change / restart)."""
        updated = 0
        for leg in list(self.strategy.state.legs):
            try:
                new_tp = float(self.strategy._tp_for(int(leg.side), float(leg.entry)))
            except Exception:
                continue
            old_tp = float(leg.tp)
            if abs(old_tp - new_tp) < 1e-9:
                continue
            leg.tp = new_tp
            updated += 1
            if self.settings.sim_mode or not leg.ticket:
                continue
            try:
                res = self.broker.modify_position_sl_tp(
                    int(leg.ticket), sl=float(leg.sl), tp=new_tp
                )
                self.state.update(order_rtt_ms=res.rtt_ms)
                self._emit(
                    "tp_modified",
                    {
                        "ticket": int(leg.ticket),
                        "side": "BUY" if leg.side == 1 else "SELL",
                        "old_tp": old_tp,
                        "tp": new_tp,
                        "ok": bool(res.ok),
                        "comment": res.comment,
                    },
                )
            except Exception as exc:
                self._emit(
                    "tp_modify_failed",
                    {"ticket": int(leg.ticket), "error": str(exc), "tp": new_tp},
                )
        if updated:
            self._refresh_state_from_strategy()

    def _restore_gap_from_trades(self) -> None:
        """If flat after restart, seed gap refs from latest BUY/SELL fills in DB."""
        try:
            from store.queries import Queries

            q = Queries(self.settings.db_path)
            trades = q.list_trades(limit=50)
        except Exception:
            return
        for side, label in ((1, "BUY"), (-1, "SELL")):
            if self.strategy.state.last_entry.get(side) is not None:
                continue
            for t in trades:
                if str(t.get("side") or "").upper() != label:
                    continue
                entry = t.get("entry")
                if entry is None:
                    continue
                self.strategy.state.last_entry[side] = float(entry)
                self.strategy.state.last_arm_px[side] = float(entry)
                break

    def _restore_today_stats_from_db(self) -> None:
        """After restart, UI today PnL / signal count must match DB (not stay 0)."""
        day = self.strategy.state.day_key or self.state.day_key
        if not day:
            return
        try:
            from store.queries import Queries

            q = Queries(self.settings.db_path)
            stats = q.today_pnl(str(day))
            self.strategy.state.today_pnl = float(stats.get("net_pnl") or 0.0)
            self.strategy.state.today_system_pnl = float(stats.get("system_pnl") or 0.0)
            self.strategy.state.tp_count = int(stats.get("tp") or 0)
            self.strategy.state.sl_count = int(stats.get("sl") or 0)
            self.strategy.state.step_count = int(stats.get("step") or 0)
            # Count today's arms (any status) for the dashboard card
            sigs = q.list_signals(limit=500)
            n = 0
            for srow in sigs:
                ts = srow.get("bar_ts") or srow.get("ts")
                if ts is None:
                    continue
                try:
                    from engine.session import ist_day_key as _idk
                    import pandas as pd

                    if _idk(pd.Timestamp(int(ts), unit="s", tz="UTC"), 0.0) == str(day):
                        n += 1
                except Exception:
                    continue
            self.strategy.state.signals_today = n
            self.state.update(
                today_pnl=round(self.strategy.state.today_pnl, 2),
                tp_count=self.strategy.state.tp_count,
                sl_count=self.strategy.state.sl_count,
                step_count=self.strategy.state.step_count,
                day_key=str(day),
            )
        except Exception:
            return

    def _refresh_state_from_strategy(self) -> None:
        st = self.strategy.state
        pending = []
        for side, p in st.pending.items():
            if p is None:
                continue
            pending.append(
                PendingLevel(
                    side="BUY" if side == 1 else "SELL",
                    level=p.level,
                    bar_ts=p.bar_ts,
                )
            )
        # Seed gap from DB once if still empty (engine may be STOPPED)
        if all(st.last_entry.get(s) is None for s in (1, -1)):
            self._restore_gap_from_trades()

        # Gap lines: new same-side trade only outside this threshold
        gap = float(self.strategy.reentry_gap)
        gap_levels = []
        for side, label in ((1, "BUY"), (-1, "SELL")):
            ref = st.last_arm_px.get(side)
            if ref is None:
                ref = st.last_entry.get(side)
            if ref is None:
                continue
            # BUY needs level <= ref - gap; SELL needs level >= ref + gap
            thr = float(ref) - gap if side == 1 else float(ref) + gap
            gap_levels.append({"side": label, "level": thr, "ref": float(ref), "kind": "gap"})

        # Breakout lines: armed pending, else live watch (prev high / last low)
        breakout_levels = []
        for side, p in st.pending.items():
            if p is None:
                continue
            breakout_levels.append(
                {
                    "side": "BUY" if side == 1 else "SELL",
                    "level": float(p.level),
                    "kind": "armed",
                }
            )
        if not any(b["side"] == "BUY" for b in breakout_levels):
            ph = getattr(st, "prev_high", None)
            if (
                ph is not None
                and ph == ph
                and ph != float("-inf")
                and (st.leg_dir == 1 or st.is_bull)
            ):
                breakout_levels.append(
                    {"side": "BUY", "level": float(ph), "kind": "watch"}
                )
        if not any(b["side"] == "SELL" for b in breakout_levels):
            pl = getattr(st, "prev_low", None)
            if (
                pl is not None
                and pl == pl
                and pl != float("inf")
                and (st.leg_dir == -1 or st.is_bull is False)
            ):
                breakout_levels.append(
                    {"side": "SELL", "level": float(pl), "kind": "watch"}
                )
        legs = []
        bid, ask = self.state.bid, self.state.ask
        float_pnl = 0.0
        for leg in st.legs:
            cur = None
            fp = 0.0
            if bid is not None and ask is not None:
                cur = bid if leg.side == 1 else ask
                fp = self.strategy.pnl_points(leg.side, leg.entry, cur, leg.lot)
                float_pnl += fp
            legs.append(
                OpenLeg(
                    ticket=int(leg.ticket or 0),
                    side="BUY" if leg.side == 1 else "SELL",
                    lot=leg.lot,
                    entry=leg.entry,
                    sl=leg.sl,
                    tp=leg.tp,
                    current=cur,
                    floating_pnl=round(fp, 2),
                    entry_ts=leg.entry_ts,
                    signal_bar_ts=leg.signal_bar_ts,
                )
            )
        self.state.update(
            pending=pending,
            gap_levels=gap_levels,
            breakout_levels=breakout_levels,
            open_legs=legs,
            floating_pnl=round(float_pnl, 2),
            today_pnl=round(st.today_pnl, 2),
            tp_count=st.tp_count,
            sl_count=st.sl_count,
            step_count=st.step_count,
            leg_dir=st.leg_dir,
            day_high=st.day_high if st.day_high != float("-inf") else None,
            day_low=st.day_low if st.day_low != float("inf") else None,
            magic_trend=st.magic if st.magic == st.magic else None,
            is_bull=st.is_bull,
            day_key=st.day_key,
        )

    def _publish(self) -> None:
        self.publisher.publish(self.state.snapshot_dict())

    def _emit(self, kind: str, payload: dict) -> None:
        if self.writer:
            self.writer.push_event(kind, payload)

    def ensure_market_data(self) -> bool:
        """Read-only MT5 connect for chart / day H-L (no trading loop required)."""
        if self.settings.sim_mode:
            return False
        if not self.broker.ensure():
            self.state.update(mt5_connected=False, broker_connected=False)
            return False
        try:
            acct = self.broker.account_info()
            acct_login = acct.get("login") if acct else None
            acct_changed = bool(
                acct_login and self.state.account_login and acct_login != self.state.account_login
            )
            if acct_changed:
                self.broker.resolved_symbol = None
                self._session_synced_symbol = None
            if not self.broker.resolved_symbol:
                resolved = self.broker.resolve_symbol(self.settings.symbol)
                self.state.update(symbol=resolved)
            self._broker_offset = 0.0
            tick = self.broker.tick()
            if tick is None and self.broker.resolved_symbol:
                # Symbol may have become invalid after a broker/account switch
                try:
                    resolved = self.broker.resolve_symbol(self.settings.symbol)
                    self.state.update(symbol=resolved)
                    self._session_synced_symbol = None
                    tick = self.broker.tick()
                except Exception:
                    pass
            if tick:
                self._update_day_extremes_from_tick(tick.get("bid"))
            self.state.update(
                mt5_connected=True,
                broker_connected=True,
                error=None if tick else self.state.error,
                bid=tick["bid"] if tick else self.state.bid,
                ask=tick["ask"] if tick else self.state.ask,
                last_tick_ts=time.time() if tick else self.state.last_tick_ts,
                account_login=acct_login if acct_login else self.state.account_login,
            )
            self._auto_sync_broker_session()
            return True
        except Exception as exc:
            self.state.update(error=str(exc), mt5_connected=False)
            return False

    def _auto_sync_broker_session(self) -> None:
        """Auto-detect broker's daily open/close HH:MM (MT5 time) from M1 bars."""
        if str(getattr(self.settings, "session_mode", "auto") or "auto").lower() != "auto":
            return
        sym = self.broker.resolved_symbol or self.settings.symbol
        if not sym or self._session_synced_symbol == sym or self.settings.sim_mode:
            return
        try:
            from engine.session import detect_broker_session

            m1 = self.broker.copy_rates_m1(bars=5000)
            detected = detect_broker_session(m1)
            self._session_synced_symbol = sym
            if not detected:
                return
            start_str, end_str = detected
            if (
                self.settings.session_start != start_str
                or self.settings.session_end != end_str
            ):
                self.settings.session_start = start_str
                self.settings.session_end = end_str
                self.state.update(settings=self.settings.model_dump())
                try:
                    from api.persistence import save_settings_dict

                    save_settings_dict(self.settings.model_dump())
                except Exception:
                    pass
                self._emit(
                    "session_auto_detected",
                    {"symbol": sym, "start": start_str, "end": end_str},
                )
        except Exception:
            pass

    def refresh_day_extremes(self, bars: int = 800) -> dict:
        """Detect today's IST day high/low from M1 and push into LiveState."""
        out = {"day_key": None, "day_high": None, "day_low": None}
        if not self.ensure_market_data():
            # still return whatever strategy state has
            st = self.strategy.state
            if st.day_key and st.day_high != float("-inf") and st.day_low != float("inf"):
                out = {
                    "day_key": st.day_key,
                    "day_high": float(st.day_high),
                    "day_low": float(st.day_low),
                }
            return out
        try:
            df = self.broker.copy_rates_m1(bars=bars)
            if self._broker_offset:
                df = df.copy()
                df["time"] = pd.to_datetime(df["time"], utc=True) + pd.Timedelta(
                    hours=self._broker_offset
                )
            if len(df) >= 2:
                closed = df.iloc[:-1]
            else:
                closed = df
            if closed.empty:
                return out
            times = pd.to_datetime(closed["time"], utc=True)
            days = times.dt.tz_convert("Asia/Kolkata").dt.strftime("%Y-%m-%d")
            day = str(days.iloc[-1])
            today = closed[days == day]
            if today.empty:
                return out
            d1 = self._d1_extremes()
            day_high, day_low = d1 if d1 is not None else (
                float(today["high"].max()),
                float(today["low"].min()),
            )
            # keep strategy state in sync for SL preview even if engine stopped
            if self.strategy.state.day_key != day:
                self.strategy.state.reset_day(day)
            self.strategy.state.day_high = day_high
            self.strategy.state.day_low = day_low
            self.state.update(day_key=day, day_high=day_high, day_low=day_low)
            self._chart_cache = closed.tail(1000).copy()
            self._publish()
            return {"day_key": day, "day_high": day_high, "day_low": day_low}
        except Exception as exc:
            self.state.update(error=str(exc))
            return out

    def chart_tail(self, bars: int = 300, timeframe: Optional[str] = None) -> list[dict]:
        """Chart: closed bars + forming OHLC with Magic/arms on the given TF."""
        if not self.settings.sim_mode:
            self.ensure_market_data()
        tf = (timeframe or self.strategy_timeframe()).upper().strip()
        if tf not in ALLOWED_TIMEFRAMES:
            tf = self.strategy_timeframe()
        df = None
        forming = None
        if not self.settings.sim_mode and self.broker.connected:
            try:
                raw = self.broker.copy_rates(tf, bars=bars + 5)
                if self._broker_offset:
                    raw = raw.copy()
                    raw["time"] = pd.to_datetime(raw["time"], utc=True) + pd.Timedelta(
                        hours=self._broker_offset
                    )
                # Closed bars for Magic/arms; append forming OHLC without arm flags
                closed = raw.iloc[:-1].tail(bars).copy() if len(raw) >= 2 else raw.copy()
                forming = raw.iloc[[-1]].copy() if len(raw) >= 1 else None
                df = closed
                if tf == self.strategy_timeframe():
                    self._chart_cache = closed.tail(1000).copy()
            except Exception:
                df = None
                forming = None
        if df is None or df.empty:
            if self._chart_cache is None or self._chart_cache.empty:
                return []
            df = self._chart_cache.tail(bars)
            forming = None
        try:
            from engine.arm_signals import parse_session_hhmm, strategy_arm_flags
            from engine.magic import compute_full

            has_forming = forming is not None and len(forming) == 1
            df_calc = pd.concat([df, forming], ignore_index=True) if has_forming else df
            tm_all = compute_full(
                df_calc,
                cci_period=self.settings.cci_period,
                atr_multiplier=self.settings.atr_multiplier,
                atr_period=self.settings.atr_period,
            )
            # Wipe Magic price-cross flags — never send those to the chart
            tm_all["buy_signal"] = False
            tm_all["sell_signal"] = False

            sess = parse_session_hhmm(
                getattr(self.settings, "session_start", "06:00"),
                getattr(self.settings, "session_end", "00:30"),
            )
            buy_arm, sell_arm, exit_buy, exit_sell, tp_buy, tp_sell = strategy_arm_flags(
                tm_all,
                **sess,
                buy_enable=bool(getattr(self.settings, "buy_enable", True)),
                sell_enable=bool(getattr(self.settings, "sell_enable", True)),
                reentry_gap=float(getattr(self.settings, "reentry_gap", 3.0)),
                pending_expire_bars=int(getattr(self.settings, "pending_expire_bars", 1)),
                profit_target=float(getattr(self.settings, "profit_target", 5.0)),
                strategy_mode=str(getattr(self.settings, "strategy_mode", "trend_break")),
                tp_mode=str(getattr(self.settings, "tp_mode", "fixed_points")),
                buy_sl_mode=str(getattr(self.settings, "buy_sl_mode", "day_extreme")),
                sell_sl_mode=str(getattr(self.settings, "sell_sl_mode", "day_extreme")),
                buy_sl_manual=getattr(self.settings, "buy_sl_manual", None),
                sell_sl_manual=getattr(self.settings, "sell_sl_manual", None),
            )
            strategy_tf = str(getattr(self.settings, "timeframe", None) or "M1").upper().strip()
            if tf == strategy_tf and len(tm_all) > 0:
                times_utc = pd.to_datetime(tm_all["time"], utc=True)
                day_strs = times_utc.dt.strftime("%Y-%m-%d")
                latest_day = str(day_strs.iloc[-1])
                today_mask = (day_strs == latest_day).to_numpy()
                ind_signals_today = int(
                    ((buy_arm.astype(bool) | sell_arm.astype(bool)) & today_mask).sum()
                )
                self.state.update(signals_today=ind_signals_today)
            out = []
            for i, (_, r) in enumerate(tm_all.iterrows()):
                out.append(
                    {
                        "time": int(pd.Timestamp(r["time"]).timestamp()),
                        "open": float(r["open"]),
                        "high": float(r["high"]),
                        "low": float(r["low"]),
                        "close": float(r["close"]),
                        "magic_trend": float(r["magic_trend"]) if pd.notna(r["magic_trend"]) else None,
                        "is_bull": (True if bool(r["is_bull"]) else False)
                        if pd.notna(r.get("is_bull")) and pd.notna(r["magic_trend"])
                        else None,
                        "buy_signal": bool(buy_arm[i]),
                        "sell_signal": bool(sell_arm[i]),
                        "exit_buy": bool(exit_buy[i]),
                        "exit_sell": bool(exit_sell[i]),
                        "tp_buy": bool(tp_buy[i]),
                        "tp_sell": bool(tp_sell[i]),
                    }
                )
            return out
        except Exception as exc:
            # Never fall back to Magic cross signals — OHLC only
            self.state.update(error=f"chart_tail: {exc}")
            return [
                {
                    "time": int(pd.Timestamp(r["time"]).timestamp()),
                    "open": float(r["open"]),
                    "high": float(r["high"]),
                    "low": float(r["low"]),
                    "close": float(r["close"]),
                    "buy_signal": False,
                    "sell_signal": False,
                    "exit_buy": False,
                    "exit_sell": False,
                    "tp_buy": False,
                    "tp_sell": False,
                }
                for _, r in df.iterrows()
            ]

    def run_trade_check(self, *, bars: int = 800) -> dict:
        """Compare chart signal flags vs DB signals/trades (live trade checker)."""
        from engine.trade_checker import run_trade_check as _run

        candles = self.chart_tail(bars=bars)
        q = None
        try:
            from api.persistence import get_queries

            q = get_queries(self.settings)
        except Exception:
            q = None
        signals: list = []
        trades: list = []
        if q is not None:
            try:
                signals = q.list_signals(limit=500)
            except Exception:
                signals = []
            try:
                day = self.state.day_key
                trades = (
                    q.list_trades(day_key=day, limit=500)
                    if day
                    else q.list_trades(limit=500)
                )
            except Exception:
                trades = []
        report = _run(candles, signals=signals, trades=trades)
        payload = report.to_dict()
        self._emit(
            "trade_check",
            {
                "ok": payload["ok"],
                "errors": payload["errors"],
                "warns": payload["warns"],
                "bars": payload["bars"],
            },
        )
        return payload


# Process-wide singleton for API process co-location
_ENGINE: Optional[LiveEngine] = None


def get_engine() -> LiveEngine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = LiveEngine()
    return _ENGINE


def set_engine(engine: LiveEngine) -> LiveEngine:
    global _ENGINE
    _ENGINE = engine
    return _ENGINE
