"""Prepared / parameterized queries — no string concat for values."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Optional

from .db import get_connection, init_db


class Queries:
    def __init__(self, db_path: Optional[str] = None):
        if db_path:
            init_db(db_path)
        else:
            init_db()
        self._conn = get_connection(db_path)

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    # ── Settings ──────────────────────────────────────────────

    def get_settings(self) -> Optional[dict]:
        row = self._conn.execute("SELECT json, updated_at FROM settings WHERE id = 1").fetchone()
        if not row:
            return None
        data = json.loads(row["json"])
        data["_updated_at"] = row["updated_at"]
        return data

    def save_settings(self, settings: dict) -> str:
        payload = json.dumps(settings, separators=(",", ":"), ensure_ascii=False)
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO settings (id, json, updated_at)
                VALUES (1, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                ON CONFLICT(id) DO UPDATE SET
                  json = excluded.json,
                  updated_at = excluded.updated_at
                """,
                (payload,),
            )
            self._conn.execute(
                "INSERT INTO settings_history (json) VALUES (?)",
                (payload,),
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise
        row = self._conn.execute("SELECT updated_at FROM settings WHERE id = 1").fetchone()
        return row["updated_at"]

    # ── Trades ────────────────────────────────────────────────

    def insert_trade(self, trade: dict) -> int:
        cur = self._conn.execute(
            """
            INSERT INTO trades (
              ticket, symbol, side, entry, sl, tp, exit, pnl, lot, reason,
              entry_ts, exit_ts, magic, signal_bar_ts, day_key
            ) VALUES (
              :ticket, :symbol, :side, :entry, :sl, :tp, :exit, :pnl, :lot, :reason,
              :entry_ts, :exit_ts, :magic, :signal_bar_ts, :day_key
            )
            """,
            {
                "ticket": trade.get("ticket"),
                "symbol": trade["symbol"],
                "side": trade["side"],
                "entry": trade["entry"],
                "sl": trade.get("sl"),
                "tp": trade.get("tp"),
                "exit": trade.get("exit"),
                "pnl": trade.get("pnl"),
                "lot": trade.get("lot", 0.01),
                "reason": trade.get("reason"),
                "entry_ts": trade.get("entry_ts"),
                "exit_ts": trade.get("exit_ts"),
                "magic": trade.get("magic"),
                "signal_bar_ts": trade.get("signal_bar_ts"),
                "day_key": trade.get("day_key"),
            },
        )
        return int(cur.lastrowid)

    def insert_trades_batch(self, trades: list[dict]) -> int:
        if not trades:
            return 0
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.executemany(
                """
                INSERT INTO trades (
                  ticket, symbol, side, entry, sl, tp, exit, pnl, lot, reason,
                  entry_ts, exit_ts, magic, signal_bar_ts, day_key
                ) VALUES (
                  :ticket, :symbol, :side, :entry, :sl, :tp, :exit, :pnl, :lot, :reason,
                  :entry_ts, :exit_ts, :magic, :signal_bar_ts, :day_key
                )
                """,
                [
                    {
                        "ticket": t.get("ticket"),
                        "symbol": t["symbol"],
                        "side": t["side"],
                        "entry": t["entry"],
                        "sl": t.get("sl"),
                        "tp": t.get("tp"),
                        "exit": t.get("exit"),
                        "pnl": t.get("pnl"),
                        "lot": t.get("lot", 0.01),
                        "reason": t.get("reason"),
                        "entry_ts": t.get("entry_ts"),
                        "exit_ts": t.get("exit_ts"),
                        "magic": t.get("magic"),
                        "signal_bar_ts": t.get("signal_bar_ts"),
                        "day_key": t.get("day_key"),
                    }
                    for t in trades
                ],
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise
        return len(trades)

    def list_trades(
        self,
        *,
        day_key: Optional[str] = None,
        symbol: Optional[str] = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[dict]:
        clauses: list[str] = []
        params: list[Any] = []
        if day_key:
            clauses.append("day_key = ?")
            params.append(day_key)
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.extend([int(limit), int(offset)])
        rows = self._conn.execute(
            f"""
            SELECT id, ticket, symbol, side, entry, sl, tp, exit, pnl, lot, reason,
                   entry_ts, exit_ts, magic, signal_bar_ts, day_key, created_at
            FROM trades
            {where}
            ORDER BY COALESCE(exit_ts, entry_ts) DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    def today_pnl(self, day_key: str, symbol: Optional[str] = None) -> dict:
        if symbol:
            row = self._conn.execute(
                """
                SELECT
                  COUNT(*) AS trades,
                  COALESCE(SUM(pnl), 0) AS net_pnl,
                  COALESCE(SUM(CASE WHEN reason != 'MANUAL' THEN pnl ELSE 0 END), 0) AS system_pnl,
                  COALESCE(SUM(CASE WHEN reason = 'TP' THEN 1 ELSE 0 END), 0) AS tp,
                  COALESCE(SUM(CASE WHEN reason = 'SL' THEN 1 ELSE 0 END), 0) AS sl,
                  COALESCE(SUM(CASE WHEN reason = 'STEP' THEN 1 ELSE 0 END), 0) AS step
                FROM trades
                WHERE day_key = ? AND symbol = ?
                """,
                (day_key, symbol),
            ).fetchone()
        else:
            row = self._conn.execute(
                """
                SELECT
                  COUNT(*) AS trades,
                  COALESCE(SUM(pnl), 0) AS net_pnl,
                  COALESCE(SUM(CASE WHEN reason != 'MANUAL' THEN pnl ELSE 0 END), 0) AS system_pnl,
                  COALESCE(SUM(CASE WHEN reason = 'TP' THEN 1 ELSE 0 END), 0) AS tp,
                  COALESCE(SUM(CASE WHEN reason = 'SL' THEN 1 ELSE 0 END), 0) AS sl,
                  COALESCE(SUM(CASE WHEN reason = 'STEP' THEN 1 ELSE 0 END), 0) AS step
                FROM trades
                WHERE day_key = ?
                """,
                (day_key,),
            ).fetchone()
        return dict(row)

    # ── Events ────────────────────────────────────────────────

    def insert_events_batch(self, events: list[dict]) -> int:
        if not events:
            return 0
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.executemany(
                "INSERT INTO events (ts, kind, payload_json) VALUES (?, ?, ?)",
                [
                    (
                        float(e["ts"]),
                        str(e["kind"]),
                        e["payload_json"]
                        if isinstance(e.get("payload_json"), str)
                        else json.dumps(e.get("payload", {}), separators=(",", ":")),
                    )
                    for e in events
                ],
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise
        return len(events)

    def list_events(self, *, kind: Optional[str] = None, limit: int = 100) -> list[dict]:
        if kind:
            rows = self._conn.execute(
                """
                SELECT id, ts, kind, payload_json, created_at
                FROM events WHERE kind = ?
                ORDER BY ts DESC LIMIT ?
                """,
                (kind, int(limit)),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT id, ts, kind, payload_json, created_at
                FROM events
                ORDER BY ts DESC LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["payload"] = json.loads(d.pop("payload_json") or "{}")
            except Exception:
                d["payload"] = {}
            out.append(d)
        return out

    # ── Daily stats ───────────────────────────────────────────

    def upsert_daily_stats(self, day_key: str, delta: dict) -> None:
        self._conn.execute(
            """
            INSERT INTO daily_stats (day_key, trades, tp, sl, step, net_pnl)
            VALUES (:day_key, :trades, :tp, :sl, :step, :net_pnl)
            ON CONFLICT(day_key) DO UPDATE SET
              trades = trades + excluded.trades,
              tp = tp + excluded.tp,
              sl = sl + excluded.sl,
              step = step + excluded.step,
              net_pnl = net_pnl + excluded.net_pnl,
              updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            """,
            {
                "day_key": day_key,
                "trades": int(delta.get("trades", 1)),
                "tp": int(delta.get("tp", 0)),
                "sl": int(delta.get("sl", 0)),
                "step": int(delta.get("step", 0)),
                "net_pnl": float(delta.get("net_pnl", 0.0)),
            },
        )

    def get_daily_stats(self, day_key: str) -> Optional[dict]:
        row = self._conn.execute(
            "SELECT * FROM daily_stats WHERE day_key = ?",
            (day_key,),
        ).fetchone()
        return dict(row) if row else None

    # ── Signals ───────────────────────────────────────────────

    def insert_signal(self, signal: dict) -> int:
        cur = self._conn.execute(
            """
            INSERT INTO signals (ts, side, level, status, bar_ts, magic_trend)
            VALUES (:ts, :side, :level, :status, :bar_ts, :magic_trend)
            """,
            {
                "ts": signal["ts"],
                "side": signal["side"],
                "level": signal["level"],
                "status": signal.get("status", "ARMED"),
                "bar_ts": signal.get("bar_ts"),
                "magic_trend": signal.get("magic_trend"),
            },
        )
        return int(cur.lastrowid)

    def update_signal_status(self, signal_id: int, status: str) -> None:
        self._conn.execute(
            "UPDATE signals SET status = ? WHERE id = ?",
            (status, signal_id),
        )

    def update_signal_status_by_bar(self, bar_ts: int, side: str, status: str) -> int:
        cur = self._conn.execute(
            """
            UPDATE signals SET status = ?
            WHERE bar_ts = ? AND side = ? AND status = 'ARMED'
            """,
            (status, int(bar_ts), str(side).upper()),
        )
        return int(cur.rowcount or 0)

    def list_signals(self, *, status: Optional[str] = None, limit: int = 100) -> list[dict]:
        if status:
            rows = self._conn.execute(
                """
                SELECT id, ts, side, level, status, bar_ts, magic_trend, created_at
                FROM signals WHERE status = ?
                ORDER BY ts DESC LIMIT ?
                """,
                (status, int(limit)),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT id, ts, side, level, status, bar_ts, magic_trend, created_at
                FROM signals
                ORDER BY ts DESC LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def clear_runtime_tables(self) -> dict[str, int]:
        """Wipe trades/events/signals/stats. Keeps settings (and settings_history cleared)."""
        tables = ("trades", "events", "signals", "daily_stats", "settings_history")
        counts: dict[str, int] = {}
        conn = self._conn
        conn.execute("BEGIN")
        try:
            for name in tables:
                try:
                    before = conn.execute(f"SELECT COUNT(*) AS n FROM {name}").fetchone()
                    n = int(before["n"] if before is not None else 0)
                except Exception:
                    n = 0
                conn.execute(f"DELETE FROM {name}")
                counts[name] = n
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        try:
            conn.execute("VACUUM")
        except Exception:
            pass
        return counts
