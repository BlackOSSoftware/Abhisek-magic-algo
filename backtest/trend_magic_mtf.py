"""
Trend Magic on 1H, 15M and 5M, then read on the chart the way Pine
request.security does with lookahead off.

A higher-timeframe value is used only after that candle has closed.
There is no 4-hour line and no buy or sell mark.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from dukascopy_data import available as dukascopy_available, is_gold, ohlc as dukascopy_ohlc
from trend_magic import trend_magic

TF_SECONDS = {
    "M1": 60,
    "M5": 300,
    "M15": 900,
    "M30": 1800,
    "H1": 3600,
    "H4": 14400,
    "D1": 86400,
    "W1": 604800,
}

_BLUE = "#2962FF"
_RED = "#FF5252"
_magic_cache: dict[tuple, pd.DataFrame] = {}


def _unix(times: pd.Series) -> np.ndarray:
    stamps = pd.to_datetime(times, utc=True)
    return (stamps.astype("int64").to_numpy() // 10**9).astype(np.int64)


def _magic_source(timeframe: str, cci_period: int, atr_multiplier: float, atr_period: int, symbol: str = "XAUUSD") -> pd.DataFrame | None:
    if not dukascopy_available(symbol):
        return None
    base = dukascopy_ohlc(timeframe, symbol)
    if base is None or len(base) == 0:
        return None
    last = str(base["time"].iloc[-1])
    key = (symbol, timeframe, int(cci_period), float(atr_multiplier), int(atr_period), len(base), last)
    cached = _magic_cache.get(key)
    if cached is None:
        cached = trend_magic(base, cci_period, atr_multiplier, atr_period)
        _magic_cache[key] = cached
        if len(_magic_cache) > 12:
            _magic_cache.pop(next(iter(_magic_cache)))
    return cached


def _align(chart_open: np.ndarray, chart_step: int, source: pd.DataFrame, source_step: int):
    """Value of the last source candle that had closed by each chart candle's close."""
    n = len(chart_open)
    values = np.full(n, np.nan, dtype=float)
    bulls = np.zeros(n, dtype=bool)
    if source is None or len(source) == 0 or n == 0:
        return values, bulls

    src_open = _unix(source["time"])
    magic = source["magic_trend"].to_numpy(dtype=float)
    bull = source["is_bull"].to_numpy(dtype=bool)
    finite = np.isfinite(magic)
    src_open = src_open[finite]
    magic = magic[finite]
    bull = bull[finite]
    if len(src_open) == 0:
        return values, bulls

    asof = chart_open + chart_step
    if n > 1:
        gap = chart_open[1:] - chart_open[:-1]
        use_next = gap <= chart_step + 3600
        asof = asof.copy()
        asof[:-1] = np.where(use_next, chart_open[1:], asof[:-1])
    now = int(pd.Timestamp.now(tz="UTC").timestamp())
    asof = np.minimum(asof, now)

    src_close = src_open + source_step
    idx = np.searchsorted(src_close, asof, side="right") - 1
    valid = idx >= 0
    values[valid] = magic[idx[valid]]
    bulls[valid] = bull[idx[valid]]
    return values, bulls


def _line(times: np.ndarray, values: np.ndarray, bulls: np.ndarray) -> list[dict]:
    points = []
    for i in range(len(times)):
        if not np.isfinite(values[i]):
            continue
        points.append(
            {
                "time": int(times[i]),
                "value": round(float(values[i]), 5),
                "color": _BLUE if bulls[i] else _RED,
            }
        )
    return points


