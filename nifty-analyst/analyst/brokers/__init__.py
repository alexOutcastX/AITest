"""Pluggable market-data brokers. Each feed pushes quotes into a MarketState."""
from __future__ import annotations

from ..config import DATA_DIR, settings
from .base import Feed
from .demo import DemoFeed
from .dhan import DhanFeed
from .kite import KiteFeed

BROKERS: dict[str, type[Feed]] = {"demo": DemoFeed, "zerodha": KiteFeed, "dhan": DhanFeed}
_CHOICE = DATA_DIR / "broker.txt"


def current_broker() -> str:
    """Broker picked in the app (saved), else BROKER from .env, else demo."""
    if _CHOICE.exists():
        b = _CHOICE.read_text().strip()
        if b in BROKERS:
            return b
    return settings.broker if settings.broker in BROKERS else "demo"


def save_broker(name: str) -> None:
    if name not in BROKERS:
        raise ValueError(f"unknown broker {name}")
    _CHOICE.write_text(name)
