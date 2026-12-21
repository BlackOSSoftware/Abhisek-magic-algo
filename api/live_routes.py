""" /live/* routes — status, stream, settings, control, trades, chart """

from __future__ import annotations

import asyncio
import json
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from api.persistence import get_queries, load_or_default_settings, save_settings_dict
from engine.loop import get_engine
from shared.config import load_settings

router = APIRouter(prefix="/live", tags=["live"])


class SettingsUpdate(BaseModel):
    data: dict[str, Any] = Field(default_factory=dict)

    class Config:
        extra = "allow"


@router.get("/status")
def live_status() -> dict:
    eng = get_engine()
    # Keep day H/L fresh for Strategy SL preview even when engine is STOPPED
    try:
        if eng.state.day_high is None or eng.state.day_low is None:
            eng.refresh_day_extremes()
    except Exception:
        pass
    fresh = eng.state.snapshot_dict()
    cached = eng.publisher.latest()
    if not cached:
        return fresh
    # Overlay authoritative control fields so stop/pause aren't masked by stale cache
    out = dict(cached)
    for k in (
        "engine",
        "session_active",
        "pending",
        "open_legs",
        "gap_levels",
        "breakout_levels",
        "today_pnl",
        "signals_today",
        "floating_pnl",
        "settings",
    ):
        if k in fresh:
            out[k] = fresh[k]
    return out


@router.get("/day")
def live_day() -> dict:
    """Today's IST day high / low (detected from M1)."""
    eng = get_engine()
    return eng.refresh_day_extremes()


@router.websocket("/stream")
async def live_stream(ws: WebSocket):
    await ws.accept()
    eng = get_engine()
    q: asyncio.Queue = asyncio.Queue(maxsize=64)
    loop = asyncio.get_running_loop()

    def on_snap(snap: dict) -> None:
        try:
            loop.call_soon_threadsafe(q.put_nowait, snap)
        except Exception:
            pass

    eng.publisher.subscribe(on_snap)
    # send latest immediately
    latest = eng.publisher.latest() or eng.state.snapshot_dict()
    await ws.send_text(json.dumps(latest))
    try:
        while True:
            try:
                snap = await asyncio.wait_for(q.get(), timeout=2.0)
                await ws.send_text(json.dumps(snap))
            except asyncio.TimeoutError:
                # heartbeat keepalive with cached status
                await ws.send_text(
                    json.dumps({"type": "ping", "snapshot": eng.state.snapshot_dict()})
                )
    except WebSocketDisconnect:
        return
    except Exception:
        try:
            await ws.close()
        except Exception:
            pass
    finally:
        eng.publisher.unsubscribe(on_snap)


@router.get("/settings")
def get_settings() -> dict:
    return load_or_default_settings()


