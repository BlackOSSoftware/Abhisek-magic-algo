"""Standalone Trend Break backtest over any IST date range (Target Mode or Reverse Only)."""

from __future__ import annotations

from typing import Any, Optional

import numpy as np
import pandas as pd

from engine.arm_signals import parse_session_hhmm, trend_break_setup
from engine.magic import compute_full
from engine.session import ist_day_key
from shared.timezone_utils import in_ist_session, to_ist


def run_trend_break_backtest(
    df: pd.DataFrame,
    *,
    start_date: str,
    end_date: str,
    tp_mode: str = "fixed_points",
    profit_target: float = 5.0,
    lot: float = 0.01,
    point_value: float = 100.0,
    session_start: str = "00:00",
    session_end: str = "23:59",
    cci_period: int = 20,
    atr_period: int = 5,
    atr_multiplier: float = 1.0,
    buy_enable: bool = True,
    sell_enable: bool = True,
) -> dict[str, Any]:
    """
    Replay Trend Break on `df` (UTC `time`, OHLC) and return full metrics + trade list
    for trades whose entry falls in [start_date, end_date] IST (YYYY-MM-DD).
    """
    if df is None or df.empty:
        return _empty_result(start_date, end_date)

    tm = compute_full(
        df.copy(),
        cci_period=cci_period,
        atr_multiplier=atr_multiplier,
        atr_period=atr_period,
    )
    n = len(tm)
    opens = tm["open"].to_numpy(dtype=float)
    highs = tm["high"].to_numpy(dtype=float)
    lows = tm["low"].to_numpy(dtype=float)
    closes = tm["close"].to_numpy(dtype=float)
    magic = tm["magic_trend"].to_numpy(dtype=float)
    bull_col = tm["is_bull"].tolist()
    times = tm["time"].tolist()

    sess = parse_session_hhmm(session_start, session_end)
    in_sess = [
        in_ist_session(
            t,
            start_hour=sess["session_start_hour"],
            end_hour=sess["session_end_hour"],
            start_minute=sess["session_start_minute"],
            end_minute=sess["session_end_minute"],
        )
        for t in times
    ]
    day_keys = [ist_day_key(t, 0.0) for t in times]
    ist_labels = [to_ist(t, 0.0).strftime("%Y-%m-%d %H:%M") for t in times]

    reverse_only = str(tp_mode or "").strip().lower() == "reverse_only"
    pt = float(profit_target) if (not reverse_only and profit_target and float(profit_target) > 0) else 0.0
    usd_per_pt = float(lot) * float(point_value)

    # side → (setup_idx, stop_level)
    pend: dict[int, Optional[tuple[int, float]]] = {1: None, -1: None}
    # active trade dict
    pos: Optional[dict[str, Any]] = None
    day = None
    day_hi, day_lo = float("-inf"), float("inf")
    need_touch_side = 0
    all_trades: list[dict[str, Any]] = []
    buy_sig = np.zeros(n, dtype=bool)
    sell_sig = np.zeros(n, dtype=bool)
    ex_buy = np.zeros(n, dtype=bool)
    ex_sell = np.zeros(n, dtype=bool)
    tp_buy = np.zeros(n, dtype=bool)
    tp_sell = np.zeros(n, dtype=bool)

    def _close_pos(exit_idx: int, exit_px: float, reason: str) -> None:
        nonlocal pos
        if pos is None:
            return
        side = pos["side"]
        if reason == "TP":
            if side == 1:
                tp_buy[exit_idx] = True
            else:
                tp_sell[exit_idx] = True
        else:
            if side == 1:
                ex_buy[exit_idx] = True
            else:
                ex_sell[exit_idx] = True
        pnl_pts = (exit_px - pos["entry"]) if side == 1 else (pos["entry"] - exit_px)
        all_trades.append(
            {
                "side": "BUY" if side == 1 else "SELL",
                "setup_time": ist_labels[pos["setup_idx"]],
                "entry_time": ist_labels[pos["entry_idx"]],
                "entry_day": day_keys[pos["entry_idx"]],
                "exit_time": ist_labels[exit_idx],
                "entry": round(float(pos["entry"]), 2),
                "exit": round(float(exit_px), 2),
                "reason": reason,
                "pnl_pts": round(float(pnl_pts), 2),
                "pnl_usd": round(float(pnl_pts * usd_per_pt), 2),
            }
        )
        pos = None

    for i in range(n):
        o, h, l, c = float(opens[i]), float(highs[i]), float(lows[i]), float(closes[i])
        cur_bull = None if pd.isna(bull_col[i]) else bool(bull_col[i])
        if day_keys[i] != day:
            day = day_keys[i]
            day_hi, day_lo = float("-inf"), float("inf")
        prev_hi, prev_lo = day_hi, day_lo
        day_hi, day_lo = max(day_hi, h), min(day_lo, l)

        filled_now = False
        for side in (1, -1):
            p = pend[side]
            if p is None or i <= p[0]:
                continue
            setup_i, level = p
            # 2-candle rule: a stop lives for the next candle only (same as chart + live)
            if i != setup_i + 1:
                pend[side] = None
                continue
            hit = (h >= level) if side == 1 else (l <= level)
            if not hit:
                pend[side] = None
                continue
            pend[side] = None
            if pos is not None and pos["side"] == side:
                continue
            fill = max(o, level) if side == 1 else min(o, level)
            if need_touch_side == -side:
                # Real opposite-side trade = trend changed → touch rule off
                need_touch_side = 0
            if pos is not None:
                _close_pos(i, fill, "REVERSE")
            if side == 1:
                sl = 0.0 if reverse_only else (prev_lo if np.isfinite(prev_lo) else l)
                tp = 0.0 if reverse_only else (fill + pt)
                buy_sig[i] = True
            else:
                sl = 0.0 if reverse_only else (prev_hi if np.isfinite(prev_hi) else h)
                tp = 0.0 if reverse_only else (fill - pt)
                sell_sig[i] = True
            pos = {"side": side, "entry": fill, "sl": sl, "tp": tp, "setup_idx": setup_i, "entry_idx": i}
            filled_now = True

        if cur_bull is not None:
            if not cur_bull and pend[1] is not None:
                pend[1] = None
            if cur_bull and pend[-1] is not None:
                pend[-1] = None

        if pos is not None and not reverse_only:
            side = pos["side"]
            hit_sl = (not filled_now) and ((l <= pos["sl"]) if side == 1 else (h >= pos["sl"]))
            hit_tp = pt > 0 and ((h >= pos["tp"]) if side == 1 else (l <= pos["tp"]))
            if hit_sl:
                _close_pos(i, pos["sl"], "SL")
            elif hit_tp:
                _close_pos(i, pos["tp"], "TP")
                need_touch_side = side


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
        if side == 0 or level is None or (pos is not None and pos["side"] == side):
            continue
        pend[side] = (i, float(level))

    # Filter trades & candles to selected IST date range
    trades = [t for t in all_trades if start_date <= t["entry_day"] <= end_date]
    for idx, t in enumerate(trades, 1):
        t["idx"] = idx
        t.pop("entry_day", None)

    candles: list[dict[str, Any]] = []
    for i in range(n):
        if not (start_date <= day_keys[i] <= end_date):
            continue
        candles.append(
            {
                "time": int(pd.Timestamp(times[i]).timestamp()),
                "open": float(opens[i]),
                "high": float(highs[i]),
                "low": float(lows[i]),
                "close": float(closes[i]),
                "magic_trend": float(magic[i]) if np.isfinite(magic[i]) else None,
                "is_bull": bool(bull_col[i]) if not pd.isna(bull_col[i]) else None,
                "buy_signal": bool(buy_sig[i]),
                "sell_signal": bool(sell_sig[i]),
                "exit_buy": bool(ex_buy[i]),
                "exit_sell": bool(ex_sell[i]),
                "tp_buy": bool(tp_buy[i]),
                "tp_sell": bool(tp_sell[i]),
            }
        )

    out = _summarize(trades, start_date, end_date, len(candles))
    out["candles"] = candles
    return out


