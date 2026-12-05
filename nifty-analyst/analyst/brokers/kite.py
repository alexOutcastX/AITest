"""Zerodha Kite Connect feed."""
from __future__ import annotations

import logging
import threading
import time as _time
from datetime import datetime, timedelta

from ..candles import Candle
from ..config import IST, Settings
from ..instruments import from_kite_dump
from ..state import MarketState, Quote
from .base import Feed, load_token

log = logging.getLogger("kite")


def _aware(ts) -> datetime | None:
    if ts is None:
        return None
    return ts.replace(tzinfo=IST) if ts.tzinfo is None else ts.astimezone(IST)


class KiteFeed(Feed):
    name, label = "zerodha", "Zerodha"

    @classmethod
    def missing_config(cls, s: Settings) -> str | None:
        return None if s.api_key and s.api_secret else "Set KITE_API_KEY and KITE_API_SECRET in .env"

    @classmethod
    def saved_token(cls, s: Settings) -> str | None:
        return load_token(cls.name, s.api_key)

    @classmethod
    def login_hint(cls) -> str:
        return "Login to Kite"

    def __init__(self, settings: Settings, state: MarketState, access_token: str) -> None:
        super().__init__(settings, state)
        from kiteconnect import KiteConnect
        self.kite = KiteConnect(api_key=settings.api_key)
        self.kite.set_access_token(access_token)
        self.access_token = access_token
        self.ticker = None
        self.subscribed: set[int] = set()

    def stop(self) -> None:
        super().stop()
        if self.ticker:
            try:
                self.ticker.stop_retry()
                self.ticker.close()
            except Exception:
                pass

    def start(self) -> None:
        threading.Thread(target=self._bootstrap, daemon=True).start()

    def _bootstrap(self) -> None:
        st = self.state
        try:
            st.status = "loading instruments"
            u = from_kite_dump(self.kite.instruments("NFO"))
            st.set_universe(u)
            st.status = "loading history"
            to = datetime.now(IST)
            hist = self.kite.historical_data(u.fut.token, to - timedelta(days=8), to, "minute")
            st.load_history([Candle(_aware(h["date"]), h["open"], h["high"], h["low"], h["close"], h["volume"])
                             for h in hist])
            q = self.kite.quote([f"NFO:{u.fut.symbol}", "NSE:NIFTY 50"])
            st.on_ticks([(u.index.token, Quote(ltp=q["NSE:NIFTY 50"]["last_price"],
                                               prev_close=q["NSE:NIFTY 50"]["ohlc"]["close"]))])
            self._connect_ticker()
            threading.Thread(target=self._fetch_prev_oi, daemon=True).start()
            threading.Thread(target=self._recentre_loop, daemon=True).start()
        except Exception as e:  # surface to the UI
            log.exception("bootstrap failed")
            st.status = f"error: {e}"

    def _connect_ticker(self) -> None:
        from kiteconnect import KiteTicker
        kt = KiteTicker(self.s.api_key, self.access_token)
        st = self.state

        def on_ticks(ws, ticks):
            if self.stopped:
                return
            out = []
            for t in ticks:
                depth = t.get("depth") or {}
                b = (depth.get("buy") or [{}])[0].get("price") or None
                a = (depth.get("sell") or [{}])[0].get("price") or None
                out.append((t["instrument_token"], Quote(
                    ltp=t.get("last_price", 0.0), prev_close=(t.get("ohlc") or {}).get("close"),
                    cum_volume=t.get("volume_traded"), oi=t.get("oi"), bid=b, ask=a,
                    ts=_aware(t.get("exchange_timestamp")) or datetime.now(IST))))
            st.on_ticks(out)

        def on_connect(ws, response):
            st.connected, st.status = True, "live"
            self.subscribed = set()
            self._sync_subscriptions(ws)

        def on_close(ws, code, reason):
            st.connected, st.status = False, f"disconnected ({code})"

        def on_error(ws, code, reason):
            st.status = f"ws error {code}: {reason}"

        kt.on_ticks, kt.on_connect, kt.on_close, kt.on_error = on_ticks, on_connect, on_close, on_error
        self.ticker = kt
        kt.connect(threaded=True)

    def _sync_subscriptions(self, ws=None) -> None:
        ws = ws or self.ticker
        want = set(self.state.desired_tokens())
        new = list(want - self.subscribed)
        if new and ws:
            ws.subscribe(new)
            ws.set_mode(ws.MODE_FULL, new)
            self.subscribed |= set(new)

    def _recentre_loop(self) -> None:
        while not self._stop.is_set():
            _time.sleep(5)
            if self.state.connected:
                try:
                    self._sync_subscriptions()
                except Exception:
                    log.exception("resubscribe failed")

    def _fetch_prev_oi(self) -> None:
        """Previous-day closing OI per option (for a true OI change column)."""
        u, st = self.state.universe, self.state
        atm = st.atm()
        if not u or not atm:
            return
        today = datetime.now(IST).date()
        for o in u.window(atm, self.s.chain_strikes + 2):
            try:
                rows = self.kite.historical_data(o.token, today - timedelta(days=7), today, "day", oi=True)
                prev = [r for r in rows if _aware(r["date"]).date() < today]
                if prev:
                    st.prev_oi[o.token] = prev[-1]["oi"]
            except Exception:
                log.warning("prev OI fetch failed for %s", o.symbol)
            _time.sleep(0.4)  # stay under historical API rate limit