def _as_bool(value: Any, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        s = value.strip().lower()
        if s in ("1", "true", "yes", "on"):
            return True
        if s in ("0", "false", "no", "off", ""):
            return False
    return default


@router.put("/settings")
def put_settings(body: dict[str, Any]) -> dict:
    # Accept either flat body or {data: {...}}
    data = body.get("data") if isinstance(body.get("data"), dict) else body
    # basic validation — reject NaN/inf/non-numeric before merge (NaN previously
    # persisted as null lots and broke live sizing)
    import math

    for key in ("lot", "buy_lot", "sell_lot", "reentry_gap", "profit_target"):
        if key not in data or data[key] is None:
            continue
        try:
            val = float(data[key])
        except (TypeError, ValueError):
            raise HTTPException(400, f"Invalid {key}")
        if not math.isfinite(val) or val <= 0:
            raise HTTPException(400, f"Invalid {key}")
        data[key] = val
    # Migrate legacy single lot → per-side if missing
    if "buy_lot" not in data and "lot" in data:
        data["buy_lot"] = data["lot"]
    if "sell_lot" not in data and "lot" in data:
        data["sell_lot"] = data["lot"]
    # Partial lot update must keep the other side from stored settings
    stored = load_or_default_settings()
    if "buy_lot" in data or "sell_lot" in data:
        if "buy_lot" not in data:
            data["buy_lot"] = float(stored.get("buy_lot") or stored.get("lot") or 0.01)
        if "sell_lot" not in data:
            data["sell_lot"] = float(stored.get("sell_lot") or stored.get("lot") or 0.01)
        data["buy_lot"] = float(data["buy_lot"])
        data["sell_lot"] = float(data["sell_lot"])
        data["lot"] = float(data["buy_lot"])
        if data["buy_lot"] <= 0 or data["sell_lot"] <= 0:
            raise HTTPException(400, "Invalid lot size")
        # Sanity caps (broker volume_min/max checked at order time)
        if data["buy_lot"] > 100 or data["sell_lot"] > 100:
            raise HTTPException(400, "Lot size too large (max 100)")
    if "profit_target" in data and float(data["profit_target"]) > 10_000:
        raise HTTPException(400, "Invalid profit_target")
    if "buy_sl_mode" in data and str(data["buy_sl_mode"]) not in ("day_extreme", "manual"):
        raise HTTPException(400, "Invalid buy_sl_mode")
    if "sell_sl_mode" in data and str(data["sell_sl_mode"]) not in ("day_extreme", "manual"):
        raise HTTPException(400, "Invalid sell_sl_mode")
    if "strategy_mode" in data:
        from engine.arm_signals import STRATEGY_MODES

        mode = str(data.get("strategy_mode") or "").strip().lower()
        if mode not in STRATEGY_MODES:
            raise HTTPException(400, f"Invalid strategy_mode (use {', '.join(STRATEGY_MODES)})")
        data["strategy_mode"] = mode
    if "timeframe" in data:
        from shared.config import ALLOWED_TIMEFRAMES

        tf = str(data.get("timeframe") or "M1").upper().strip()
        if tf not in ALLOWED_TIMEFRAMES:
            raise HTTPException(400, f"Invalid timeframe (use {', '.join(ALLOWED_TIMEFRAMES)})")
        data["timeframe"] = tf
        data["strategy_name"] = f"Trend Magic {tf}"
    for sk in ("buy_sl_manual", "sell_sl_manual"):
        if sk in data and data[sk] is not None:
            try:
                pts = float(data[sk])
            except (TypeError, ValueError):
                raise HTTPException(400, f"Invalid {sk}")
            if not math.isfinite(pts) or pts <= 0:
                raise HTTPException(400, f"Invalid {sk}")
            data[sk] = pts
    # Only coerce side toggles when the client actually sent them —
    # otherwise partial PUTs (System page) would force both sides ON.
    if "buy_enable" in data:
        data["buy_enable"] = _as_bool(data.get("buy_enable"), True)
    if "sell_enable" in data:
        data["sell_enable"] = _as_bool(data.get("sell_enable"), True)
    for bk, default in (
        ("mode_change_cancel_pending", True),
        ("mode_change_close_positions", False),
        ("side_off_cancel_pending", True),
        ("side_off_close_positions", False),
    ):
        if bk in data:
            data[bk] = _as_bool(data.get(bk), default)
    # Validate both-off against merged result (stored + patch)
    merged_preview = {**load_or_default_settings(), **data}
    buy_on = _as_bool(merged_preview.get("buy_enable", True), True)
    sell_on = _as_bool(merged_preview.get("sell_enable", True), True)
    if not buy_on and not sell_on:
        raise HTTPException(400, "Enable at least one side (BUY or SELL)")
    # TP is fixed points only — no manual target price in UI
    # (only force when strategy fields are being saved, not bare system patches)
    strategy_touch = any(
        k in data
        for k in (
            "lot",
            "buy_lot",
            "sell_lot",
            "profit_target",
            "reentry_gap",
            "tp_mode",
            "tp_manual_price",
            "buy_enable",
            "sell_enable",
            "buy_sl_mode",
            "sell_sl_mode",
            "timeframe",
            "strategy_mode",
        )
    )
    if strategy_touch:
        eff_mode = str(data.get("strategy_mode") or stored.get("strategy_mode") or "classic").strip().lower()
        req_tp = str(data.get("tp_mode") or stored.get("tp_mode") or "fixed_points").strip().lower()
        data["tp_mode"] = "reverse_only" if (eff_mode == "trend_break" and req_tp == "reverse_only") else "fixed_points"
        data["tp_manual_price"] = None
        # No max-leg UI — keep stacking effectively unlimited
        data["max_buy_legs"] = 9999
        data["max_sell_legs"] = 9999
    updated_at = save_settings_dict(data)
    eng = get_engine()
    # Apply immediately (don't wait for engine poll) so BUY/SELL/lot take effect now
    try:
        eng._apply_settings(data, user_change=True)
    except Exception:
        eng.control.set_pending_settings(data)
    else:
        eng.control.set_pending_settings(data)
    return {"ok": True, "updated_at": updated_at, "settings": load_or_default_settings()}


@router.post("/control/{action}")
def control(action: str) -> dict:
    action = action.lower().strip()
    allowed = {"pause", "resume", "kill", "sync", "start", "stop"}
    if action not in allowed:
        raise HTTPException(400, f"Unknown action {action}")
    eng = get_engine()
    ok = eng.control.send(action)
    if not ok:
        raise HTTPException(503, "Control channel full")
    # Ensure engine thread is up for start/resume
    if action in ("start", "resume") and (eng._thread is None or not eng._thread.is_alive()):
        eng.start_background()
    return {"ok": True, "action": action}


@router.get("/trades")
def trades(day_key: Optional[str] = None, limit: int = 200, offset: int = 0) -> dict:
    s = load_settings()
    q = get_queries(s)
    limit = max(1, min(int(limit), 2000))
    offset = max(0, int(offset))
    rows = q.list_trades(day_key=day_key, symbol=None, limit=limit, offset=offset)
    return {"trades": rows, "count": len(rows), "limit": limit, "offset": offset}


@router.get("/trades/today")
def trades_today() -> dict:
    eng = get_engine()
    day = eng.state.day_key
    s = load_settings()
    q = get_queries(s)
    if not day:
        return {"trades": [], "stats": {}}
    rows = q.list_trades(day_key=day, limit=500)
    stats = q.today_pnl(day)
    return {"day_key": day, "trades": rows, "stats": stats}


@router.get("/events")
def events(kind: Optional[str] = None, limit: int = 100) -> dict:
    q = get_queries()
    return {"events": q.list_events(kind=kind, limit=limit)}


@router.get("/chart/tail")
def chart_tail(bars: int = 300, timeframe: Optional[str] = None) -> dict:
    eng = get_engine()
    requested = int(bars)
    bars = max(50, min(requested, 2000))
    from shared.config import ALLOWED_TIMEFRAMES

    # Default = strategy timeframe so chart matches live arms
    tf = (timeframe or getattr(eng.settings, "timeframe", None) or "M1").upper().strip()
    if tf not in ALLOWED_TIMEFRAMES:
        raise HTTPException(400, f"Unsupported timeframe {timeframe}")
    try:
        candles = eng.chart_tail(bars=bars, timeframe=tf)
        return {"timeframe": tf, "candles": candles, "bars": bars}
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(503, str(exc))


@router.get("/signals")
def signals(status: Optional[str] = None, limit: int = 100) -> dict:
    q = get_queries()
    return {"signals": q.list_signals(status=status, limit=limit)}


@router.get("/trade-check")
def trade_check(bars: int = 800) -> dict:
    """
    Live trade checker: chart EXIT/BUY/SELL signals vs DB signals + trades.
    EXIT B/S must follow OUR signals (not MT5 history alone).
    """
    eng = get_engine()
    bars = max(100, min(int(bars), 2000))
    try:
        report = eng.run_trade_check(bars=bars)
    except Exception as exc:
        raise HTTPException(503, f"trade_check failed: {exc}") from exc
    return report


@router.get("/symbols")
def symbols(q: str = "", limit: int = 40) -> dict:
    """Search MT5 symbols for the Strategy symbol picker."""
    eng = get_engine()
    try:
        if not eng.broker.ensure():
            raise HTTPException(503, "MT5 not connected")
        rows = eng.broker.search_symbols(query=q or "", limit=limit)
        return {"symbols": rows, "count": len(rows), "query": q}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, str(exc))


