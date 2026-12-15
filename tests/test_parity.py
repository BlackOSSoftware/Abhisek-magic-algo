"""
Parity test: LiveStrategy bar-by-bar sim vs run_red_candle_backtest on synthetic M1.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backtest"), str(ROOT / "shared")]

from engine.magic import MagicIncremental
from engine.strategy import LiveStrategy
from trend_magic_mtf import run_red_candle_backtest


def _synth_df(n: int = 400, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    t0 = pd.Timestamp("2026-12-14 00:30:00", tz="UTC")
    times = [t0 + pd.Timedelta(minutes=i) for i in range(n)]
    price = 3700.0
    rows = []
    for i, t in enumerate(times):
        drift = rng.normal(0, 0.4)
        o = price
        c = price + drift
        h = max(o, c) + abs(rng.normal(0.2, 0.15))
        l = min(o, c) - abs(rng.normal(0.2, 0.15))
        rows.append({"time": t, "open": o, "high": h, "low": l, "close": c, "tick_volume": 100})
        price = c
    return pd.DataFrame(rows)


def sim_live(df: pd.DataFrame, **params):
    magic = MagicIncremental(
        cci_period=params.get("cci_period", 20),
        atr_period=params.get("atr_period", 5),
        atr_multiplier=params.get("atr_multiplier", 1.0),
    )
    strat = LiveStrategy(
        reentry_gap=params.get("reentry_gap", 3.0),
        profit_target=params.get("profit_target", 15.0),
        lot=params.get("lot_size", 0.01),
        point_value=params.get("point_value", 100.0),
    )
    from shared.timezone_utils import in_ist_session, to_ist

    # warmup first 60 then step
    warm = max(60, params.get("cci_period", 20) + params.get("atr_period", 5) + 5)
    magic.warmup(df.iloc[:warm])
    strat.state.prev_high = float(df.iloc[warm - 1]["high"])
    strat.state.magic = magic.last_magic
    strat.state.is_bull = magic.last_is_bull
    if magic.last_step_up:
        strat.state.leg_dir = 1
    elif magic.last_step_dn:
        strat.state.leg_dir = -1

    trades = []
    for i in range(warm, len(df)):
        row = df.iloc[i]
        bar_ts = int(pd.Timestamp(row["time"]).timestamp())
        o, h, l, c = float(row.open), float(row.high), float(row.low), float(row.close)
        day = to_ist(row["time"]).strftime("%Y-%m-%d")
        in_sess = in_ist_session(
            row["time"],
            start_hour=params.get("session_start_hour", 6),
            end_hour=params.get("session_end_hour", 0),
            start_minute=params.get("session_start_minute", 0),
            end_minute=params.get("session_end_minute", 30),
        )
        upd = magic.update_bar(time_ts=bar_ts, open_=o, high=h, low=l, close=c)

        # Fill pendings using this bar OHLC (backtest style) before STEP
        # Emulate fill at bar: use high/low vs level
        for side in (1, -1):
            p = strat.state.pending.get(side)
            if p is None or bar_ts <= p.bar_ts:
                continue
            level = p.level
            hit = (h >= level) if side == 1 else (l <= level)
            if not hit:
                continue
            fill = (o if o > level else level) if side == 1 else (o if o < level else level)
            prev = strat.state.last_entry[side]
            gap = params.get("reentry_gap", 3.0)
            gap_ok = prev is None or ((prev - fill >= gap) if side == 1 else (fill - prev >= gap))
            if gap_ok:
                # update day H/L already from previous bars; include current for SL like BT
                if h > strat.state.day_high:
                    strat.state.day_high = h
                if l < strat.state.day_low or strat.state.day_low == float("inf"):
                    if strat.state.day_key != day:
                        strat.state.reset_day(day)
                    strat.state.day_high = max(strat.state.day_high, h) if strat.state.day_high != float("-inf") else h
                    strat.state.day_low = min(strat.state.day_low, l) if strat.state.day_low != float("inf") else l
                sl = float(strat.state.day_low) if side == 1 else float(strat.state.day_high)
                tp = fill + params.get("profit_target", 15.0) if side == 1 else fill - params.get("profit_target", 15.0)
                strat.register_fill(
                    {"side": side, "fill": fill, "sl": sl, "tp": tp, "signal_bar_ts": p.bar_ts, "idem_key": f"{side}:{level}:{p.bar_ts}", "lot": params.get("lot_size", 0.01)},
                    ticket=1000 + len(strat.state.legs),
                    entry_ts=bar_ts,
                )
            strat.state.pending[side] = None

        decision = strat.on_closed_bar(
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
            arms_enabled=True,
        )
        for side in decision.step_close_sides:
            for leg in list(strat.state.legs):
                if leg.side != side:
                    continue
                pnl = strat.pnl_points(leg.side, leg.entry, o, leg.lot)
                trades.append({"side": "LONG" if side == 1 else "SHORT", "entry": leg.entry, "exit": o, "pnl": round(pnl, 2), "reason": "STEP"})
                strat.state.today_pnl += pnl
                strat.state.step_count += 1
            strat.remove_legs_by_side(side)

        # SL/TP intrabar
        keep = []
        for leg in strat.state.legs:
            hit_sl = (l <= leg.sl) if leg.side == 1 else (h >= leg.sl)
            hit_tp = (h >= leg.tp) if leg.side == 1 else (l <= leg.tp)
            if hit_sl:
                pnl = strat.pnl_points(leg.side, leg.entry, leg.sl, leg.lot)
                trades.append({"side": "LONG" if leg.side == 1 else "SHORT", "entry": leg.entry, "exit": leg.sl, "pnl": round(pnl, 2), "reason": "SL"})
                strat.state.sl_count += 1
            elif hit_tp:
                pnl = strat.pnl_points(leg.side, leg.entry, leg.tp, leg.lot)
                trades.append({"side": "LONG" if leg.side == 1 else "SHORT", "entry": leg.entry, "exit": leg.tp, "pnl": round(pnl, 2), "reason": "TP"})
                strat.state.tp_count += 1
            else:
                keep.append(leg)
        strat.state.legs = keep

    if strat.state.legs:
        last = df.iloc[-1]
        for leg in list(strat.state.legs):
            px = float(last.close)
            pnl = strat.pnl_points(leg.side, leg.entry, px, leg.lot)
            trades.append({"side": "LONG" if leg.side == 1 else "SHORT", "entry": leg.entry, "exit": px, "pnl": round(pnl, 2), "reason": "EOD"})
        strat.state.legs.clear()
    return trades


def test_trade_count_close():
    df = _synth_df(500)
    params = dict(
        cci_period=20,
        atr_period=5,
        atr_multiplier=1.0,
        reentry_gap=3.0,
        profit_target=15.0,
        lot_size=0.01,
        point_value=100.0,
        session_start_hour=6,
        session_end_hour=0,
        session_start_minute=0,
        session_end_minute=30,
        symbol="NAS100",  # force non-dukascopy path
    )
    bt_trades, _, stats = run_red_candle_backtest(df, timeframe="M1", **params)
    live_trades = sim_live(df, **params)
    print("backtest trades", len(bt_trades), "net", stats["net_pnl"])
    print("live-sim trades", len(live_trades), "net", round(sum(t["pnl"] for t in live_trades), 2))
    # Soft parity: counts within reasonable band on synthetic (warmup differs)
    assert abs(len(bt_trades) - len(live_trades)) <= max(5, len(bt_trades) // 3)


if __name__ == "__main__":
    test_trade_count_close()
    print("parity soft-check OK")
