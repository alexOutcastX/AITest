"""Signal engine: confluence of S&R Power, volume profile, TPO and prior-day levels
evaluated on closed bars of the Nifty future."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time

from .candles import Candle
from .config import IST
from .indicators.sr_power import atr_series

NO_SIGNAL_BEFORE = time(9, 30)
NO_SIGNAL_AFTER = time(14, 45)


@dataclass
class Level:
    name: str
    price: float
    family: str  # groups related levels so confluence isn't double counted


@dataclass
class Signal:
    ts: datetime
    direction: str  # LONG -> buy CE, SHORT -> buy PE
    setup: str
    score: float
    entry: float
    stop: float
    t1: float
    t2: float
    reasons: list[str] = field(default_factory=list)
    plan: dict | None = None

    @property
    def option_type(self) -> str:
        return "CE" if self.direction == "LONG" else "PE"

    def to_dict(self) -> dict:
        d = self.__dict__.copy()
        d["ts"] = int(self.ts.timestamp())
        d["time"] = self.ts.astimezone(IST).strftime("%H:%M")
        d["option_type"] = self.option_type
        return d


def collect_levels(vp, tpo, prev, cp, own) -> list[Level]:
    lv: list[Level] = []

    def add(name, price, fam):
        if price is not None:
            lv.append(Level(name, float(price), fam))

    if vp:
        add("POC", vp.poc, "vp"); add("VAH", vp.vah, "vp"); add("VAL", vp.val, "vp")
        for h in vp.hvn[:6]:
            add("HVN", h, "node")
    if tpo:
        add("TPO POC", tpo.poc, "tpo"); add("TPO VAH", tpo.vah, "tpo"); add("TPO VAL", tpo.val, "tpo")
        add("IB High", tpo.ib_high, "ib"); add("IB Low", tpo.ib_low, "ib")
    if prev:
        add("PDH", prev.get("high"), "pd"); add("PDL", prev.get("low"), "pd")
        add("pPOC", prev.get("poc"), "pvp"); add("pVAH", prev.get("vah"), "pvp"); add("pVAL", prev.get("val"), "pvp")
    if cp:
        add("CP Support", cp.sup_top, "cp"); add("CP Resistance", cp.res_bot, "cp")
        add("CP Mid", cp.mid, "cpmid")
    if own:
        for z in own.zones:
            add(f"Zone {z.bot:.0f}-{z.top:.0f}", z.top if z.kind == "support" else z.bot, "own")
    return lv


def evaluate(tf: list[Candle], levels: list[Level], cp, own, vp_poc: float | None,
             min_score: float = 55) -> Signal | None:
    """Evaluate the last *closed* bar of ``tf``."""
    if len(tf) < 25:
        return None
    c, p = tf[-1], tf[-2]
    t = c.ts.astimezone(IST).time()
    if t < NO_SIGNAL_BEFORE or t > NO_SIGNAL_AFTER:
        return None
    a = atr_series(tf[-100:], 14)[-1] or 1.0
    avg_vol = sum(x.volume for x in tf[-21:-1]) / 20 or 1.0
    tol = 0.15 * a
    best: Signal | None = None

    for direction in ("LONG", "SHORT"):
        sgn = 1 if direction == "LONG" else -1
        hits: list[Level] = []
        setup = None
        rng = (c.high - c.low) or 1e-9
        pos = (c.close - c.low) / rng  # where the close sits in the bar (0 = low, 1 = high)
        # A. rejection: wick into a cluster of levels (2+ families), close in the far 40% of the bar
        if direction == "LONG" and c.close > c.open and pos >= 0.6:
            hits = [L for L in levels if L.price < c.close and c.low <= L.price + tol]
            setup = "Support rejection"
        elif direction == "SHORT" and c.close < c.open and pos <= 0.4:
            hits = [L for L in levels if L.price > c.close and c.high >= L.price - tol]
            setup = "Resistance rejection"
        if len({L.family for L in hits}) < 2:
            hits = []
        # B. breakout through a structural level with strong volume
        if not hits and c.volume > 1.5 * avg_vol:
            strong = [L for L in levels if L.family not in ("cpmid", "node")]
            if direction == "LONG" and pos >= 0.6:
                hits = [L for L in strong if p.close <= L.price < c.close]
            elif direction == "SHORT" and pos <= 0.4:
                hits = [L for L in strong if p.close >= L.price > c.close]
            setup = "Breakout" if direction == "LONG" else "Breakdown"
        if not hits:
            continue

        fams = {L.family for L in hits}
        score = 25 + 10 * min(3, len(fams) - 1)
        reasons = [f"{setup} at {', '.join(sorted({L.name for L in hits}))}"]
        if c.volume > avg_vol:
            score += 10; reasons.append(f"Volume {c.volume / avg_vol:.1f}x average")
        if vp_poc is not None and (c.close - vp_poc) * sgn > 0:
            score += 10; reasons.append(f"Price {'above' if sgn > 0 else 'below'} session POC {vp_poc:.0f}")
        if cp:
            if (cp.buy_power - cp.sell_power) * sgn > 0:
                score += 10; reasons.append(f"CP power {cp.buy_power} buy / {cp.sell_power} sell")
            if cp.signal and _matches(cp.signal, direction):
                score += 10; reasons.append(f"CP signal: {cp.signal.replace('_', ' ')}")
        if own and own.signal and _matches(own.signal, direction):
            score += 10
            z = own.signal_zone
            reasons.append(f"Own S&R: {own.signal.replace('_', ' ')} ({z.bot:.0f}-{z.top:.0f}, "
                           f"strength {z.strength:.0f})")

        key = min(hits, key=lambda L: abs(L.price - c.close)).price
        if direction == "LONG":
            stop = min(c.low, key) - 0.25 * a if setup.endswith("rejection") else min(c.low, key - 0.3 * a)
        else:
            stop = max(c.high, key) + 0.25 * a if setup.endswith("rejection") else max(c.high, key + 0.3 * a)
        risk = abs(c.close - stop)
        ahead = sorted((L.price for L in levels if (L.price - c.close) * sgn > 0.5 * risk),
                       key=lambda x: abs(x - c.close))
        t1 = ahead[0] if ahead and abs(ahead[0] - c.close) >= risk else c.close + sgn * 1.5 * risk
        t2_c = [x for x in ahead if abs(x - c.close) > abs(t1 - c.close) + 0.5 * risk]
        t2 = t2_c[0] if t2_c else c.close + sgn * 2.5 * risk
        # little room before the next opposing level
        if ahead and abs(ahead[0] - c.close) < 0.8 * risk:
            score -= 15; reasons.append(f"Opposing level close at {ahead[0]:.0f}")

        sig = Signal(c.ts, direction, setup, min(100, score), round(c.close, 2), round(stop, 2),
                     round(t1, 2), round(t2, 2), reasons)
        if sig.score >= min_score and (best is None or sig.score > best.score):
            best = sig
    return best


def _matches(sig: str, direction: str) -> bool:
    return sig in ("support_hold", "breakout_up") if direction == "LONG" else sig in ("resistance_reject", "breakdown")
