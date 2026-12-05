"""Accuracy test for the S&R Power Channel versions and the full signal engine.

    python -m analyst.backtest --source kite --days 45      # needs today's Kite login
    python -m analyst.backtest --source dhan --days 30      # needs today's Dhan login
    python -m analyst.backtest --source csv                 # candles recorded by the app (data/candles)
    python -m analyst.backtest --source demo                # synthetic data, smoke test only

Zone test: every time price comes into a zone from outside, did it react
(move 1 x ATR away in the reversal direction) before it broke (closed
0.25 x ATR through the far side)? Measured within ``--horizon`` bars.
Compared against a naive baseline of round-number zones (every 100 points).

Signal test: each signal is traded on the future with entry = signal close,
stop = 1 ATR, target = 1.5 ATR (indicator signals) or the engine's own
stop/target, exiting at the horizon if neither is hit. Result in R multiples.
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from .candles import Candle, resample
from .config import DATA_DIR, IST, settings
from .indicators.sr_power import atr_series, cp_series, own_zones
from .indicators.tpo import build_tpo
from .indicators.volume_profile import VolumeProfile
from .signals import collect_levels, evaluate


# ------------------------------------------------------------------ data
def load_csv_dir(path: Path) -> list[Candle]:
    out: list[Candle] = []
    for f in sorted(path.glob("*.csv")):
        with f.open() as fh:
            for r in csv.DictReader(fh):
                ts = datetime.fromisoformat(r["ts"])
                ts = ts.replace(tzinfo=IST) if ts.tzinfo is None else ts
                out.append(Candle(ts, float(r["open"]), float(r["high"]), float(r["low"]),
                                  float(r["close"]), float(r.get("volume") or 0)))
    return sorted(out, key=lambda c: c.ts)


def load_kite(days: int) -> list[Candle]:
    from kiteconnect import KiteConnect
    from .brokers.kite import KiteFeed, _aware
    from .instruments import from_kite_dump
    tok = KiteFeed.saved_token(settings)
    if not tok:
        raise SystemExit("No valid Kite session today. Pick Zerodha in the app and log in first.")
    kite = KiteConnect(api_key=settings.api_key)
    kite.set_access_token(tok)
    u = from_kite_dump(kite.instruments("NFO"))
    end = datetime.now(IST)
    start = end - timedelta(days=days)
    out: list[Candle] = []
    while start < end:  # minute data is served in chunks of up to 60 days
        chunk_end = min(end, start + timedelta(days=55))
        for h in kite.historical_data(u.fut.token, start, chunk_end, "minute"):
            out.append(Candle(_aware(h["date"]), h["open"], h["high"], h["low"], h["close"], h["volume"]))
        start = chunk_end
    print(f"Loaded {len(out)} 1-minute bars of {u.fut.symbol}")
    return out


def load_dhan(days: int) -> list[Candle]:
    from .brokers.dhan import DhanFeed, load_nifty_master, universe_from_master
    from .state import MarketState
    tok = DhanFeed.saved_token(settings)
    if not tok:
        raise SystemExit("No valid Dhan session. Pick Dhan in the app and log in first.")
    u = universe_from_master(load_nifty_master())
    out = DhanFeed(settings, MarketState(settings), tok)._history(u.fut.token, days)
    print(f"Loaded {len(out)} 1-minute bars of {u.fut.symbol}")
    return out


def load_demo(days: int) -> list[Candle]:
    from .brokers.demo import DemoFeed
    from .state import MarketState
    f = DemoFeed(settings, MarketState(settings), seed=11)
    return f._history(days)


# ------------------------------------------------------------------ stats
@dataclass
class ZoneStats:
    name: str
    held: int = 0
    broke: int = 0
    open_: int = 0
    bars_to_resolve: list[int] = field(default_factory=list)

    def add(self, outcome: str | None, bars: int) -> None:
        if outcome == "held":
            self.held += 1
        elif outcome == "broke":
            self.broke += 1
        else:
            self.open_ += 1
        if outcome:
            self.bars_to_resolve.append(bars)

    @property
    def tests(self) -> int:
        return self.held + self.broke + self.open_

    @property
    def hold_rate(self) -> float:
        d = self.held + self.broke
        return 100 * self.held / d if d else 0.0


@dataclass
class TradeStats:
    name: str
    rs: list[float] = field(default_factory=list)

    @property
    def n(self) -> int:
        return len(self.rs)

    @property
    def win_rate(self) -> float:
        return 100 * sum(1 for r in self.rs if r > 0) / self.n if self.n else 0.0

    @property
    def expectancy(self) -> float:
        return sum(self.rs) / self.n if self.n else 0.0


def zone_outcome(tf: list[Candle], i: int, top: float, bot: float, side: str, a: float,
                 horizon: int) -> tuple[str | None, int]:
    for j in range(i + 1, min(len(tf), i + horizon + 1)):
        c = tf[j]
        if side == "support":
            if c.close < bot - 0.25 * a:
                return "broke", j - i
            if c.high >= top + a:
                return "held", j - i
        else:
            if c.close > top + 0.25 * a:
                return "broke", j - i
            if c.low <= bot - a:
                return "held", j - i
    return None, horizon


def trade_r(tf: list[Candle], i: int, direction: str, entry: float, stop: float, target: float,
            horizon: int) -> float:
    risk = abs(entry - stop) or 1e-9
    sgn = 1 if direction == "LONG" else -1
    for j in range(i + 1, min(len(tf), i + horizon + 1)):
        c = tf[j]
        hit_stop = c.low <= stop if sgn > 0 else c.high >= stop
        hit_tgt = c.high >= target if sgn > 0 else c.low <= target
        if hit_stop:  # assume the worst when both are hit in one bar
            return -1.0
        if hit_tgt:
            return abs(target - entry) / risk
    last = tf[min(len(tf) - 1, i + horizon)].close
    return sgn * (last - entry) / risk


def touches(prev: Candle, c: Candle, top: float, bot: float) -> str | None:
    if prev.close > top and c.low <= top:
        return "support"
    if prev.close < bot and c.high >= bot:
        return "resistance"
    return None


DIR = {"support_hold": "LONG", "breakout_up": "LONG", "resistance_reject": "SHORT", "breakdown": "SHORT"}


# ------------------------------------------------------------------ run
def run(candles_1m: list[Candle], tf_min: int, horizon: int) -> str:
    tf = resample(candles_1m, tf_min)
    atrs = atr_series(tf, 14)
    warm = max(settings.cp_length, 60)
    cp = cp_series(tf, settings.cp_length, settings.cp_zone_atr_mult)
    z_cp, z_own, z_base = ZoneStats("ChartPrime copy"), ZoneStats("Own version"), ZoneStats("Round-number baseline")
    t_cp, t_own, t_eng = TradeStats("ChartPrime copy signals"), TradeStats("Own version signals"), \
        TradeStats("Full signal engine")

    # per-day 1m candles for VP/TPO in the engine test
    by_day: dict = {}
    for c in candles_1m:
        by_day.setdefault(c.ts.astimezone(IST).date(), []).append(c)
    days = sorted(by_day)
    prev_levels: dict = {}
    for k in range(1, len(days)):
        pc = by_day[days[k - 1]]
        lv = VolumeProfile.from_candles(pc, settings.vp_bin).levels()
        prev_levels[days[k]] = {"high": max(c.high for c in pc), "low": min(c.low for c in pc),
                                "poc": lv.poc, "vah": lv.vah, "val": lv.val}

    last_sig: dict[str, int] = {}
    for i in range(warm, len(tf)):
        c, p, a = tf[i], tf[i - 1], atrs[i - 1] or 1.0
        # --- ChartPrime copy zones (computed from bars before i)
        z = cp[i]
        if z:
            for top, bot in ((z.sup_top, z.sup_bot), (z.res_top, z.res_bot)):
                side = touches(p, c, top, bot)
                if side:
                    z_cp.add(*zone_outcome(tf, i, top, bot, side, a, horizon))
            if z.signal:
                d = DIR[z.signal]
                sgn = 1 if d == "LONG" else -1
                t_cp.rs.append(trade_r(tf, i, d, c.close, c.close - sgn * a, c.close + sgn * 1.5 * a, horizon))
        # --- own zones (from bars before i), own signal on bar i
        own_prev = own_zones(tf[max(0, i - 300):i])
        for oz in own_prev.zones:
            side = touches(p, c, oz.top, oz.bot)
            if side:
                z_own.add(*zone_outcome(tf, i, oz.top, oz.bot, side, a, horizon))
        own_now = own_zones(tf[max(0, i - 299):i + 1])
        if own_now.signal:
            d = DIR[own_now.signal]
            sgn = 1 if d == "LONG" else -1
            t_own.rs.append(trade_r(tf, i, d, c.close, c.close - sgn * a, c.close + sgn * 1.5 * a, horizon))
        # --- baseline: round 100s with a zone the same width as CP's
        w = (z.res_top - z.res_bot) if z else 0.5 * a
        lvl = round(c.close / 100) * 100
        for L in (lvl - 100, lvl, lvl + 100):
            side = touches(p, c, L + w / 2, L - w / 2)
            if side:
                z_base.add(*zone_outcome(tf, i, L + w / 2, L - w / 2, side, a, horizon))
        # --- full engine on the closed bar i
        day = c.ts.astimezone(IST).date()
        bar_end = c.ts + timedelta(minutes=tf_min)
        sess = [x for x in by_day[day] if x.ts < bar_end]
        vp_lv = VolumeProfile.from_candles(sess, settings.vp_bin).levels()
        tpo = build_tpo(sess, settings.vp_bin)
        hist = tf[max(0, i - 300):i + 1]
        cp_now = z
        levels = collect_levels(vp_lv, tpo, prev_levels.get(day), cp_now, own_now)
        sig = evaluate(hist, levels, cp_now, own_now, vp_lv.poc, settings.signal_min_score)
        if sig and not (last_sig.get(sig.direction, -99) > i - 3):
            last_sig[sig.direction] = i
            t_eng.rs.append(trade_r(tf, i, sig.direction, sig.entry, sig.stop, sig.t1, horizon))

    lines = [f"# S&R accuracy report", "",
             f"Data: {tf[0].ts:%Y-%m-%d} to {tf[-1].ts:%Y-%m-%d}, {len(days)} sessions, {len(tf)} bars of {tf_min}m. "
             f"Horizon {horizon} bars.", "",
             "## Zone reaction test", "",
             "| Version | Zone tests | Held | Broke | Unresolved | Hold rate | Median bars |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for zs in (z_cp, z_own, z_base):
        med = sorted(zs.bars_to_resolve)[len(zs.bars_to_resolve) // 2] if zs.bars_to_resolve else 0
        lines.append(f"| {zs.name} | {zs.tests} | {zs.held} | {zs.broke} | {zs.open_} | {zs.hold_rate:.1f}% | {med} |")
    lines += ["", "A version only adds value if its hold rate is clearly above the round-number baseline.", "",
              "## Signal test (on the future, in R)", "",
              "| Signals | Trades | Win rate | Expectancy (R) | Total R |", "|---|---:|---:|---:|---:|"]
    for ts in (t_cp, t_own, t_eng):
        lines.append(f"| {ts.name} | {ts.n} | {ts.win_rate:.1f}% | {ts.expectancy:+.2f} | {sum(ts.rs):+.1f} |")
    lines += ["", "Indicator signals use stop 1 ATR / target 1.5 ATR. The engine uses its own stop and target 1. "
              "Costs and option-premium effects (theta, IV) are not included."]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", choices=["kite", "dhan", "csv", "demo"], default="csv")
    ap.add_argument("--path", default=str(DATA_DIR / "candles"))
    ap.add_argument("--days", type=int, default=45)
    ap.add_argument("--tf", type=int, default=settings.timeframe_min)
    ap.add_argument("--horizon", type=int, default=12)
    a = ap.parse_args()
    if a.source == "kite":
        candles = load_kite(a.days)
    elif a.source == "dhan":
        candles = load_dhan(a.days)
    elif a.source == "csv":
        candles = load_csv_dir(Path(a.path))
    else:
        candles = load_demo(a.days)
    if len(candles) < 2000:
        raise SystemExit(f"Only {len(candles)} 1-minute bars; need at least ~6 sessions.")
    report = run(candles, a.tf, a.horizon)
    out = DATA_DIR / "accuracy_report.md"
    out.write_text(report)
    print(report)
    print(f"\nSaved to {out}")


if __name__ == "__main__":
    main()