def mtf_overlay(
    chart: pd.DataFrame,
    timeframe: str,
    symbol: str,
    cci_period: int = 20,
    atr_multiplier: float = 1.0,
    atr_period: int = 5,
) -> dict:
    empty = {"trend_1h": [], "trend_15m": [], "trend_5m": [], "trend_1m": [], "markers": []}
    if chart is None or len(chart) == 0:
        return empty
    if not is_gold(symbol) and not dukascopy_available(symbol):
        # Non-gold without library data: step line computed on chart frame itself.
        magic = trend_magic(chart, cci_period, atr_multiplier, atr_period)
        opens = _unix(chart["time"])
        return {
            "trend_1h": [],
            "trend_15m": [],
            "trend_5m": [],
            "trend_1m": _line(
                opens,
                magic["magic_trend"].to_numpy(dtype=float),
                magic["is_bull"].to_numpy(dtype=bool),
            ),
            "markers": [],
        }
    chart_tf = (timeframe or "M1").upper()
    chart_step = TF_SECONDS.get(chart_tf)
    if not chart_step:
        return empty

    sources = {}
    for name in ("H1", "M1"):
        sources[name] = _magic_source(name, cci_period, atr_multiplier, atr_period, symbol)
    if any(frame is None for frame in sources.values()):
        return empty

    opens = _unix(chart["time"])
    line1, bull1 = _align(opens, chart_step, sources["H1"], TF_SECONDS["H1"])
    line1m, bull1m = _align(opens, chart_step, sources["M1"], TF_SECONDS["M1"])

    return {
        "trend_1h": _line(opens, line1, bull1),
        "trend_15m": [],
        "trend_5m": [],
        "trend_1m": _line(opens, line1m, bull1m),
        "markers": [],
    }