@router.post("/db/clear")
def clear_db(confirm: bool = False) -> dict:
    """Clear trades / events / signals / daily_stats. Keeps settings. Does not close MT5 positions."""
    if not confirm:
        raise HTTPException(400, "Pass confirm=true to clear the database")
    eng = get_engine()
    drained = 0
    try:
        if eng.writer:
            drained = int(eng.writer.drain_queue())
    except Exception:
        drained = 0
    q = get_queries()
    try:
        deleted = q.clear_runtime_tables()
    except Exception as exc:
        raise HTTPException(500, f"DB clear failed: {exc}") from exc

    # Reset in-memory today counters so UI does not keep stale PnL/signal counts
    try:
        st = eng.strategy.state
        st.today_pnl = 0.0
        st.tp_count = 0
        st.sl_count = 0
        st.step_count = 0
        st.signals_today = 0
        eng.state.update(
            today_pnl=0.0,
            tp_count=0,
            sl_count=0,
            step_count=0,
            signals_today=0,
        )
        eng._refresh_state_from_strategy()
        eng._publish()
    except Exception:
        pass

    try:
        if eng.writer:
            eng.writer.push_event("db_cleared", {"deleted": deleted, "drained": drained})
    except Exception:
        pass

    return {"ok": True, "deleted": deleted, "drained_queue": drained}


