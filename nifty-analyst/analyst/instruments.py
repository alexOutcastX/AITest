"""Instrument resolution: current NIFTY future, nearest weekly option expiry, strikes."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .config import IST

NIFTY_INDEX_TOKEN = 256265  # NSE:NIFTY 50


@dataclass
class Instrument:
    token: int
    symbol: str
    kind: str  # FUT | CE | PE | IDX
    expiry: date | None = None
    strike: float = 0.0
    lot_size: int = 1


@dataclass
class Universe:
    index: Instrument
    fut: Instrument
    options: list[Instrument]  # all strikes of the nearest expiry
    opt_expiry: date

    @property
    def lot_size(self) -> int:
        return self.fut.lot_size

    def strikes(self) -> list[float]:
        return sorted({o.strike for o in self.options})

    def option(self, strike: float, kind: str) -> Instrument | None:
        for o in self.options:
            if o.strike == strike and o.kind == kind:
                return o
        return None

    def window(self, atm: float, n: int) -> list[Instrument]:
        """Options for ATM +/- n strikes."""
        ks = self.strikes()
        if not ks:
            return []
        i = min(range(len(ks)), key=lambda j: abs(ks[j] - atm))
        sel = set(ks[max(0, i - n): i + n + 1])
        return [o for o in self.options if o.strike in sel]


def from_kite_dump(rows: list[dict], today: date | None = None) -> Universe:
    """Build the universe from ``kite.instruments("NFO")``."""
    today = today or datetime.now(IST).date()
    nifty = [r for r in rows if r.get("name") == "NIFTY"]
    futs = sorted((r for r in nifty if r["instrument_type"] == "FUT" and r["expiry"] >= today),
                  key=lambda r: r["expiry"])
    if not futs:
        raise RuntimeError("No NIFTY futures found in the instruments dump")
    f = futs[0]
    fut = Instrument(f["instrument_token"], f["tradingsymbol"], "FUT", f["expiry"], 0, int(f["lot_size"]))
    opts = [r for r in nifty if r["instrument_type"] in ("CE", "PE") and r["expiry"] >= today]
    exp = min(r["expiry"] for r in opts)
    options = [Instrument(r["instrument_token"], r["tradingsymbol"], r["instrument_type"], r["expiry"],
                          float(r["strike"]), int(r["lot_size"])) for r in opts if r["expiry"] == exp]
    index = Instrument(NIFTY_INDEX_TOKEN, "NIFTY 50", "IDX")
    return Universe(index, fut, options, exp)


def expiry_dt(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, 15, 30, tzinfo=IST)


def years_to_expiry(d: date, now: datetime) -> float:
    secs = (expiry_dt(d) - now).total_seconds()
    return max(secs, 60) / (365 * 24 * 3600)


def next_weekday(d: date, weekday: int) -> date:
    return d + timedelta(days=(weekday - d.weekday()) % 7)


def last_weekday_of_month(d: date, weekday: int) -> date:
    nxt = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    last = nxt - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)
