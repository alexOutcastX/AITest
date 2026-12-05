"""Volume profile: POC, value area (70%), high/low volume nodes."""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

from ..candles import Candle


def bin_price(price: float, bin_size: float) -> float:
    return round(math.floor(price / bin_size) * bin_size, 2)


@dataclass
class ProfileLevels:
    poc: float | None = None
    vah: float | None = None
    val: float | None = None
    hvn: list[float] = field(default_factory=list)
    lvn: list[float] = field(default_factory=list)
    total: float = 0.0

    def to_dict(self) -> dict:
        return self.__dict__.copy()


class VolumeProfile:
    def __init__(self, bin_size: float = 5.0) -> None:
        self.bin = bin_size
        self.vol: dict[float, float] = defaultdict(float)

    def add(self, price: float, volume: float) -> None:
        if volume > 0:
            self.vol[bin_price(price, self.bin)] += volume

    def add_candle(self, c: Candle) -> None:
        """Spread a candle's volume evenly across the bins it covered."""
        if c.volume <= 0:
            return
        lo, hi = bin_price(c.low, self.bin), bin_price(c.high, self.bin)
        n = int(round((hi - lo) / self.bin)) + 1
        share = c.volume / n
        for i in range(n):
            self.vol[round(lo + i * self.bin, 2)] += share

    @classmethod
    def from_candles(cls, candles: list[Candle], bin_size: float) -> "VolumeProfile":
        vp = cls(bin_size)
        for c in candles:
            vp.add_candle(c)
        return vp

    def rows(self) -> list[tuple[float, float]]:
        """(price, volume) sorted high price to low, gaps filled with zero."""
        if not self.vol:
            return []
        lo, hi = min(self.vol), max(self.vol)
        n = int(round((hi - lo) / self.bin)) + 1
        return [(round(hi - i * self.bin, 2), self.vol.get(round(hi - i * self.bin, 2), 0.0)) for i in range(n)]

    def levels(self, va_pct: float = 0.70) -> ProfileLevels:
        rows = sorted(self.rows(), key=lambda r: r[0])  # ascending price
        if not rows:
            return ProfileLevels()
        prices = [r[0] for r in rows]
        vols = [r[1] for r in rows]
        total = sum(vols)
        return ProfileLevels(*value_area(prices, vols, va_pct), *nodes(prices, vols), total=total)


def value_area(prices: list[float], counts: list[float], va_pct: float = 0.70) -> tuple[float, float, float]:
    """Standard value-area expansion from POC. prices ascending. Returns (poc, vah, val)."""
    total = sum(counts)
    max_c = max(counts)
    candidates = [i for i, c in enumerate(counts) if c == max_c]
    mid = (len(counts) - 1) / 2
    poc_i = min(candidates, key=lambda i: abs(i - mid))
    lo = hi = poc_i
    acc = counts[poc_i]
    while acc < total * va_pct and (lo > 0 or hi < len(counts) - 1):
        up = sum(counts[hi + 1:hi + 3]) if hi < len(counts) - 1 else -1
        dn = sum(counts[max(0, lo - 2):lo]) if lo > 0 else -1
        if up >= dn:
            step = min(2, len(counts) - 1 - hi)
            acc += sum(counts[hi + 1:hi + 1 + step])
            hi += step
        else:
            step = min(2, lo)
            acc += sum(counts[lo - step:lo])
            lo -= step
    return prices[poc_i], prices[hi], prices[lo]


def nodes(prices: list[float], vols: list[float], window: int = 2) -> tuple[list[float], list[float]]:
    """High/low volume nodes = local maxima/minima of a smoothed profile."""
    n = len(vols)
    if n < 5:
        return [], []
    sm = []
    for i in range(n):
        seg = vols[max(0, i - window): i + window + 1]
        sm.append(sum(seg) / len(seg))
    avg = sum(sm) / n
    hvn, lvn = [], []
    for i in range(1, n - 1):
        if sm[i] > sm[i - 1] and sm[i] >= sm[i + 1] and sm[i] > avg * 1.2:
            hvn.append(prices[i])
        elif sm[i] < sm[i - 1] and sm[i] <= sm[i + 1] and sm[i] < avg * 0.6:
            lvn.append(prices[i])
    return hvn, lvn