def run_mtf_flip_backtest(
    df: pd.DataFrame,
    timeframe: str = "M1",
    cci_period: int = 20,
    atr_multiplier: float = 1.0,
    atr_period: int = 5,
    initial_capital: float = 10_000.0,
    lot_size: float = 0.1,
    point_value: float = 100.0,
    session_start_hour: int = 6,
    session_end_hour: int = 0,
    session_start_minute: int = 0,
    session_end_minute: int = 30,
) -> tuple[list[dict], list[dict], dict]:
    """
    Backtest 5M x 15M Trend Magic line crosses. No stop loss and no target.
      - 5M crosses above 15M: BUY when a later candle trades through that high.
      - 5M crosses below 15M: SELL when a later candle trades through that low.
      - New trades only inside the IST session (default 06:00-00:30).
      - A cross break at or after the close books the open trade (FLIP) and does
        not open a new one.
    """
    from timezone_utils import format_ist, in_ist_session

    empty_stats = {
        "trades": 0,
        "wins": 0,
        "losses": 0,
        "win_rate": 0.0,
        "net_pnl": 0.0,
        "profit_factor": 0.0,
        "max_drawdown": 0.0,
        "final_equity": round(float(initial_capital), 2),
        "tp_count": 0,
        "sl_count": 0,
        "flip_count": 0,
    }
    if df is None or df.empty:
        return [], [], empty_stats

    chart_tf = (timeframe or "M1").upper()
    chart_step = TF_SECONDS.get(chart_tf, 60)
    src15 = _magic_source("M15", cci_period, atr_multiplier, atr_period, symbol)
    src5 = _magic_source("M5", cci_period, atr_multiplier, atr_period, symbol)
    if src15 is None or src5 is None:
        return [], [], empty_stats

    rows = df.sort_values("time").reset_index(drop=True)
    base_times = pd.DataFrame({"time": pd.to_datetime(rows["time"], utc=True)})
    tm15 = pd.DataFrame(
        {
            "time": pd.to_datetime(src15["time"], utc=True),
            "trend_15m": src15["magic_trend"].to_numpy(dtype=float),
        }
    ).sort_values("time")
    tm5 = pd.DataFrame(
        {
            "time": pd.to_datetime(src5["time"], utc=True),
            "trend_5m": src5["magic_trend"].to_numpy(dtype=float),
        }
    ).sort_values("time")
    merged = pd.merge_asof(base_times, tm15, on="time", direction="backward")
    merged = pd.merge_asof(merged, tm5, on="time", direction="backward")

    unix = _unix(rows["time"])
    t5 = merged["trend_5m"].astype(float)
    t15 = merged["trend_15m"].astype(float)
    valid = t5.notna() & t15.notna() & t5.shift(1).notna() & t15.shift(1).notna()
    cross_up = (valid & (t5.shift(1) <= t15.shift(1)) & (t5 > t15)).fillna(False).to_numpy(dtype=bool)
    cross_dn = (valid & (t5.shift(1) >= t15.shift(1)) & (t5 < t15)).fillna(False).to_numpy(dtype=bool)

    highs = rows["high"].to_numpy(dtype=float)
    lows = rows["low"].to_numpy(dtype=float)
    opens = rows["open"].to_numpy(dtype=float)
    closes = rows["close"].to_numpy(dtype=float)
    times = rows["time"].to_numpy()
    in_sess = np.array(
        [
            in_ist_session(
                t,
                start_hour=session_start_hour,
                end_hour=session_end_hour,
                start_minute=session_start_minute,
                end_minute=session_end_minute,
            )
            for t in times
        ],
        dtype=bool,
    )

    n = len(rows)
    position = 0
    entry_price = 0.0
    entry_time = None
    entry_ts = 0
    equity = float(initial_capital)
    peak_eq = equity
    max_dd_pct = 0.0
    pend_side = 0
    pend_level = 0.0
    pend_i = -1

    trades: list[dict] = []
    markers: list[dict] = []

    def record_exit(exit_price: float, reason: str, t, ts: int) -> None:
        nonlocal position, equity, peak_eq, max_dd_pct
        closed_side = position
        pnl = (exit_price - entry_price) * closed_side * lot_size * point_value
        equity += pnl
        if equity > peak_eq:
            peak_eq = equity
        if peak_eq > 0:
            dd = (peak_eq - equity) / peak_eq * 100.0
            if dd > max_dd_pct:
                max_dd_pct = dd
        entry_ist = format_ist(entry_ts)
        exit_ist = format_ist(ts)
        trades.append(
            {
                "entry_time": entry_ist,
                "exit_time": exit_ist,
                "entry_ts": entry_ts,
                "exit_ts": ts,
                "entry_time_ist": entry_ist,
                "exit_time_ist": exit_ist,
                "side": "LONG" if closed_side == 1 else "SHORT",
                "entry": round(entry_price, 5),
                "sl": None,
                "tp": None,
                "exit": round(exit_price, 5),
                "pnl": round(pnl, 2),
                "equity": round(equity, 2),
                "reason": reason,
            }
        )
        markers.append(
            {
                "time": ts,
                "position": "aboveBar" if closed_side == -1 else "belowBar",
                "color": "#FFD600",
                "shape": "square",
                "text": "SELL EXIT" if closed_side == -1 else "BUY EXIT",
            }
        )
        position = 0

    def open_position(side: int, fill: float, t, ts: int) -> None:
        nonlocal position, entry_price, entry_time, entry_ts
        entry_price = fill
        entry_time = t
        entry_ts = ts
        position = side
        markers.append(
            {
                "time": ts,
                "position": "belowBar" if side == 1 else "aboveBar",
                "color": "#2962ff" if side == 1 else "#ef5350",
                "shape": "arrowUp" if side == 1 else "arrowDown",
                "text": "BUY" if side == 1 else "SELL",
            }
        )

    for i in range(n):
        h, l, o = highs[i], lows[i], opens[i]
        t = times[i]
        ts = int(unix[i])

        if pend_side != 0 and i != pend_i:
            hit = (pend_side == 1 and h >= pend_level) or (pend_side == -1 and l <= pend_level)
            if hit:
                if position != pend_side:
                    fill = (
                        (o if o > pend_level else pend_level)
                        if pend_side == 1
                        else (o if o < pend_level else pend_level)
                    )
                    if position != 0:
                        record_exit(fill, "FLIP", t, ts)
                    if in_sess[i]:
                        open_position(pend_side, fill, t, ts)
                pend_side = 0

        if cross_up[i]:
            pend_side, pend_level, pend_i = 1, h, i
        elif cross_dn[i]:
            pend_side, pend_level, pend_i = -1, l, i

    if position != 0 and n > 0:
        record_exit(float(closes[-1]), "EOD", times[-1], int(unix[-1]))

    wins = [tr for tr in trades if tr["pnl"] > 0]
    losses = [tr for tr in trades if tr["pnl"] <= 0]
    gross_profit = sum(tr["pnl"] for tr in wins)
    gross_loss = sum(-tr["pnl"] for tr in losses)
    pf = (gross_profit / gross_loss) if gross_loss > 0 else (999.0 if gross_profit > 0 else 0.0)
    flip_count = sum(1 for tr in trades if tr["reason"] == "FLIP")

    stats = {
        "trades": int(len(trades)),
        "wins": int(len(wins)),
        "losses": int(len(losses)),
        "win_rate": round(float((len(wins) / len(trades) * 100.0) if trades else 0.0), 2),
        "net_pnl": round(float(sum(tr["pnl"] for tr in trades)), 2),
        "profit_factor": round(float(pf), 2),
        "max_drawdown": round(float(max_dd_pct), 2),
        "final_equity": round(float(equity), 2),
        "tp_count": 0,
        "sl_count": 0,
        "flip_count": int(flip_count),
    }
    return trades, markers, stats


