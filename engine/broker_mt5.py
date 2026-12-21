"""
MT5 broker adapter — keep connection warm; cache symbol_info; measure order RTT.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Optional

import pandas as pd

GOLD_ALIASES = (
    "XAUUSD",
    "XAUUSDm",
    "XAUUSD.",
    "XAUUSD.a",
    "XAUUSD.i",
    "XAUUSD#",
    "XAUUSD.i#",
    "GOLD.i#",
    "GOLD24-7.i#",
    "GOLD",
    "GOLDm",
    "GOLD.",
)


@dataclass
class SymbolCache:
    name: str
    digits: int
    point: float
    volume_min: float
    volume_max: float
    volume_step: float
    stops_level: int
    filling_mode: int
    trade_tick_value: float
    trade_contract_size: float


@dataclass
class OrderResult:
    ok: bool
    ticket: Optional[int] = None
    price: Optional[float] = None
    retcode: Optional[int] = None
    comment: str = ""
    rtt_ms: float = 0.0
    raw: Any = None


class BrokerMT5:
    def __init__(self, path: Optional[str] = None, magic: int = 26041501):
        self.path = path
        self.magic = magic
        self.connected = False
        self.resolved_symbol: Optional[str] = None
        self.symbol_cache: Optional[SymbolCache] = None
        self.last_error: str = ""
        self._mt5 = None

    def connect(self) -> bool:
        try:
            import MetaTrader5 as mt5

            self._mt5 = mt5
            if mt5.terminal_info() is not None:
                self.connected = True
                return True
            ok = mt5.initialize(path=self.path) if self.path else mt5.initialize()
            self.connected = bool(ok)
            if not ok:
                self.last_error = str(mt5.last_error())
            return self.connected
        except Exception as exc:
            self.connected = False
            self.last_error = str(exc)
            return False

    def shutdown(self) -> None:
        if self._mt5 is not None:
            try:
                self._mt5.shutdown()
            except Exception:
                pass
        self.connected = False

    def ensure(self) -> bool:
        if self.connected and self._mt5 and self._mt5.terminal_info() is not None:
            return True
        return self.connect()

    def account_info(self) -> Optional[dict]:
        if not self.ensure():
            return None
        info = self._mt5.account_info()
        if info is None:
            return None
        return {
            "login": info.login,
            "balance": info.balance,
            "equity": info.equity,
            "margin": info.margin,
            "server": info.server,
            "trade_allowed": bool(info.trade_allowed),
        }

    def resolve_symbol(self, symbol: str) -> str:
        mt5 = self._mt5
        wanted = symbol.strip()
        info = mt5.symbol_info(wanted)
        if info is not None and mt5.symbol_select(info.name, True):
            self.resolved_symbol = info.name
            self._cache_symbol(info)
            return info.name

        key = wanted.upper().replace("/", "")
        candidates: list[str] = []
        if key in ("XAUUSD", "GOLD", "XAU"):
            candidates.extend(GOLD_ALIASES)
        if key in ("NAS100", "US100", "USTEC", "TECH100"):
            candidates.extend(("US100", "NAS100", "USTEC", "NAS100m", "US100m"))

        for name in candidates:
            info = mt5.symbol_info(name)
            if info is None:
                continue
            if mt5.symbol_select(info.name, True):
                self.resolved_symbol = info.name
                self._cache_symbol(info)
                return info.name

        raise RuntimeError(f"Symbol '{symbol}' not found: {mt5.last_error()}")

    def search_symbols(self, query: str = "", limit: int = 40) -> list[dict]:
        """Search MT5 Market Watch / all symbols by name substring."""
        if not self.ensure():
            return []
        mt5 = self._mt5
        q = (query or "").strip().upper()
        limit = max(1, min(int(limit), 100))
        symbols = mt5.symbols_get()
        if symbols is None:
            return []
        out: list[dict] = []
        for s in symbols:
            name = str(s.name or "")
            if q and q not in name.upper():
                # also match description
                desc = str(getattr(s, "description", "") or "")
                if q not in desc.upper():
                    continue
            out.append(
                {
                    "symbol": name,
                    "description": str(getattr(s, "description", "") or ""),
                    "path": str(getattr(s, "path", "") or ""),
                    "trade_mode": int(getattr(s, "trade_mode", 0) or 0),
                    "visible": bool(getattr(s, "visible", False)),
                }
            )
            if len(out) >= limit:
                break
        # Prefer visible / currently selected symbols first when no query
        if not q:
            out.sort(key=lambda x: (0 if x["visible"] else 1, x["symbol"]))
            out = out[:limit]
        return out

    def _cache_symbol(self, info) -> None:
        self.symbol_cache = SymbolCache(
            name=info.name,
            digits=int(info.digits),
            point=float(info.point),
            volume_min=float(info.volume_min),
            volume_max=float(info.volume_max),
            volume_step=float(info.volume_step),
            stops_level=int(getattr(info, "trade_stops_level", 0) or 0),
            filling_mode=int(info.filling_mode),
            trade_tick_value=float(getattr(info, "trade_tick_value", 0) or 0),
            trade_contract_size=float(getattr(info, "trade_contract_size", 0) or 0),
        )

    def refresh_symbol_cache(self) -> None:
        if not self.resolved_symbol or not self.ensure():
            return
        info = self._mt5.symbol_info(self.resolved_symbol)
        if info:
            self._cache_symbol(info)

    def tick(self) -> Optional[dict]:
        if not self.ensure() or not self.resolved_symbol:
            return None
        t = self._mt5.symbol_info_tick(self.resolved_symbol)
        if t is None:
            self.last_error = str(self._mt5.last_error())
            return None
        return {"bid": float(t.bid), "ask": float(t.ask), "time": float(t.time), "last": float(t.last)}

    def copy_rates_m1(self, bars: int = 1500) -> pd.DataFrame:
        if not self.ensure() or not self.resolved_symbol:
            raise RuntimeError("MT5 not ready")
        mt5 = self._mt5
        rates = mt5.copy_rates_from_pos(self.resolved_symbol, mt5.TIMEFRAME_M1, 0, int(bars))
        if rates is None or len(rates) == 0:
            raise RuntimeError(f"No M1 rates: {mt5.last_error()}")
        df = pd.DataFrame(rates)
        df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
        return df[["time", "open", "high", "low", "close", "tick_volume"]].sort_values("time").reset_index(drop=True)

    def copy_rates(self, timeframe: str, bars: int = 500) -> pd.DataFrame:
        if not self.ensure() or not self.resolved_symbol:
            raise RuntimeError("MT5 not ready")
        mt5 = self._mt5
        mapping = {
            "M1": mt5.TIMEFRAME_M1,
            "M5": mt5.TIMEFRAME_M5,
            "M15": mt5.TIMEFRAME_M15,
            "M30": mt5.TIMEFRAME_M30,
            "H1": mt5.TIMEFRAME_H1,
            "H4": mt5.TIMEFRAME_H4,
            "D1": mt5.TIMEFRAME_D1,
        }
        tf = mapping.get(timeframe.upper())
        if tf is None:
            raise ValueError(f"Unsupported TF {timeframe}")
        rates = mt5.copy_rates_from_pos(self.resolved_symbol, tf, 0, int(bars))
        if rates is None or len(rates) == 0:
            raise RuntimeError(f"No rates: {mt5.last_error()}")
        df = pd.DataFrame(rates)
        df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
        return df[["time", "open", "high", "low", "close", "tick_volume"]].sort_values("time").reset_index(drop=True)

    def copy_rates_range(self, timeframe: str, start_utc, end_utc) -> pd.DataFrame:
        if not self.ensure() or not self.resolved_symbol:
            raise RuntimeError("MT5 not ready")
        mt5 = self._mt5
        mapping = {
            "M1": mt5.TIMEFRAME_M1,
            "M5": mt5.TIMEFRAME_M5,
            "M15": mt5.TIMEFRAME_M15,
            "M30": mt5.TIMEFRAME_M30,
            "H1": mt5.TIMEFRAME_H1,
            "H4": mt5.TIMEFRAME_H4,
            "D1": mt5.TIMEFRAME_D1,
        }
        tf = mapping.get(timeframe.upper())
        if tf is None:
            raise ValueError(f"Unsupported TF {timeframe}")
        rates = mt5.copy_rates_range(self.resolved_symbol, tf, start_utc, end_utc)
        if rates is None or len(rates) == 0:
            raise RuntimeError(f"No rates in range: {mt5.last_error()}")
        df = pd.DataFrame(rates)
        df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
        return df[["time", "open", "high", "low", "close", "tick_volume"]].sort_values("time").reset_index(drop=True)

    def positions(self, magic_only: bool = True) -> list[dict] | None:
        """Return open positions, or None if the MT5 query failed (do not treat as flat)."""
        if not self.ensure():
            return None
        mt5 = self._mt5
        # Prefer all positions then filter — symbol-scoped get can miss after symbol remap
        pos = mt5.positions_get()
        if pos is None:
            # positions_get() returns None on error; empty account is ()
            err = mt5.last_error()
            # (1, 'Success') style — treat real empty as []
            if err and int(err[0] or 0) not in (0, 1):
                return None
            return []
        out = []
        sym = (self.resolved_symbol or self.symbol or "").upper()
        for p in pos:
            if magic_only and int(p.magic) != int(self.magic):
                continue
            if sym and str(p.symbol).upper() != sym:
                # Still accept if comment/magic matches our algo (same account multi-symbol)
                # but UI is single-symbol — skip other symbols
                continue
            out.append(
                {
                    "ticket": int(p.ticket),
                    "side": "BUY" if p.type == mt5.ORDER_TYPE_BUY else "SELL",
                    "side_i": 1 if p.type == mt5.ORDER_TYPE_BUY else -1,
                    "volume": float(p.volume),
                    "price_open": float(p.price_open),
                    "sl": float(p.sl),
                    "tp": float(p.tp),
                    "profit": float(p.profit),
                    "magic": int(p.magic),
                    "symbol": p.symbol,
                    "time": int(p.time),
                }
            )
        return out

    def _filling(self) -> int:
        mt5 = self._mt5
        fm = self.symbol_cache.filling_mode if self.symbol_cache else 0
        # Prefer IOC then FOK then RETURN
        if fm & 2:
            return mt5.ORDER_FILLING_IOC
        if fm & 1:
            return mt5.ORDER_FILLING_FOK
        return mt5.ORDER_FILLING_RETURN

    def _norm_volume(self, lot: float) -> float:
        sc = self.symbol_cache
        if not sc:
            return round(lot, 2)
        step = sc.volume_step or 0.01
        v = max(sc.volume_min, min(sc.volume_max, lot))
        steps = round(v / step)
        return round(steps * step, 8)

    def order_market(
        self,
        *,
        side: int,
        lot: float,
        sl: float,
        tp: float,
        comment: str = "TM",
        deviation: int = 30,
    ) -> OrderResult:
        if not self.ensure() or not self.resolved_symbol:
            return OrderResult(ok=False, comment="not connected")
        mt5 = self._mt5
        tick = mt5.symbol_info_tick(self.resolved_symbol)
        if tick is None:
            return OrderResult(ok=False, comment=f"no tick {mt5.last_error()}")

        order_type = mt5.ORDER_TYPE_BUY if side == 1 else mt5.ORDER_TYPE_SELL
        price = float(tick.ask if side == 1 else tick.bid)
        volume = self._norm_volume(lot)
        digits = self.symbol_cache.digits if self.symbol_cache else 2
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": self.resolved_symbol,
            "volume": volume,
            "type": order_type,
            "price": price,
            "sl": round(float(sl), digits),
            "tp": round(float(tp), digits),
            "deviation": deviation,
            "magic": int(self.magic),
            "comment": comment[:31],
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": self._filling(),
        }
        t0 = time.perf_counter()
        result = mt5.order_send(request)
        rtt = (time.perf_counter() - t0) * 1000.0
        if result is None:
            return OrderResult(ok=False, comment=str(mt5.last_error()), rtt_ms=rtt)
        ok = result.retcode == mt5.TRADE_RETCODE_DONE
        return OrderResult(
            ok=ok,
            ticket=int(result.order) if result.order else None,
            price=float(result.price) if result.price else price,
            retcode=int(result.retcode),
            comment=str(result.comment or ""),
            rtt_ms=rtt,
            raw=result,
        )

    def modify_position_sl_tp(self, ticket: int, *, sl: float, tp: float) -> OrderResult:
        """Update SL/TP on an open MT5 position (e.g. after profit_target change)."""
        if not self.ensure():
            return OrderResult(ok=False, comment="not connected")
        mt5 = self._mt5
        pos_list = mt5.positions_get(ticket=int(ticket))
        if not pos_list:
            return OrderResult(ok=False, comment="position not found")
        p = pos_list[0]
        digits = self.symbol_cache.digits if self.symbol_cache else 2
        request = {
            "action": mt5.TRADE_ACTION_SLTP,
            "symbol": str(p.symbol),
            "position": int(ticket),
            "sl": round(float(sl), digits),
            "tp": round(float(tp), digits),
            "magic": int(self.magic),
        }
        t0 = time.perf_counter()
        result = mt5.order_send(request)
        rtt = (time.perf_counter() - t0) * 1000.0
        if result is None:
            return OrderResult(ok=False, comment=str(mt5.last_error()), rtt_ms=rtt)
        ok = result.retcode == mt5.TRADE_RETCODE_DONE
        return OrderResult(
            ok=ok,
            ticket=int(ticket),
            price=round(float(tp), digits),
            retcode=int(result.retcode),
            comment=str(result.comment or ""),
            rtt_ms=rtt,
            raw=result,
        )

    def close_position(self, ticket: int, deviation: int = 30) -> OrderResult:
        if not self.ensure():
            return OrderResult(ok=False, comment="not connected")
        mt5 = self._mt5
        pos_list = mt5.positions_get(ticket=ticket)
        if not pos_list:
            return OrderResult(ok=False, comment="position not found")
        p = pos_list[0]
        tick = mt5.symbol_info_tick(p.symbol)
        if tick is None:
            return OrderResult(ok=False, comment="no tick")
        if p.type == mt5.ORDER_TYPE_BUY:
            order_type = mt5.ORDER_TYPE_SELL
            price = float(tick.bid)
        else:
            order_type = mt5.ORDER_TYPE_BUY
            price = float(tick.ask)
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": p.symbol,
            "volume": float(p.volume),
            "type": order_type,
            "position": int(ticket),
            "price": price,
            "deviation": deviation,
            "magic": int(self.magic),
            "comment": "TM-close",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": self._filling(),
        }
        t0 = time.perf_counter()
        result = mt5.order_send(request)
        rtt = (time.perf_counter() - t0) * 1000.0
        if result is None:
            return OrderResult(ok=False, comment=str(mt5.last_error()), rtt_ms=rtt)
        ok = result.retcode == mt5.TRADE_RETCODE_DONE
        return OrderResult(
            ok=ok,
            ticket=int(ticket),
            price=float(result.price) if result.price else price,
            retcode=int(result.retcode),
            comment=str(result.comment or ""),
            rtt_ms=rtt,
            raw=result,
        )

    def close_side(self, side: int) -> list[OrderResult]:
        results = []
        for p in self.positions(magic_only=True) or []:
            if p["side_i"] == side:
                results.append(self.close_position(p["ticket"]))
        return results

    def close_all_magic(self) -> list[OrderResult]:
        return [self.close_position(p["ticket"]) for p in (self.positions(magic_only=True) or [])]

    def pending_orders(self, magic_only: bool = True) -> list[dict] | None:
        """Open MT5 pending stops/limits, or None if the query failed."""
        if not self.ensure():
            return None
        mt5 = self._mt5
        orders = mt5.orders_get()
        if orders is None:
            err = mt5.last_error()
            if err and int(err[0] or 0) not in (0, 1):
                return None
            return []
        out = []
        sym = (self.resolved_symbol or self.symbol or "").upper()
        for o in orders:
            if magic_only and int(o.magic) != int(self.magic):
                continue
            if sym and str(getattr(o, "symbol", "") or "").upper() != sym:
                continue
            typ = int(o.type)
            if typ == mt5.ORDER_TYPE_BUY_STOP:
                side_i, side = 1, "BUY"
            elif typ == mt5.ORDER_TYPE_SELL_STOP:
                side_i, side = -1, "SELL"
            elif typ == mt5.ORDER_TYPE_BUY_LIMIT:
                side_i, side = 1, "BUY"
            elif typ == mt5.ORDER_TYPE_SELL_LIMIT:
                side_i, side = -1, "SELL"
            else:
                continue
            out.append(
                {
                    "ticket": int(o.ticket),
                    "side": side,
                    "side_i": side_i,
                    "price": float(o.price_open),
                    "sl": float(o.sl),
                    "tp": float(o.tp),
                    "volume": float(o.volume_current),
                    "magic": int(o.magic),
                    "type": typ,
                    "symbol": str(getattr(o, "symbol", "") or ""),
                }
            )
        return out

    def cancel_order(self, ticket: int) -> OrderResult:
        if not self.ensure():
            return OrderResult(ok=False, comment="not connected")
        mt5 = self._mt5
        request = {
            "action": mt5.TRADE_ACTION_REMOVE,
            "order": int(ticket),
            "magic": int(self.magic),
            "comment": "TM-cancel",
        }
        t0 = time.perf_counter()
        result = mt5.order_send(request)
        rtt = (time.perf_counter() - t0) * 1000.0
        if result is None:
            return OrderResult(ok=False, comment=str(mt5.last_error()), rtt_ms=rtt)
        ok = result.retcode == mt5.TRADE_RETCODE_DONE
        return OrderResult(
            ok=ok,
            ticket=int(ticket),
            retcode=int(result.retcode),
            comment=str(result.comment or ""),
            rtt_ms=rtt,
            raw=result,
        )

    def cancel_pending_side(self, side: int) -> list[OrderResult]:
        return [
            self.cancel_order(o["ticket"])
            for o in (self.pending_orders(magic_only=True) or [])
            if o["side_i"] == side
        ]

    def order_pending_stop(
        self,
        *,
        side: int,
        price: float,
        lot: float,
        sl: float,
        tp: float,
        comment: str = "TM",
    ) -> OrderResult:
        """Place BUY_STOP / SELL_STOP only. Never market-chase if level already through.

        Close-at-high arms (e.g. 10:42 BUY @3693.53) used to fall back to market and
        fill at a different ask — those are false chase entries. Skip instead.
        """
        if not self.ensure() or not self.resolved_symbol:
            return OrderResult(ok=False, comment="not connected")
        mt5 = self._mt5
        tick = mt5.symbol_info_tick(self.resolved_symbol)
        if tick is None:
            return OrderResult(ok=False, comment=f"no tick {mt5.last_error()}")

        digits = self.symbol_cache.digits if self.symbol_cache else 2
        point = self.symbol_cache.point if self.symbol_cache else 0.01
        stops = int(self.symbol_cache.stops_level if self.symbol_cache else 0)
        min_dist = max(stops, 1) * point
        ask, bid = float(tick.ask), float(tick.bid)
        raw_level = round(float(price), digits)
        level = raw_level
        volume = self._norm_volume(lot)

        # Max we may nudge stop above/below market to satisfy broker stops_level.
        # Beyond this = breakout already done → reject (no market deal).
        max_nudge = max(min_dist * 3.0, 0.50)

        if side == 1:
            need = ask + min_dist
            if level < need:
                if need - raw_level > max_nudge + 1e-9:
                    return OrderResult(
                        ok=False,
                        comment=f"already_through ask={ask:.2f} lvl={raw_level:.2f}",
                        price=raw_level,
                    )
                level = round(need, digits)
        else:
            need = bid - min_dist
            if level > need:
                if raw_level - need > max_nudge + 1e-9:
                    return OrderResult(
                        ok=False,
                        comment=f"already_through bid={bid:.2f} lvl={raw_level:.2f}",
                        price=raw_level,
                    )
                level = round(need, digits)

        order_type = mt5.ORDER_TYPE_BUY_STOP if side == 1 else mt5.ORDER_TYPE_SELL_STOP
        request = {
            "action": mt5.TRADE_ACTION_PENDING,
            "symbol": self.resolved_symbol,
            "volume": volume,
            "type": order_type,
            "price": level,
            "sl": round(float(sl), digits),
            "tp": round(float(tp), digits),
            "magic": int(self.magic),
            "comment": comment[:31],
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": self._filling(),
        }
        t0 = time.perf_counter()
        result = mt5.order_send(request)
        rtt = (time.perf_counter() - t0) * 1000.0
        if result is None:
            return OrderResult(ok=False, comment=str(mt5.last_error()), rtt_ms=rtt)
        ok = result.retcode == mt5.TRADE_RETCODE_DONE
        return OrderResult(
            ok=ok,
            ticket=int(result.order) if result.order else None,
            price=level,
            retcode=int(result.retcode),
            comment=str(result.comment or ""),
            rtt_ms=rtt,
            raw=result,
        )
