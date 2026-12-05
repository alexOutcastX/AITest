"""Synthetic demo market: no account needed."""
from __future__ import annotations

import math
import random
import threading
import time as _time
from datetime import date, datetime, timedelta

from ..candles import Candle
from ..config import IST, Settings
from ..indicators.greeks import bs_price
from ..instruments import (Instrument, Universe, last_weekday_of_month, next_weekday,
                           years_to_expiry, NIFTY_INDEX_TOKEN)
from ..state import MarketState, Quote
from .base import Feed

class DemoFeed(Feed):
    """Synthetic Nifty market so the app can be explored without API keys.
    Time runs ``demo_speed`` x faster than real time, from 09:15 of the last weekday."""

    name, label = "demo", "Demo"

    def __init__(self, settings: Settings, state: MarketState, seed: int = 7) -> None:
        super().__init__(settings, state)
        self.rng = random.Random(seed)
        d = datetime.now(IST).date()
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        self.day = d
        self.clock = datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST)
        self.price = 24350.0
        self.anchor = self.price
        self.drift = 0.0
        self.cum_vol = 0.0
        self.oi: dict[int, float] = {}
        self.prev_close: dict[int, float] = {}

    def _universe(self, d: date) -> Universe:
        fut_exp = last_weekday_of_month(d, 1)
        if fut_exp < d:
            fut_exp = last_weekday_of_month(fut_exp + timedelta(days=7), 1)
        opt_exp = next_weekday(d, 1)
        lot = 65
        fut = Instrument(1, f"NIFTY{fut_exp:%y%b}FUT".upper(), "FUT", fut_exp, 0, lot)
        opts, tok = [], 1000
        for k in range(22000, 27001, 50):
            for kind in ("CE", "PE"):
                opts.append(Instrument(tok, f"NIFTY{opt_exp:%y%m%d}{k}{kind}", kind, opt_exp, float(k), lot))
                tok += 1
        return Universe(Instrument(NIFTY_INDEX_TOKEN, "NIFTY 50", "IDX"), fut, opts, opt_exp)

    def _step(self, dt_sec: float) -> float:
        """Advance the futures price by ``dt_sec`` seconds; returns volume traded."""
        r = self.rng
        if r.random() < dt_sec / 1500:  # regime change roughly every 25 min
            self.drift = r.choice([-1, 0, 0, 1]) * r.uniform(0.6, 1.6)
        if r.random() < dt_sec / 3600:
            self.anchor = self.price
        sigma = 0.0085 * self.price / math.sqrt(22500)  # ~0.85% daily
        mr = (self.anchor - self.price) * 0.0007 * dt_sec
        self.price += self.drift * 0.012 * dt_sec + mr + sigma * math.sqrt(dt_sec) * r.gauss(0, 1)
        return max(0.0, r.gauss(1, 0.6)) * 900 * dt_sec

    def _history(self, days: int = 3) -> list[Candle]:
        out: list[Candle] = []
        d = self.day
        sessions = []
        while len(sessions) < days:
            d -= timedelta(days=1)
            if d.weekday() < 5:
                sessions.append(d)
        start_price = self.price
        self.price = start_price - self.rng.uniform(-150, 150)
        for sd in reversed(sessions):
            t = datetime(sd.year, sd.month, sd.day, 9, 15, tzinfo=IST)
            for _ in range(375):
                o = h = l = self.price
                v = 0.0
                for _ in range(12):
                    v += self._step(5)
                    h, l = max(h, self.price), min(l, self.price)
                out.append(Candle(t, o, h, l, self.price, v))
                t += timedelta(minutes=1)
        return out

    def start(self) -> None:
        st = self.state
        u = self._universe(self.day)
        st.set_universe(u)
        st.load_history(self._history())
        self.prev_close[u.fut.token] = self.price
        self.prev_close[u.index.token] = self.price - self._basis(u)
        st.connected, st.status = True, f"demo x{self.s.demo_speed:g}"
        threading.Thread(target=self._run, daemon=True).start()

    def _basis(self, u: Universe) -> float:
        return 0.065 * self.price * years_to_expiry(u.fut.expiry, self.clock)

    def _run(self) -> None:
        real_dt = 0.25
        while not self.stopped:
            _time.sleep(real_dt)
            sim_dt = real_dt * self.s.demo_speed
            self.clock += timedelta(seconds=sim_dt)
            if self.clock.time() >= datetime.strptime("15:30", "%H:%M").time():
                self._next_day()
                continue
            self.cum_vol += self._step(sim_dt)
            self._emit()

    def _next_day(self) -> None:
        d = self.day + timedelta(days=1)
        while d.weekday() >= 5:
            d += timedelta(days=1)
        self.day, self.cum_vol = d, 0.0
        self.clock = datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST)
        u = self._universe(d)
        self.state.set_universe(u)
        self.prev_close = {u.fut.token: self.price, u.index.token: self.price - self._basis(u)}
        self.oi.clear()

    def _emit(self) -> None:
        u, r = self.state.universe, self.rng
        basis = self._basis(u)
        spot = self.price - basis
        fut_tok, idx_tok = u.fut.token, u.index.token
        ticks = [
            (fut_tok, Quote(round(self.price, 1), self.prev_close.get(fut_tok), self.cum_vol,
                            self.oi.setdefault(fut_tok, 1.2e7), round(self.price - 0.5, 1),
                            round(self.price + 0.5, 1), self.clock)),
            (idx_tok, Quote(round(spot, 2), self.prev_close.get(idx_tok), ts=self.clock)),
        ]
        T = years_to_expiry(u.opt_expiry, self.clock)
        atm = round(spot / 50) * 50
        for o in u.window(atm, self.s.chain_strikes + 4):
            m = (o.strike - spot) / spot
            iv = 0.115 + 0.9 * m * m + (0.02 if o.kind == "PE" and m < 0 else 0) + 0.004 * r.gauss(0, 1)
            p = max(0.05, bs_price(spot, o.strike, T, 0.065, max(0.05, iv), o.kind))
            tick = 0.05
            p = round(round(p / tick) * tick, 2)
            spread = max(0.05, round(p * 0.002 / tick) * tick)
            dist = abs(o.strike - atm) / 50
            base_oi = 6e6 * math.exp(-dist / 6) * (1.3 if (o.kind == "PE") == (o.strike < spot) else 0.8)
            oi = self.oi.setdefault(o.token, base_oi)
            self.oi[o.token] = max(0, oi * (1 + r.gauss(0.0002, 0.002)))
            if o.token not in self.prev_close:
                self.prev_close[o.token] = p * r.uniform(0.85, 1.15)
                self.state.prev_oi[o.token] = base_oi * r.uniform(0.8, 1.1)
            ticks.append((o.token, Quote(p, self.prev_close[o.token], self.cum_vol * math.exp(-dist / 4) * 3,
                                         round(self.oi[o.token] / 65) * 65, max(0.05, p - spread),
                                         p + spread, self.clock)))
        self.state.on_ticks(ticks)
