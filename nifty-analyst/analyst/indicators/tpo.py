"""TPO / Market Profile: 30-minute letter periods, TPO POC, value area,
initial balance and single prints."""
from __future__ import annotations

import string
from collections import defaultdict
from dataclasses import dataclass, field

from ..candles import Candle, resample
from .volume_profile import bin_price, value_area

LETTERS = string.ascii_uppercase + string.ascii_lowercase


@dataclass
class TPOProfile:
    rows: list[tuple[float, str]] = field(default_factory=list)  # (price, letters) high -> low
    poc: float | None = None
    vah: float | None = None
    val: float | None = None
    ib_high: float | None = None
    ib_low: float | None = None
    single_prints: list[float] = field(default_factory=list)
    open_price: float | None = None

    def to_dict(self) -> dict:
        d = self.__dict__.copy()
        d["rows"] = [[p, s] for p, s in self.rows]
        return d


def build_tpo(session_1m: list[Candle], bin_size: float = 5.0, period_min: int = 30) -> TPOProfile:
    if not session_1m:
        return TPOProfile()
    periods = resample(session_1m, period_min)
    letters: dict[float, str] = defaultdict(str)
    for idx, p in enumerate(periods):
        ch = LETTERS[idx % len(LETTERS)]
        lo, hi = bin_price(p.low, bin_size), bin_price(p.high, bin_size)
        price = lo
        while price <= hi + 1e-9:
            letters[round(price, 2)] += ch
            price += bin_size
    lo, hi = min(letters), max(letters)
    n = int(round((hi - lo) / bin_size)) + 1
    asc = [round(lo + i * bin_size, 2) for i in range(n)]
    counts = [len(letters.get(p, "")) for p in asc]
    poc, vah, val = value_area(asc, counts)
    ib = periods[:2]
    # single prints: one-letter rows strictly between the session extremes
    singles = [p for p in asc[1:-1] if len(letters.get(p, "")) == 1]
    return TPOProfile(
        rows=[(p, letters.get(p, "")) for p in reversed(asc)],
        poc=poc, vah=vah, val=val,
        ib_high=max(c.high for c in ib), ib_low=min(c.low for c in ib),
        single_prints=singles,
        open_price=session_1m[0].open,
    )