@router.post("/backtest/trend-break")
def backtest_trend_break(body: dict[str, Any]) -> dict:
    """Run Trend Break backtest over an IST date range using live MT5 historical bars."""
    from datetime import datetime, timedelta, timezone

    from backtest.trend_break_bt import run_trend_break_backtest
    from shared.timezone_utils import correct_times_to_utc

    start_date = str(body.get("start_date") or "").strip()
    end_date = str(body.get("end_date") or "").strip()
    if not start_date or not end_date:
        raise HTTPException(400, "start_date and end_date (YYYY-MM-DD) are required")
    try:
        d0 = datetime.strptime(start_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        d1 = datetime.strptime(end_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise HTTPException(400, "Invalid date format (use YYYY-MM-DD)") from exc
    if d1 < d0:
        raise HTTPException(400, "end_date must be >= start_date")

    eng = get_engine()
    tf = str(body.get("timeframe") or eng.settings.timeframe or "M15").upper().strip()
    tp_mode = str(body.get("tp_mode") or "fixed_points").strip().lower()
    if tp_mode not in ("fixed_points", "reverse_only"):
        tp_mode = "fixed_points"
    profit_target = float(body.get("profit_target") or eng.settings.profit_target or 5.0)
    lot = float(body.get("lot") or eng.settings.buy_lot or 0.01)
    session_start = str(body.get("session_start") or eng.settings.session_start or "00:00")
    session_end = str(body.get("session_end") or eng.settings.session_end or "23:59")

    # Fetch with 4-day warmup before start_date and 1-day buffer after end_date (broker clock)
    offset_h = float(getattr(eng, "_broker_offset", 0.0) or 0.0)
    fetch_start = d0 - timedelta(days=4) - timedelta(hours=offset_h)
    fetch_end = d1 + timedelta(days=2) - timedelta(hours=offset_h)
    try:
        raw = eng.broker.copy_rates_range(tf, fetch_start, fetch_end)
        df = correct_times_to_utc(raw, offset_h)
    except Exception as exc:
        raise HTTPException(502, f"MT5 history fetch failed: {exc}") from exc

    res = run_trend_break_backtest(
        df,
        start_date=start_date,
        end_date=end_date,
        tp_mode=tp_mode,
        profit_target=profit_target,
        lot=lot,
        point_value=float(getattr(eng.settings, "point_value", 100.0) or 100.0),
        session_start=session_start,
        session_end=session_end,
        cci_period=int(getattr(eng.settings, "cci_period", 20) or 20),
        atr_period=int(getattr(eng.settings, "atr_period", 5) or 5),
        atr_multiplier=float(getattr(eng.settings, "atr_multiplier", 1.0) or 1.0),
    )
    res["timeframe"] = tf
    res["tp_mode"] = tp_mode
    res["profit_target"] = profit_target
    res["lot"] = lot
    res["symbol"] = eng.settings.symbol
    return res