def run_red_candle_backtest(
    df: pd.DataFrame,
    timeframe: str = "M1",
    cci_period: int = 20,
    atr_multiplier: float = 1.0,
    atr_period: int = 5,
    initial_capital: float = 10_000.0,
    lot_size: float = 0.1,
    point_value: float = 100.0,
    session_start_hour: int = 6,
    session_end_hour: int = 0,
    session_start_minute: int = 0,
    session_end_minute: int = 30,
    reentry_gap: float = 3.0,
    profit_target: float = 15.0,
    symbol: str = "XAUUSD",
) -> tuple[list[dict], list[dict], dict]:
    """
    Single 1M Trend Magic step-line strategy, both sides, positions can stack:
      - STEP UP + green break + close>magic, or FLAT up-leg/no-leg + green break -> BUY arm.
      - STEP DOWN + red + close<magic, or FLAT down-leg/no-leg + red -> SELL arm.
      - Fill on later bars; directional reentry gap; SL day extreme; TP ± profit_target.
      - Adverse Magic STEP flattens that side @ bar open (pending cancel too).
      - New arms only inside the IST session.
    """
    import sys
    from pathlib import Path

    _root = Path(__file__).resolve().parents[1]
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))

    from engine.arm_signals import (
        decide_arm,
        flat_touch_setup_side,
        flat_touch_trigger,
        gap_allows,
    )
    from timezone_utils import format_ist, in_ist_session

    empty_stats = {
        "trades": 0,
        "wins": 0,
        "losses": 0,
        "win_rate": 0.0,
        "net_pnl": 0.0,
        "profit_factor": 0.0,
        "max_drawdown": 0.0,
        "final_equity": round(float(initial_capital), 2),
        "tp_count": 0,
        "sl_count": 0,
        "flip_count": 0,
    }
    if df is None or df.empty:
        return [], [], empty_stats

    rows = df.sort_values("time").reset_index(drop=True)
    base_times = pd.DataFrame({"time": pd.to_datetime(rows["time"], utc=True)})

    if dukascopy_available(symbol):
        src1 = _magic_source("M1", cci_period, atr_multiplier, atr_period, symbol)
        if src1 is None:
            return [], [], empty_stats
        tm1 = pd.DataFrame(
            {
                "time": pd.to_datetime(src1["time"], utc=True),
                "trend_1m": src1["magic_trend"].to_numpy(dtype=float),
                "bull_1m": src1["is_bull"].to_numpy(dtype=bool),
            }
        ).sort_values("time")
    else:
        # Non-gold (e.g. NAS100/US100): no Dukascopy file — compute the step
        # line on the chart frame itself.
        tm1 = trend_magic(rows, cci_period, atr_multiplier, atr_period)
        tm1 = pd.DataFrame(
            {
                "time": pd.to_datetime(tm1["time"], utc=True),
                "trend_1m": tm1["magic_trend"].to_numpy(dtype=float),
                "bull_1m": tm1["is_bull"].to_numpy(dtype=bool),
            }
        ).sort_values("time")
    tm1["step_up"] = (tm1["trend_1m"] > tm1["trend_1m"].shift(1)).fillna(False)
    tm1["step_dn"] = (tm1["trend_1m"] < tm1["trend_1m"].shift(1)).fillna(False)

    merged = pd.merge_asof(base_times, tm1, on="time", direction="backward")

    trend = merged["trend_1m"].astype(float)
    trend_arr = trend.to_numpy(dtype=float)
    bull = merged["bull_1m"].fillna(False).astype(bool)
    valid = trend.notna()
    regime_up = (valid & bull).to_numpy()
    regime_dn = (valid & ~bull).to_numpy()

    prev_trend = np.concatenate(([np.nan], trend_arr[:-1]))
    step_up_now = np.isfinite(trend_arr) & np.isfinite(prev_trend) & (trend_arr > prev_trend)
    step_dn_now = np.isfinite(trend_arr) & np.isfinite(prev_trend) & (trend_arr < prev_trend)

    highs = rows["high"].to_numpy(dtype=float)
    lows = rows["low"].to_numpy(dtype=float)
    opens = rows["open"].to_numpy(dtype=float)
    closes = rows["close"].to_numpy(dtype=float)
    prev_high = np.concatenate(([np.nan], highs[:-1]))
    prev_low = np.concatenate(([np.nan], lows[:-1]))
    prev_was_green = np.concatenate(([False], closes[:-1] > opens[:-1]))
    prev_was_red = np.concatenate(([False], closes[:-1] < opens[:-1]))
    green_break = (closes > opens) & (highs > prev_high) & prev_was_green
    red = (closes < opens) & (lows < prev_low) & prev_was_red
    times = rows["time"].to_numpy()
    unix = _unix(rows["time"])

    ist_days = pd.to_datetime(rows["time"], utc=True).dt.tz_convert("Asia/Kolkata").dt.strftime("%Y-%m-%d")
    day_groups = ist_days.to_numpy()
    day_high_cum = pd.Series(highs).groupby(day_groups).cummax().to_numpy()
    day_low_cum = pd.Series(lows).groupby(day_groups).cummin().to_numpy()

    in_sess = np.array(
        [
            in_ist_session(
                t,
                start_hour=session_start_hour,
                end_hour=session_end_hour,
                start_minute=session_start_minute,
                end_minute=session_end_minute,
            )
            for t in times
        ],
        dtype=bool,
    )

    n = len(rows)
    positions: list[dict] = []
    last_entry = {1: None, -1: None}
    last_arm_px = {1: None, -1: None}  # gap ref for arms (anti-spam)
    leg_dir = 0  # current step direction: 1 = up leg, -1 = down leg
    prev_bull = None  # track Magic color confirm bar
    color_streak = 0
    flat_setup_side = 0
    flat_setup_level = None
    equity = float(initial_capital)
    peak_eq = equity
    max_dd_pct = 0.0
    # pend[side] = {"i": signal bar, "level": breakout price} or -1
    pend = {1: -1, -1: -1}
    tp_count = 0
    sl_count = 0
    step_count = 0

    trades: list[dict] = []
    markers: list[dict] = []

    def close_position(pos: dict, exit_price: float, reason: str, t, ts: int) -> None:
        nonlocal equity, peak_eq, max_dd_pct, tp_count, sl_count, step_count
        side = pos["side"]
        pnl = (exit_price - pos["entry"]) * side * lot_size * point_value
        equity += pnl
        if equity > peak_eq:
            peak_eq = equity
        if peak_eq > 0:
            dd = (peak_eq - equity) / peak_eq * 100.0
            if dd > max_dd_pct:
                max_dd_pct = dd
        entry_ist = format_ist(pos["entry_ts"])
        exit_ist = format_ist(ts)
        trades.append(
            {
                "entry_time": entry_ist,
                "exit_time": exit_ist,
                "entry_ts": pos["entry_ts"],
                "exit_ts": ts,
                "entry_time_ist": entry_ist,
                "exit_time_ist": exit_ist,
                "side": "LONG" if side == 1 else "SHORT",
                "entry": round(pos["entry"], 5),
                "sl": round(pos["sl"], 5),
                "tp": round(pos["tp"], 5),
                "exit": round(exit_price, 5),
                "pnl": round(pnl, 2),
                "equity": round(equity, 2),
                "reason": reason,
            }
        )
        markers.append(
            {
                "time": ts,
                "position": "belowBar" if side == 1 else "aboveBar",
                "color": "#26A69A" if reason == "TP" else "#FFD600",
                "shape": "square",
                "text": {"TP": "TP", "SL": "SL", "STEP": "STEP", "EOD": "EOD"}.get(reason, reason),
            }
        )
        if reason == "TP":
            tp_count += 1
        elif reason == "SL":
            sl_count += 1
        elif reason == "STEP":
            step_count += 1

    def close_all(reason: str, price: float, t, ts: int) -> None:
        for pos in positions:
            close_position(pos, price, reason, t, ts)
        positions.clear()

    for i in range(n):
        h, l, o = highs[i], lows[i], opens[i]
        t = times[i]
        ts = int(unix[i])

        # Fill pending stop orders at the breakout level (signal candle's
        # high for buys, low for sells). Gapped opens fill at the open.
        for side in (1, -1):
            p = pend[side]
            if p == -1 or i <= p["i"]:
                continue
            level = p["level"]
            hit = (h >= level) if side == 1 else (l <= level)
            if hit:
                fill = (o if o > level else level) if side == 1 else (o if o < level else level)
                prev = last_entry[side]
                # Directional gap: buys add only BELOW last buy, sells only ABOVE last sell.
                gap_ok = (
                    prev is None
                    or (prev - fill >= reentry_gap if side == 1 else fill - prev >= reentry_gap)
                )
                if gap_ok:
                    if side == 1:
                        sl = float(day_low_cum[i])
                        tp = fill + profit_target
                    else:
                        sl = float(day_high_cum[i])
                        tp = fill - profit_target
                    positions.append({"side": side, "entry": fill, "sl": sl, "tp": tp, "entry_ts": ts})
                    last_entry[side] = fill
                    last_arm_px[side] = fill
                    markers.append(
                        {
                            "time": ts,
                            "position": "belowBar" if side == 1 else "aboveBar",
                            "color": "#2962ff" if side == 1 else "#ef5350",
                            "shape": "arrowUp" if side == 1 else "arrowDown",
                            "text": "BUY" if side == 1 else "SELL",
                        }
                    )
                pend[side] = -1

        # Adverse step -> exit that side's positions at this bar's open,
        # and cancel that side's stale pending orders.
        # Any bar where the line steps against the position counts.
        for adverse_side, event in ((-1, step_up_now[i]), (1, step_dn_now[i])):
            if event:
                pend[adverse_side] = -1
                if positions:
                    doomed = [p for p in positions if p["side"] == adverse_side]
                    for p in doomed:
                        close_position(p, o, "STEP", t, ts)
                    positions[:] = [p for p in positions if p["side"] != adverse_side]

        # Intrabar SL / TP.
        keep = []
        for pos in positions:
            side = pos["side"]
            hit_sl = (l <= pos["sl"]) if side == 1 else (h >= pos["sl"])
            hit_tp = (h >= pos["tp"]) if side == 1 else (l <= pos["tp"])
            if hit_sl:
                close_position(pos, pos["sl"], "SL", t, ts)
            elif hit_tp:
                close_position(pos, pos["tp"], "TP", t, ts)
            else:
                keep.append(pos)
        positions[:] = keep

        # New step leg -> reset gap only if that side has no open position.
        prev_leg = leg_dir
        if step_up_now[i] and leg_dir != 1:
            leg_dir = 1
            if not any(p["side"] == 1 for p in positions):
                last_entry[1] = None
                last_arm_px[1] = None
        elif step_dn_now[i] and leg_dir != -1:
            leg_dir = -1
            if not any(p["side"] == -1 for p in positions):
                last_entry[-1] = None
                last_arm_px[-1] = None
        leg_just_flipped = leg_dir != prev_leg

        bull_now = bool(regime_up[i])
        color_just_flipped = prev_bull is not None and bull_now != prev_bull
        if color_just_flipped or color_streak <= 0:
            color_streak = 1
        else:
            color_streak += 1
        prev_bull = bull_now

        # Arm: Logic2 flat-touch, else trend arm; Logic1 opposite-signal flatten
        if in_sess[i]:
            tv = trend_arr[i]
            if np.isfinite(tv):
                is_flat = len(positions) == 0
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
                        open_=float(opens[i]),
                        close=float(closes[i]),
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
                            open_=float(opens[i]),
                            close=float(closes[i]),
                            magic=float(tv),
                        )
                        if setup_side != 0 and setup_lvl is not None:
                            flat_setup_side = int(setup_side)
                            flat_setup_level = float(setup_lvl)
                if side == 0:
                    side = decide_arm(
                        leg_dir=leg_dir,
                        step_up=bool(step_up_now[i]),
                        step_dn=bool(step_dn_now[i]),
                        is_bull=bull_now,
                        green_break=bool(green_break[i]),
                        red=bool(red[i]),
                        close=float(closes[i]),
                        magic=float(tv),
                        leg_just_flipped=leg_just_flipped,
                        color_just_flipped=color_just_flipped,
                        color_streak=color_streak,
                        prev_close=float(closes[i - 1]) if i > 0 else float("nan"),
                        prev_magic=float(trend_arr[i - 1]) if i > 0 else float("nan"),
                    )
                if side != 0:
                    # Logic 1 — opposite signal closes other side
                    opp = -int(side)
                    doomed = [p for p in positions if p["side"] == opp]
                    for p in doomed:
                        close_position(p, float(closes[i]), "SIGNAL", t, ts)
                    positions[:] = [p for p in positions if p["side"] != opp]
                    pend[opp] = -1

                    # One trade only: already in this side → no second entry
                    if any(p["side"] == side for p in positions):
                        pass
                    else:
                        level = float(highs[i] if side == 1 else lows[i])
                        ref = (
                            last_arm_px[side]
                            if last_arm_px[side] is not None
                            else last_entry[side]
                        )
                        if from_flat or gap_allows(side, level, ref, reentry_gap):
                            pend[side] = {"i": i, "level": level}
                            last_arm_px[side] = level

    if positions and n > 0:
        close_all("EOD", float(closes[-1]), times[-1], int(unix[-1]))

    wins = [tr for tr in trades if tr["pnl"] > 0]
    losses = [tr for tr in trades if tr["pnl"] <= 0]
    gross_profit = sum(tr["pnl"] for tr in wins)
    gross_loss = sum(-tr["pnl"] for tr in losses)
    pf = (gross_profit / gross_loss) if gross_loss > 0 else (999.0 if gross_profit > 0 else 0.0)

    stats = {
        "trades": int(len(trades)),
        "wins": int(len(wins)),
        "losses": int(len(losses)),
        "win_rate": round(float((len(wins) / len(trades) * 100.0) if trades else 0.0), 2),
        "net_pnl": round(float(sum(tr["pnl"] for tr in trades)), 2),
        "profit_factor": round(float(pf), 2),
        "max_drawdown": round(float(max_dd_pct), 2),
        "final_equity": round(float(equity), 2),
        "tp_count": int(tp_count),
        "sl_count": int(sl_count),
        "flip_count": 0,
    }
    return trades, markers, stats
