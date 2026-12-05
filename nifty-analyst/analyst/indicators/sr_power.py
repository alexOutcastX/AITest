"""Support & Resistance Power Channel — two implementations.

1. ``cp_channel``: a reconstruction of "Support and Resistance Power Channel
   [ChartPrime]" built from its published description (the Pine source was
   not available). Described behaviour:
     * resistance zone at the top of the channel, support zone at the bottom,
       over the last ``length`` bars;
     * dotted mid line = average of the channel high and low;
     * Sell Power = count of bearish candles, Buy Power = count of bullish
       candles;
     * signals when price crosses the zones, confirmed with a 2-bar delay.
   Unknown details (zone thickness, exact count window) are assumptions:
   zone thickness = ``zone_atr_mult`` x ATR(200), counts over the whole window.
   Paste the Pine source in and these two choices can be matched exactly.

2. ``own_zones``: my version. Zones come from clustered swing pivots and are
   scored by touches, traded volume and recency. Power is volume-weighted:
   volume of candles that rejected a zone in the zone's direction vs volume
   of candles that pushed through it.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..candles import Candle


def atr_series(candles: list[Candle], length: int) -> list[float]:
    out: list[float] = []
    val = 0.0
    prev_close = candles[0].close if candles else 0.0
    for i, c in enumerate(candles):
        tr = max(c.high - c.low, abs(c.high - prev_close), abs(c.low - prev_close))
        prev_close = c.close
        n = min(length, i + 1)
        val = tr if i == 0 else (val * (n - 1) + tr) / n
        out.append(val)
    return out


# --------------------------------------------------------------------------
# 1. ChartPrime reconstruction
# --------------------------------------------------------------------------
@dataclass
class CPChannel:
    highest: float
    lowest: float
    res_top: float
    res_bot: float
    sup_top: float
    sup_bot: float
    mid: float
    buy_power: int
    sell_power: int
    signal: str | None = None  # support_hold | resistance_reject | breakout_up | breakdown

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def _cp_zone(candles: list[Candle], end: int, length: int, atr_v: float, mult: float) -> CPChannel | None:
    """Channel from the ``length`` bars before index ``end`` (``end`` excluded)."""
    start = max(0, end - length)
    win = candles[start:end]
    if len(win) < 10:
        return None
    hi = max(c.high for c in win)
    lo = min(c.low for c in win)
    w = min(atr_v * mult, (hi - lo) / 4)
    return CPChannel(
        highest=hi, lowest=lo,
        res_top=hi, res_bot=hi - w,
        sup_top=lo + w, sup_bot=lo,
        mid=(hi + lo) / 2,
        buy_power=sum(1 for c in win if c.bullish),
        sell_power=sum(1 for c in win if c.bearish),
    )


def cp_series(candles: list[Candle], length: int = 130, zone_atr_mult: float = 0.5) -> list[CPChannel | None]:
    """Channel + signal for every bar, using only data available at that bar."""
    atrs = atr_series(candles, 200)
    zones: list[CPChannel | None] = [
        _cp_zone(candles, i, length, atrs[i - 1] if i else 0.0, zone_atr_mult) for i in range(len(candles))
    ]
    for i in range(2, len(candles)):
        z, z2 = zones[i], zones[i - 2]
        if z is None or z2 is None:
            continue
        c, c1, c2 = candles[i], candles[i - 1], candles[i - 2]
        if c.close > z.res_top and c1.close <= z.res_top:
            z.signal = "breakout_up"
        elif c.close < z.sup_bot and c1.close >= z.sup_bot:
            z.signal = "breakdown"
        elif c2.low <= z2.sup_top and c1.close > z2.sup_top and c.close > z2.sup_top and c2.close >= z2.sup_bot:
            z.signal = "support_hold"
        elif c2.high >= z2.res_bot and c1.close < z2.res_bot and c.close < z2.res_bot and c2.close <= z2.res_top:
            z.signal = "resistance_reject"
    return zones


def cp_channel(candles: list[Candle], length: int = 130, zone_atr_mult: float = 0.5) -> CPChannel | None:
    """Latest channel, including the current (forming) bar in the window, with
    the most recent signal from the last 3 bars."""
    if len(candles) < 12:
        return None
    tail = candles[-(length + 205):]
    series = cp_series(tail, length, zone_atr_mult)
    atrs = atr_series(tail, 200)
    live = _cp_zone(tail, len(tail), length, atrs[-1], zone_atr_mult)
    if live is None:
        return None
    for z in reversed(series[-3:]):
        if z is not None and z.signal:
            live.signal = z.signal
            break
    return live


# --------------------------------------------------------------------------
# 2. Own version: pivot-cluster zones with strength and volume power
# --------------------------------------------------------------------------
@dataclass
class Zone:
    kind: str  # support | resistance (relative to current price)
    top: float
    bot: float
    touches: int
    strength: float  # 0-100
    buy_power: float = 0.0  # % of reaction volume that defended upward
    sell_power: float = 0.0
    last_touch: int = 0

    @property
    def mid(self) -> float:
        return (self.top + self.bot) / 2

    def to_dict(self) -> dict:
        d = self.__dict__.copy()
        d["mid"] = self.mid
        return d


@dataclass
class OwnResult:
    zones: list[Zone] = field(default_factory=list)
    signal: str | None = None
    signal_zone: Zone | None = None

    def nearest(self, kind: str) -> Zone | None:
        zs = [z for z in self.zones if z.kind == kind]
        if not zs:
            return None
        return max(zs, key=lambda z: z.top) if kind == "support" else min(zs, key=lambda z: z.bot)


def _pivots(candles: list[Candle], left: int, right: int) -> list[tuple[int, float, str]]:
    piv = []
    for i in range(left, len(candles) - right):
        h, l = candles[i].high, candles[i].low
        seg = candles[i - left:i + right + 1]
        if h == max(c.high for c in seg):
            piv.append((i, h, "H"))
        if l == min(c.low for c in seg):
            piv.append((i, l, "L"))
    return piv


def own_zones(candles: list[Candle], lookback: int = 300, pivot_len: int = 4,
              max_zones: int = 6) -> OwnResult:
    """Zones from data up to and including the last bar."""
    win = candles[-lookback:]
    if len(win) < 3 * pivot_len + 5:
        return OwnResult()
    a = atr_series(win, 14)[-1] or 1.0
    piv = sorted(_pivots(win, pivot_len, pivot_len), key=lambda p: p[1])
    # cluster pivot prices within 0.35 ATR
    clusters: list[list[tuple[int, float, str]]] = []
    for p in piv:
        if clusters and p[1] - clusters[-1][-1][1] <= 0.35 * a and p[1] - clusters[-1][0][1] <= 0.8 * a:
            clusters[-1].append(p)
        else:
            clusters.append([p])
    avg_vol = (sum(c.volume for c in win) / len(win)) or 1.0
    price = win[-1].close
    n = len(win)
    raw: list[tuple[float, Zone]] = []
    for cl in clusters:
        top = max(p[1] for p in cl) + 0.1 * a
        bot = min(p[1] for p in cl) - 0.1 * a
        touched = [i for i, c in enumerate(win) if c.low <= top and c.high >= bot]
        if len(cl) < 2 and len(touched) < 3:
            continue
        defend_up = defend_dn = 0.0
        for i in touched:
            c = win[i]
            if c.close > top or (c.low < top and c.close > c.open and c.close > (top + bot) / 2):
                defend_up += c.volume or 1
            if c.close < bot or (c.high > bot and c.close < c.open and c.close < (top + bot) / 2):
                defend_dn += c.volume or 1
        vol_in = sum(win[i].volume for i in touched) / (avg_vol * max(1, len(touched)))
        last = max(p[0] for p in cl)
        score = 12 * min(len(cl), 5) + 3 * min(len(touched), 10) + 10 * min(vol_in, 2) + 20 * last / n
        tot = defend_up + defend_dn or 1.0
        kind = "support" if (top + bot) / 2 < price else "resistance"
        raw.append((score, Zone(kind, round(top, 2), round(bot, 2), len(cl), 0.0,
                                round(100 * defend_up / tot, 1), round(100 * defend_dn / tot, 1), last)))
    if not raw:
        return OwnResult()
    best_raw = max(r[0] for r in raw)
    zones: list[Zone] = []
    for sc, z in raw:
        z.strength = round(100 * sc / best_raw, 1)
        zones.append(z)
    # keep the strongest zones, prefer ones near price
    zones.sort(key=lambda z: z.strength - 10 * abs(z.mid - price) / (a * 10), reverse=True)
    zones = sorted(zones[:max_zones], key=lambda z: z.mid, reverse=True)
    res = OwnResult(zones=zones)
    _own_signal(win, res, avg_vol)
    return res


def _own_signal(win: list[Candle], res: OwnResult, avg_vol: float) -> None:
    c, p = win[-1], win[-2]
    for z in res.zones:
        rng = (c.high - c.low) or 1e-9
        if c.low <= z.top and c.close > z.top and c.close > c.open and (c.close - c.low) / rng > 0.55 \
                and p.close >= z.bot:
            res.signal, res.signal_zone = "support_hold", z
        elif c.high >= z.bot and c.close < z.bot and c.close < c.open and (c.high - c.close) / rng > 0.55 \
                and p.close <= z.top:
            res.signal, res.signal_zone = "resistance_reject", z
        elif p.close <= z.top < c.close and p.close >= z.bot - (z.top - z.bot) and c.volume > 1.3 * avg_vol:
            res.signal, res.signal_zone = "breakout_up", z
        elif p.close >= z.bot > c.close and p.close <= z.top + (z.top - z.bot) and c.volume > 1.3 * avg_vol:
            res.signal, res.signal_zone = "breakdown", z
        if res.signal:
            return
