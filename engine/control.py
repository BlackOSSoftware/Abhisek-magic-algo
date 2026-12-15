"""Control channel — API pushes commands; engine polls between ticks."""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class Command:
    name: str  # pause | resume | kill | sync | reload_settings | start | stop
    payload: dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)
    id: Optional[str] = None


class ControlChannel:
    def __init__(self, maxsize: int = 256):
        self._q: queue.Queue[Command] = queue.Queue(maxsize=maxsize)
        self._latest_settings: Optional[dict] = None
        self._settings_lock = threading.Lock()

    def send(self, name: str, payload: Optional[dict] = None, id: Optional[str] = None) -> bool:
        try:
            self._q.put_nowait(Command(name=name, payload=payload or {}, id=id))
            return True
        except queue.Full:
            return False

    def poll(self, max_n: int = 8) -> list[Command]:
        out: list[Command] = []
        for _ in range(max_n):
            try:
                out.append(self._q.get_nowait())
            except queue.Empty:
                break
        return out

    def set_pending_settings(self, settings: dict) -> None:
        with self._settings_lock:
            self._latest_settings = dict(settings)
        self.send("reload_settings", {"settings": settings})

    def take_pending_settings(self) -> Optional[dict]:
        with self._settings_lock:
            s = self._latest_settings
            self._latest_settings = None
            return s
