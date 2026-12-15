"""Fast SQLite access — WAL, prepared statements, single-writer friendly."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Optional

_SCHEMA = Path(__file__).with_name("schema.sql")
_local = threading.local()
_db_path: Optional[Path] = None
_init_lock = threading.Lock()
_initialized = False


def configure(db_path: str | Path) -> None:
    global _db_path, _initialized
    _db_path = Path(db_path)
    _db_path.parent.mkdir(parents=True, exist_ok=True)
    _initialized = False


def _apply_pragmas(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA cache_size=-64000")
    conn.execute("PRAGMA mmap_size=268435456")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")


def get_connection(db_path: Optional[str | Path] = None) -> sqlite3.Connection:
    """Thread-local connection. Fast path: reuse existing handle."""
    global _db_path
    path = Path(db_path) if db_path else _db_path
    if path is None:
        path = Path("./data/live.db")
        _db_path = path
    path.parent.mkdir(parents=True, exist_ok=True)

    conn = getattr(_local, "conn", None)
    conn_path = getattr(_local, "path", None)
    if conn is not None and conn_path == str(path):
        return conn

    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass

    conn = sqlite3.connect(
        str(path),
        check_same_thread=False,
        isolation_level=None,  # autocommit; we wrap batches explicitly
        timeout=30.0,
    )
    conn.row_factory = sqlite3.Row
    _apply_pragmas(conn)
    _local.conn = conn
    _local.path = str(path)
    return conn


def init_db(db_path: Optional[str | Path] = None) -> sqlite3.Connection:
    """Create schema once. Idempotent."""
    global _initialized
    if db_path:
        configure(db_path)
    conn = get_connection(db_path)
    with _init_lock:
        if _initialized and db_path is None:
            return conn
        sql = _SCHEMA.read_text(encoding="utf-8")
        conn.executescript(sql)
        _initialized = True
    return conn


def close_thread_connection() -> None:
    conn = getattr(_local, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass
        _local.conn = None
        _local.path = None
