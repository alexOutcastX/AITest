"""Market state: ticks in, everything the dashboard shows out."""
from __future__ import annotations

import csv
import threading
from dataclasses import dataclass
from datetime import datetime

from .candles import Candle, CandleBuilder, resample, session_of
from .config import DATA_DIR, IST, Settings
from .indicators.greeks import greeks, implied_vol
from .indicators.sr_power import cp_channel, own_zones
from .indicators.tpo import build_tpo
from .indicators.volume_profile import VolumeProfile
from .instruments import Universe, years_to_expiry
from .risk import build_plan
from .signals import Signal, collect_levels, evaluate


@dataclass
class Quote:
    ltp: float = 0.0
    prev_close: float | None = None
    cum_volume: float | None = None
    oi: float | None = None
    bid: float | None = None
    ask: float | None = None
    ts: datetime | None = None


class MarketState:
    def __init__(self, settings: Settings, record: bool = False) -> None:
        self.s = settings
        self.record = record
        self.lock = threading.RLock()
        self.universe: Universe | None = None
        self.quotes: dict[int, Quote] = {}
        self.prev_oi: dict[int, float] = {}
        self.first_oi: dict[int, float] = {}
        self.builder = CandleBuilder()
        self.session_day = None
        self.session_vp = VolumeProfile(settings.vp_bin)
        self.prev_levels: dict | None = None
        self.signals: list[Signal] = []
        self._last_eval_bar = None
        self.status = "starting"
        self.connected = False
        self.clock: datetime | None = None  # latest exchange time seen

    # ------------------------------------------------------------------ setup
    def set_universe(self, u: Universe) -> None:
        with self.lock:
            self.universe = u

    def load_history(self, candles_1m: list[Candle]) -> None:
        with self.lock:
            self.builder.load_history(candles_1m)
            if not candles_1m:
                return
            days = sorted({c.ts.astimezone(IST).date() for c in candles_1m})
            self._start_session(days[-1])

    def _start_session(self, day) -> None:
        self.session_day = day
        all_c = self.builder.candles
        prev_days = sorted({c.ts.astimezone(IST).date() for c in all_c if c.ts.astimezone(IST).date() < day})
        if prev_days:
            pc = session_of(all_c, prev_days[-1])
            lv = VolumeProfile.from_candles(pc, self.s.vp_bin).levels()
            self.prev_levels = {"day": str(prev_days[-1]), "high": max(c.high for c in pc),
                                "low": min(c.low for c in pc), "close": pc[-1].close,
                                "poc": lv.poc, "vah": lv.vah, "val": lv.val}
        self.session_vp = VolumeProfile.from_candles(session_of(all_c, day), self.s.vp_bin)

    # ------------------------------------------------------------------ ticks
    def on_ticks(self, ticks: list[tuple[int, Quote]]) -> None:
        with self.lock:
            u = self.universe
            for token, q in ticks:
                old = self.quotes.get(token)
                if q.prev_close is None and old:
                    q.prev_close = old.prev_close
                self.quotes[token] = q
                if q.oi is not None and token not in self.first_oi:
                    self.first_oi[token] = q.oi
                if u and token == u.fut.token:
                    self._on_fut_tick(q)

    def _on_fut_tick(self, q: Quote) -> None:
        ts = q.ts or datetime.now(IST)
        self.clock = ts
        day = ts.astimezone(IST).date()
        if self.session_day != day:
            self.builder._last_cum_vol = None
            self._start_session(day)
            self.signals.clear()
        n_before = len(self.builder.candles)
        dv, new_bar = self.builder.on_tick(ts, q.ltp, q.cum_volume)
        if new_bar and self.record and n_before:
            self._record(self.builder.candles[-2])
        self.session_vp.add(q.ltp, dv)

    def _record(self, c: Candle) -> None:
        d = DATA_DIR / "candles"
        d.mkdir(exist_ok=True)
        path = d / f"NIFTYFUT_{c.ts.astimezone(IST).date()}.csv"
        new = not path.exists()
        with path.open("a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["ts", "open", "high", "low", "close", "volume"])
            w.writerow([c.ts.isoformat(), c.open, c.high, c.low, c.close, int(c.volume)])

    # --------------------------------------------------------------- derived
    def spot(self) -> float | None:
        u = self.universe
        if not u:
            return None
        q = self.quotes.get(u.index.token)
        if q and q.ltp:
            return q.ltp
        f = self.quotes.get(u.fut.token)
        return f.ltp if f else None

    def atm(self) -> float | None:
        sp = self.spot()
        return round(sp / self.s.strike_step) * self.s.strike_step if sp else None

    def desired_tokens(self) -> list[int]:
        u = self.universe
        if not u:
            return []
        toks = [u.index.token, u.fut.token]
        atm = self.atm()
        if atm:
            toks += [o.token for o in u.window(atm, self.s.chain_strikes + 4)]
        return toks

    def option_chain(self) -> tuple[list[dict], dict]:
        u = self.universe
        spot, atm = self.spot(), self.atm()
        if not u or not spot:
            return [], {}
        now = self.clock or datetime.now(IST)
        T = years_to_expiry(u.opt_expiry, now)
        rows = []
        tot = {"CE": 0.0, "PE": 0.0}
        for strike in sorted({o.strike for o in u.window(atm, self.s.chain_strikes)}):
            row = {"strike": strike, "atm": strike == atm}
            for kind in ("CE", "PE"):
                inst = u.option(strike, kind)
                q = self.quotes.get(inst.token) if inst else None
                if not q or not q.ltp:
                    row[kind] = None
                    continue
                mid = (q.bid + q.ask) / 2 if q.bid and q.ask and q.ask - q.bid < 0.05 * q.ltp + 1 else q.ltp
                iv = implied_vol(mid, spot, strike, T, self.s.risk_free_rate, kind)
                g = greeks(spot, strike, T, self.s.risk_free_rate, iv, kind) if iv else None
                base = self.prev_oi.get(inst.token, self.first_oi.get(inst.token))
                oi = q.oi or 0
                tot[kind] += oi
                row[kind] = {
                    "symbol": inst.symbol, "ltp": q.ltp, "bid": q.bid, "ask": q.ask,
                    "chg": round(q.ltp - q.prev_close, 2) if q.prev_close else None,
                    "oi": oi, "oi_chg": (oi - base) if base is not None else None,
                    "volume": q.cum_volume or 0,
                    "iv": g.iv if g else None, "delta": g.delta if g else None,
                    "gamma": g.gamma if g else None, "theta": g.theta if g else None,
                    "vega": g.vega if g else None,
                    "itm": (strike < spot) if kind == "CE" else (strike > spot),
                }
            rows.append(row)
        # max pain over displayed strikes
        pain = []
        for r in rows:
            k = r["strike"]
            loss = sum(((k - x["strike"]) * (x["CE"] or {}).get("oi", 0) if k > x["strike"] else 0) +
                       ((x["strike"] - k) * (x["PE"] or {}).get("oi", 0) if k < x["strike"] else 0) for x in rows)
            pain.append((loss, k))
        meta = {
            "pcr": round(tot["PE"] / tot["CE"], 2) if tot["CE"] else None,
            "max_pain": min(pain)[1] if pain else None,
            "dte": round(T * 365, 2), "expiry": str(u.opt_expiry), "atm": atm,
            "oi_base": "prev day" if self.prev_oi else "first seen today",
        }
        return rows, meta

    def snapshot(self) -> dict:
        with self.lock:
            u = self.universe
            out: dict = {"mode": self.s.mode, "status": self.status, "connected": self.connected,
                         "settings": {"capital": self.s.capital, "risk_pct": self.s.risk_pct,
                                      "timeframe": self.s.timeframe_min}}
            if not u or not self.builder.candles:
                return out
            spot = self.spot()
            fq = self.quotes.get(u.fut.token)
            iq = self.quotes.get(u.index.token)
            fut = fq.ltp if fq else self.builder.candles[-1].close
            chain, meta = self.option_chain()
            tf = resample(self.builder.candles[-(self.s.timeframe_min * 600):], self.s.timeframe_min)
            day = self.session_day
            sess = session_of(self.builder.candles, day)
            vp_lv = self.session_vp.levels()
            tpo = build_tpo(sess, self.s.vp_bin)
            cp = cp_channel(tf, self.s.cp_length, self.s.cp_zone_atr_mult)
            own = own_zones(tf)
            self._maybe_signal(tf, tpo, vp_lv, chain, spot, fut, meta)

            out.update({
                "clock": (self.clock or datetime.now(IST)).astimezone(IST).strftime("%Y-%m-%d %H:%M:%S"),
                "header": {
                    "spot": spot, "spot_chg": round(spot - iq.prev_close, 2) if iq and iq.prev_close else None,
                    "fut": fut, "fut_chg": round(fut - fq.prev_close, 2) if fq and fq.prev_close else None,
                    "fut_symbol": u.fut.symbol, "basis": round(fut - spot, 2) if spot else None,
                    "lot_size": u.lot_size, "oi_fut": fq.oi if fq else None, **meta,
                },
                "chain": chain,
                "candles": [c.to_dict() for c in tf[-160:]],
                "cp": cp.to_dict() if cp else None,
                "own": {"zones": [z.to_dict() for z in own.zones], "signal": own.signal},
                "tpo": _trim_rows(tpo.to_dict(), fut, 45),
                "vp": {"rows": _trim(self.session_vp.rows(), fut, 60), **vp_lv.to_dict()},
                "prev": self.prev_levels,
                "signals": [s.to_dict() for s in reversed(self.signals[-25:])],
            })
            return out

    def _maybe_signal(self, tf, tpo, vp_lv, chain, spot, fut, meta) -> None:
        if len(tf) < 3:
            return
        closed = tf[:-1]
        bar = closed[-1].ts
        if self._last_eval_bar == bar:
            return
        self._last_eval_bar = bar
        cp_c = cp_channel(closed, self.s.cp_length, self.s.cp_zone_atr_mult)
        own_c = own_zones(closed)
        levels = collect_levels(vp_lv, tpo, self.prev_levels, cp_c, own_c)
        sig = evaluate(closed, levels, cp_c, own_c, vp_lv.poc, self.s.signal_min_score)
        if not sig:
            return
        recent = [s for s in self.signals[-2:] if s.direction == sig.direction
                  and (bar - s.ts).total_seconds() < 3 * 60 * self.s.timeframe_min]
        if recent:
            return
        if chain and spot:
            sig.plan = build_plan(sig, chain, spot, fut, self.universe.lot_size, self.s.capital,
                                  self.s.risk_pct, self.s.hold_minutes, meta.get("dte", 1), self.s.strike_step)
        self.signals.append(sig)

    def replan(self) -> None:
        """Recompute position sizes after capital/risk change (same premiums)."""
        with self.lock:
            chain, meta = self.option_chain()
            spot = self.spot()
            for s in self.signals:
                if s.plan and "error" not in s.plan and chain and spot:
                    s.plan = build_plan(s, chain, spot, s.entry, self.universe.lot_size, self.s.capital,
                                        self.s.risk_pct, self.s.hold_minutes, meta.get("dte", 1),
                                        self.s.strike_step) | {"repriced": True}

    def reset_signals(self) -> None:
        with self.lock:
            self.signals.clear()
            self._last_eval_bar = None


def _trim(rows: list[tuple[float, float]], price: float, n: int) -> list[list[float]]:
    if not rows:
        return []
    i = min(range(len(rows)), key=lambda j: abs(rows[j][0] - price))
    return [[p, v] for p, v in rows[max(0, i - n): i + n + 1]]


def _trim_rows(d: dict, price: float, n: int) -> dict:
    rows = d.get("rows") or []
    if rows:
        i = min(range(len(rows)), key=lambda j: abs(rows[j][0] - price))
        d["rows"] = rows[max(0, i - n): i + n + 1]
    return d
