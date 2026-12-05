"""Common pieces for broker feeds: the Feed interface and per-broker token storage."""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta

from ..config import DATA_DIR, IST, Settings
from ..state import MarketState


def _session_file(broker: str):
    return DATA_DIR / f"session_{broker}.json"


def next_6am(now: datetime | None = None) -> datetime:
    """Broker tokens in India expire around 06:00 IST the next morning."""
    now = now or datetime.now(IST)
    t = now.replace(hour=6, minute=0, second=0, microsecond=0)
    return t if now < t else t + timedelta(days=1)


def save_token(broker: str, key_id: str, token: str, expires: datetime | None = None, **extra) -> None:
    _session_file(broker).write_text(json.dumps({
        "key_id": key_id, "access_token": token,
        "expires": (expires or next_6am()).isoformat(), **extra}))


def load_token(broker: str, key_id: str) -> str | None:
    f = _session_file(broker)
    if not f.exists():
        return None
    try:
        d = json.loads(f.read_text())
        if d.get("key_id") != key_id or datetime.fromisoformat(d["expires"]) <= datetime.now(IST):
            return None
        return d["access_token"]
    except (ValueError, KeyError):
        return None


def clear_token(broker: str) -> None:
    _session_file(broker).unlink(missing_ok=True)


class Feed:
    """A market-data source that pushes quotes into a MarketState."""

    name = ""
    label = ""

    def __init__(self, settings: Settings, state: MarketState) -> None:
        self.s = settings
        self.state = state
        self._stop = threading.Event()

    # --- class-level helpers used by the server before a feed exists
    @classmethod
    def missing_config(cls, settings: Settings) -> str | None:
        """Message if required settings are absent, else None."""
        return None

    @classmethod
    def saved_token(cls, settings: Settings) -> str | None:
        return None

    @classmethod
    def login_hint(cls) -> str:
        return ""

    # --- lifecycle
    def start(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        self._stop.set()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()
