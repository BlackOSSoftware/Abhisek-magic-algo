"""Background batch writer — never on the order hot path."""

from __future__ import annotations

import json
import queue
import threading
import time
from typing import Any, Optional

from .db import close_thread_connection, init_db
from .queries import Queries


class EventWriter:
    """
    Engine pushes dicts; a daemon thread batches INSERT every flush_s or N items.
    Kinds:
      trade  → trades + daily_stats
      event  → events
      signal → signals
    """

    def __init__(
        self,
        db_path: str,
        *,
        flush_s: float = 1.0,
        batch_n: int = 32,
    ):
        self.db_path = db_path
        self.flush_s = flush_s
        self.batch_n = batch_n
        self._q: queue.Queue[Optional[dict]] = queue.Queue(maxsize=10_000)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        init_db(self.db_path)
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="db-writer", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        try:
            self._q.put_nowait(None)
        except queue.Full:
            pass
        if self._thread:
            self._thread.join(timeout=timeout)

    def push(self, item: dict) -> bool:
        """Non-blocking. Returns False if queue full (drop)."""
        try:
            self._q.put_nowait(item)
            return True
        except queue.Full:
            return False

    def push_event(self, kind: str, payload: dict | None = None, ts: float | None = None) -> bool:
        return self.push(
            {
                "type": "event",
                "ts": time.time() if ts is None else ts,
                "kind": kind,
                "payload": payload or {},
            }
        )

    def push_trade(self, trade: dict) -> bool:
        return self.push({"type": "trade", **trade})

    def push_signal(self, signal: dict) -> bool:
        return self.push({"type": "signal", **signal})

    def push_signal_status(self, *, bar_ts: int, side: str, status: str) -> bool:
        return self.push(
            {
                "type": "signal_status",
                "bar_ts": int(bar_ts),
                "side": str(side).upper(),
                "status": str(status).upper(),
            }
        )

    def drain_queue(self) -> int:
        """Drop buffered writes so a DB clear is not immediately refilled."""
        n = 0
        while True:
            try:
                item = self._q.get_nowait()
            except queue.Empty:
                break
            if item is not None:
                n += 1
        return n

    def _run(self) -> None:
        q = Queries(self.db_path)
        buf: list[dict] = []
        last = time.monotonic()
        try:
            while not self._stop.is_set():
                timeout = max(0.05, self.flush_s - (time.monotonic() - last))
                try:
                    item = self._q.get(timeout=timeout)
                except queue.Empty:
                    item = None
                if item is None and self._stop.is_set():
                    break
                if item is not None:
                    buf.append(item)
                if buf and (len(buf) >= self.batch_n or (time.monotonic() - last) >= self.flush_s):
                    self._flush(q, buf)
                    buf.clear()
                    last = time.monotonic()
            # drain
            while True:
                try:
                    item = self._q.get_nowait()
                except queue.Empty:
                    break
                if item is not None:
                    buf.append(item)
            if buf:
                self._flush(q, buf)
        finally:
            close_thread_connection()

    def _flush(self, q: Queries, buf: list[dict]) -> None:
        trades: list[dict] = []
        events: list[dict] = []
        signals: list[dict] = []
        signal_status: list[dict] = []
        for item in buf:
            t = item.get("type")
            if t == "trade":
                trades.append(item)
            elif t == "signal":
                signals.append(item)
            elif t == "signal_status":
                signal_status.append(item)
            else:
                events.append(
                    {
                        "ts": item.get("ts", time.time()),
                        "kind": item.get("kind", "info"),
                        "payload_json": json.dumps(
                            item.get("payload", {}),
                            separators=(",", ":"),
                            ensure_ascii=False,
                        ),
                    }
                )
        try:
            if trades:
                q.insert_trades_batch(trades)
                for tr in trades:
                    day = tr.get("day_key")
                    if not day:
                        continue
                    reason = (tr.get("reason") or "").upper()
                    q.upsert_daily_stats(
                        day,
                        {
                            "trades": 1,
                            "tp": 1 if reason == "TP" else 0,
                            "sl": 1 if reason == "SL" else 0,
                            "step": 1 if reason == "STEP" else 0,
                            "net_pnl": float(tr.get("pnl") or 0.0),
                        },
                    )
            if events:
                q.insert_events_batch(events)
            for sig in signals:
                q.insert_signal(sig)
            for st in signal_status:
                q.update_signal_status_by_bar(
                    int(st["bar_ts"]),
                    str(st["side"]),
                    str(st["status"]),
                )
        except Exception as exc:
            # Writer must never crash the process; log via stderr.
            print(f"[db-writer] flush error: {exc}", flush=True)
