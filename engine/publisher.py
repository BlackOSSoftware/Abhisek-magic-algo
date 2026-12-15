"""Fire-and-forget snapshot publisher — memory ring + optional Redis pub/sub."""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from typing import Any, Callable, Optional


class SnapshotPublisher:
    def __init__(self, redis_url: Optional[str] = None, channel: str = "live:snapshot"):
        self.redis_url = redis_url
        self.channel = channel
        self._subscribers: list[Callable[[dict], None]] = []
        self._lock = threading.Lock()
        self._latest: Optional[dict] = None
        self._ring: deque[dict] = deque(maxlen=64)
        self._redis = None
        self._redis_failed = False
        if redis_url:
            self._try_redis()

    def _try_redis(self) -> None:
        try:
            import redis

            self._redis = redis.Redis.from_url(self.redis_url, socket_connect_timeout=0.2)
            self._redis.ping()
            self._redis_failed = False
        except Exception:
            self._redis = None
            self._redis_failed = True

    def subscribe(self, cb: Callable[[dict], None]) -> None:
        with self._lock:
            self._subscribers.append(cb)

    def unsubscribe(self, cb: Callable[[dict], None]) -> None:
        with self._lock:
            self._subscribers = [s for s in self._subscribers if s is not cb]

    def latest(self) -> Optional[dict]:
        return self._latest

    def publish(self, snapshot: dict) -> None:
        """Never raises into the hot path."""
        snap = dict(snapshot)
        snap["_pub_ts"] = time.time()
        self._latest = snap
        self._ring.append(snap)
        subs = []
        with self._lock:
            subs = list(self._subscribers)
        for cb in subs:
            try:
                cb(snap)
            except Exception:
                pass
        if self._redis is not None:
            try:
                self._redis.publish(self.channel, json.dumps(snap, separators=(",", ":")))
                self._redis.set("live:snapshot:latest", json.dumps(snap, separators=(",", ":")))
            except Exception:
                self._redis = None
                self._redis_failed = True
