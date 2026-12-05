"""Candle model, tick-to-1m builder and resampling."""
from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timedelta

from .config import IST, MARKET_OPEN


@dataclass
class Candle:
    ts: datetime  # bar start, tz-aware IST
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0

    @property
    def bullish(self) -> bool:
        return self.close > self.open

    @property
    def bearish(self) -> bool:
        return self.close < self.open

    def to_dict(self) -> dict:
        d = asdict(self)
        d["ts"] = int(self.ts.timestamp())
        return d


def floor_minute(ts: datetime, minutes: int = 1) -> datetime:
    """Floor to an N-minute bucket aligned to the 09:15 session open."""
    ts = ts.astimezone(IST)
    session_start = ts.replace(hour=MARKET_OPEN.hour, minute=MARKET_OPEN.minute, second=0, microsecond=0)
    if minutes <= 1:
        return ts.replace(second=0, microsecond=0)
    delta = int((ts - session_start).total_seconds() // 60)
    bucket = (delta // minutes) * minutes
    return session_start + timedelta(minutes=bucket)


class CandleBuilder:
    """Builds 1-minute candles from ticks carrying a cumulative day volume."""

    def __init__(self) -> None:
        self.candles: list[Candle] = []
        self._last_cum_vol: float | None = None

    def load_history(self, candles: list[Candle]) -> None:
        self.candles = sorted(candles, key=lambda c: c.ts)

    def on_tick(self, ts: datetime, price: float, cum_volume: float | None) -> tuple[float, bool]:
        """Add a tick. Returns (volume traded since last tick, whether a new bar opened)."""
        dv = 0.0
        if cum_volume is not None:
            if self._last_cum_vol is not None and cum_volume >= self._last_cum_vol:
                dv = cum_volume - self._last_cum_vol
            self._last_cum_vol = cum_volume
        bucket = floor_minute(ts, 1)
        new_bar = False
        if not self.candles or self.candles[-1].ts < bucket:
            self.candles.append(Candle(bucket, price, price, price, price, dv))
            new_bar = True
        else:
            c = self.candles[-1]
            if bucket < c.ts:  # out-of-order tick, ignore
                return dv, False
            c.high = max(c.high, price)
            c.low = min(c.low, price)
            c.close = price
            c.volume += dv
        return dv, new_bar


def resample(candles: list[Candle], minutes: int) -> list[Candle]:
    if minutes <= 1:
        return [Candle(**{**asdict(c)}) for c in candles]
    out: list[Candle] = []
    for c in candles:
        b = floor_minute(c.ts, minutes)
        if out and out[-1].ts == b:
            o = out[-1]
            o.high = max(o.high, c.high)
            o.low = min(o.low, c.low)
            o.close = c.close
            o.volume += c.volume
        else:
            out.append(Candle(b, c.open, c.high, c.low, c.close, c.volume))
    return out


def atr(candles: list[Candle], length: int) -> float:
    """Wilder ATR of the last bar (uses as many bars as available, min 1)."""
    if not candles:
        return 0.0
    trs = []
    prev_close = candles[0].close
    for c in candles:
        trs.append(max(c.high - c.low, abs(c.high - prev_close), abs(c.low - prev_close)))
        prev_close = c.close
    n = max(1, min(length, len(trs)))
    val = sum(trs[:n]) / n
    for tr in trs[n:]:
        val = (val * (n - 1) + tr) / n
    return val


def session_of(candles: list[Candle], day) -> list[Candle]:
    return [c for c in candles if c.ts.astimezone(IST).date() == day]