def _empty_result(start_date: str, end_date: str) -> dict[str, Any]:
    out = _summarize([], start_date, end_date, 0)
    out["candles"] = []
    return out


def _monthly_breakdown(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group trades by IST entry month (YYYY-MM); drawdown is measured within each month."""
    months: dict[str, list[dict[str, Any]]] = {}
    for t in trades:
        months.setdefault(t["entry_time"][:7], []).append(t)

    out: list[dict[str, Any]] = []
    for month in sorted(months):
        rows = months[month]
        wins = [t for t in rows if t["pnl_usd"] > 0]
        losses = [t for t in rows if t["pnl_usd"] <= 0]
        cum = peak = max_dd = 0.0
        for t in rows:
            cum += t["pnl_usd"]
            peak = max(peak, cum)
            max_dd = max(max_dd, peak - cum)
        best = max(rows, key=lambda t: t["pnl_usd"])
        worst = min(rows, key=lambda t: t["pnl_usd"])
        out.append(
            {
                "month": month,
                "trades": len(rows),
                "wins": len(wins),
                "losses": len(losses),
                "win_rate_pct": round(len(wins) / len(rows) * 100.0, 1),
                "net_usd": round(sum(t["pnl_usd"] for t in rows), 2),
                "net_pts": round(sum(t["pnl_pts"] for t in rows), 2),
                "max_drawdown_usd": round(max_dd, 2),
                "largest_win_usd": round(best["pnl_usd"], 2) if best["pnl_usd"] > 0 else 0.0,
                "largest_win_time": best["entry_time"] if best["pnl_usd"] > 0 else None,
                "largest_loss_usd": round(worst["pnl_usd"], 2) if worst["pnl_usd"] < 0 else 0.0,
                "largest_loss_time": worst["entry_time"] if worst["pnl_usd"] < 0 else None,
                "tp_count": sum(1 for t in rows if t["reason"] == "TP"),
                "sl_count": sum(1 for t in rows if t["reason"] == "SL"),
                "reverse_count": sum(1 for t in rows if t["reason"] == "REVERSE"),
            }
        )
    return out


def _summarize(trades: list[dict[str, Any]], start_date: str, end_date: str, bars: int) -> dict[str, Any]:
    total = len(trades)
    wins = [t for t in trades if t["pnl_pts"] > 0]
    losses = [t for t in trades if t["pnl_pts"] <= 0]
    tp_count = sum(1 for t in trades if t["reason"] == "TP")
    sl_count = sum(1 for t in trades if t["reason"] == "SL")
    rev_count = sum(1 for t in trades if t["reason"] == "REVERSE")

    total_pts = sum(t["pnl_pts"] for t in trades)
    total_usd = sum(t["pnl_usd"] for t in trades)
    gross_win = sum(t["pnl_pts"] for t in wins)
    gross_loss = abs(sum(t["pnl_pts"] for t in losses))
    pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else (999.0 if gross_win > 0 else 0.0)

    cum_pts = 0.0
    cum_usd = 0.0
    peak_pts = 0.0
    peak_usd = 0.0
    max_dd_pts = 0.0
    max_dd_usd = 0.0
    cur_w = max_w = 0
    cur_l = max_l = 0
    equity: list[dict[str, Any]] = []

    for t in trades:
        cum_pts += t["pnl_pts"]
        cum_usd += t["pnl_usd"]
        if cum_pts > peak_pts:
            peak_pts = cum_pts
        if cum_usd > peak_usd:
            peak_usd = cum_usd
        dd_pts = peak_pts - cum_pts
        dd_usd = peak_usd - cum_usd
        if dd_pts > max_dd_pts:
            max_dd_pts = dd_pts
        if dd_usd > max_dd_usd:
            max_dd_usd = dd_usd

        if t["pnl_pts"] > 0:
            cur_w += 1
            cur_l = 0
            if cur_w > max_w:
                max_w = cur_w
        else:
            cur_l += 1
            cur_w = 0
            if cur_l > max_l:
                max_l = cur_l

        equity.append(
            {
                "time": t["exit_time"],
                "cum_pnl_pts": round(cum_pts, 2),
                "cum_pnl_usd": round(cum_usd, 2),
            }
        )

    best = max(trades, key=lambda t: t["pnl_usd"]) if trades else None
    worst = min(trades, key=lambda t: t["pnl_usd"]) if trades else None

    return {
        "start_date": start_date,
        "end_date": end_date,
        "bars_analyzed": bars,
        "largest_win_usd": round(best["pnl_usd"], 2) if best and best["pnl_usd"] > 0 else 0.0,
        "largest_win_time": best["entry_time"] if best and best["pnl_usd"] > 0 else None,
        "largest_loss_usd": round(worst["pnl_usd"], 2) if worst and worst["pnl_usd"] < 0 else 0.0,
        "largest_loss_time": worst["entry_time"] if worst and worst["pnl_usd"] < 0 else None,
        "monthly": _monthly_breakdown(trades),
        "total_trades": total,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round((len(wins) / total) * 100.0, 1) if total else 0.0,
        "tp_count": tp_count,
        "sl_count": sl_count,
        "reverse_count": rev_count,
        "total_pnl_pts": round(total_pts, 2),
        "total_pnl_usd": round(total_usd, 2),
        "avg_pnl_pts": round(total_pts / total, 2) if total else 0.0,
        "avg_win_pts": round(gross_win / len(wins), 2) if wins else 0.0,
        "avg_loss_pts": round(-gross_loss / len(losses), 2) if losses else 0.0,
        "profit_factor": pf,
        "max_drawdown_pts": round(max_dd_pts, 2),
        "max_drawdown_usd": round(max_dd_usd, 2),
        "max_consec_wins": max_w,
        "max_consec_losses": max_l,
        "equity_curve": equity,
        "trades": trades,
    }
