"""DB read/write helpers for API (cold path)."""

from __future__ import annotations

from typing import Any, Optional

from shared.config import Settings, load_settings
from store.db import init_db
from store.queries import Queries


def get_queries(settings: Optional[Settings] = None) -> Queries:
    s = settings or load_settings()
    init_db(s.db_path)
    return Queries(s.db_path)


def _normalize_side_lots(cfg: dict[str, Any]) -> dict[str, Any]:
    """Ensure buy_lot / sell_lot exist; fall back to legacy lot."""
    out = dict(cfg)
    lot = float(out.get("lot") or 0.01)
    if out.get("buy_lot") is None:
        out["buy_lot"] = lot
    if out.get("sell_lot") is None:
        out["sell_lot"] = lot
    out["buy_lot"] = float(out["buy_lot"])
    out["sell_lot"] = float(out["sell_lot"])
    out["lot"] = float(out.get("buy_lot") or lot)
    return out


def load_or_default_settings() -> dict[str, Any]:
    s = load_settings()
    q = get_queries(s)
    stored = q.get_settings()
    if stored:
        stored.pop("_updated_at", None)
        return _normalize_side_lots({**s.to_public_dict(), **stored})
    # seed
    seed = _normalize_side_lots(s.to_public_dict())
    q.save_settings(seed)
    return seed


def save_settings_dict(data: dict[str, Any]) -> str:
    s = load_settings()
    q = get_queries(s)
    # Merge onto currently stored settings (not env defaults) so partial
    # PUTs — e.g. System page only sending off_* — do not wipe strategy.
    base = load_or_default_settings()
    base.pop("_updated_at", None)
    base.update({k: v for k, v in data.items() if not k.startswith("_")})
    return q.save_settings(_normalize_side_lots(base))
