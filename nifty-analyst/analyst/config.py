"""Settings loaded from .env (or environment variables)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
IST = ZoneInfo("Asia/Kolkata")

MARKET_OPEN = time(9, 15)
MARKET_CLOSE = time(15, 30)


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


_load_dotenv(ROOT / ".env")


def _f(name: str, default: float) -> float:
    v = os.environ.get(name, "")
    return float(v) if v else default


def _i(name: str, default: int) -> int:
    v = os.environ.get(name, "")
    return int(v) if v else default


@dataclass
class Settings:
    api_key: str = field(default_factory=lambda: os.environ.get("KITE_API_KEY", ""))
    api_secret: str = field(default_factory=lambda: os.environ.get("KITE_API_SECRET", ""))
    # PIN that protects the dashboard when it is reachable from your phone/network.
    access_pin: str = field(default_factory=lambda: os.environ.get("ACCESS_PIN", ""))
    # demo | zerodha | dhan (can be switched in the app). MODE=live is the old name for zerodha.
    broker: str = field(default_factory=lambda: (os.environ.get("BROKER") or
                        ("zerodha" if os.environ.get("MODE", "").lower() == "live" else "demo")).lower())
    dhan_client_id: str = field(default_factory=lambda: os.environ.get("DHAN_CLIENT_ID", ""))
    dhan_api_key: str = field(default_factory=lambda: os.environ.get("DHAN_API_KEY", ""))
    dhan_api_secret: str = field(default_factory=lambda: os.environ.get("DHAN_API_SECRET", ""))
    dhan_access_token: str = field(default_factory=lambda: os.environ.get("DHAN_ACCESS_TOKEN", ""))
    demo_speed: float = field(default_factory=lambda: _f("DEMO_SPEED", 30))

    capital: float = field(default_factory=lambda: _f("CAPITAL", 200000))
    risk_pct: float = field(default_factory=lambda: _f("RISK_PCT", 1.0))

    timeframe_min: int = field(default_factory=lambda: _i("TIMEFRAME_MIN", 5))
    vp_bin: float = field(default_factory=lambda: _f("VP_BIN", 5))
    chain_strikes: int = field(default_factory=lambda: _i("CHAIN_STRIKES", 10))
    strike_step: int = 50
    risk_free_rate: float = field(default_factory=lambda: _f("RISK_FREE_RATE", 0.065))

    cp_length: int = field(default_factory=lambda: _i("CP_LENGTH", 130))
    cp_zone_atr_mult: float = field(default_factory=lambda: _f("CP_ZONE_ATR_MULT", 0.5))
    signal_min_score: float = field(default_factory=lambda: _f("SIGNAL_MIN_SCORE", 70))

    # Assumed holding time used for theta in option projections (minutes).
    hold_minutes: int = 30


settings = Settings()
DATA_DIR.mkdir(exist_ok=True)
