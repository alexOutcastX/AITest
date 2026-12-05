"""Dhan (DhanHQ v2) feed.

Packet layouts, endpoints and auth flows follow Dhan's official Python SDK
(dhanhq 2.3): little-endian binary packets on wss://api-feed.dhan.co.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import struct
import threading
import time as _time
from datetime import date, datetime, timedelta, timezone

import httpx

from ..candles import Candle
from ..config import DATA_DIR, IST, MARKET_CLOSE, MARKET_OPEN, Settings
from ..instruments import NIFTY_INDEX_TOKEN, Instrument, Universe
from ..state import MarketState, Quote
from .base import Feed, load_token

log = logging.getLogger("dhan")

API = "https://api.dhan.co/v2"
AUTH = "https://auth.dhan.co"
FEED_WSS = "wss://api-feed.dhan.co"
SCRIP_MASTER = "https://images.dhan.co/api-data/api-scrip-master.csv"
NIFTY_INDEX_ID = 13  # NSE "NIFTY" in segment IDX_I

SEG_NAME = {0: "IDX_I", 1: "NSE_EQ", 2: "NSE_FNO"}
REQ_TICKER, REQ_QUOTE, REQ_FULL = 15, 17, 21
DISCONNECT_REASONS = {805: "too many websocket connections", 806: "Data API subscription required",
                      807: "access token expired", 808: "invalid client ID", 809: "authentication failed"}


# ------------------------------------------------------------------ helpers
def dhan_time(epoch: int) -> datetime:
    """Dhan timestamps are sometimes true UTC epochs and sometimes IST wall-clock
    time encoded as if it were UTC. Pick the reading that falls in market hours."""
    as_utc = datetime.fromtimestamp(epoch, timezone.utc).astimezone(IST)
    as_ist = datetime.fromtimestamp(epoch, timezone.utc).replace(tzinfo=IST)

    def in_session(t: datetime) -> bool:
        return MARKET_OPEN <= t.time() <= MARKET_CLOSE

    if in_session(as_utc) and not in_session(as_ist):
        return as_utc
    if in_session(as_ist) and not in_session(as_utc):
        return as_ist
    now = datetime.now(IST)
    return min((as_utc, as_ist), key=lambda t: abs((t - now).total_seconds()))


def parse_packets(buf: bytes) -> list[dict]:
    """Decode one websocket message (may hold one or more packets)."""
    out = []
    i = 0
    while i + 8 <= len(buf):
        code, length, seg, sid = struct.unpack_from("<BHBI", buf, i)
        pkt = buf[i:i + length] if 8 <= length <= len(buf) - i else buf[i:]
        d = {"code": code, "seg": seg, "sid": sid}
        try:
            if code == 2:  # ticker
                d["ltp"], d["ltt"] = struct.unpack_from("<fI", pkt, 8)
            elif code == 4:  # quote
                (d["ltp"], _, d["ltt"], _, d["volume"], _, _, d["open"], d["day_close"], d["high"],
                 d["low"]) = struct.unpack_from("<fHIfIIIffff", pkt, 8)
            elif code == 5:  # OI
                (d["oi"],) = struct.unpack_from("<I", pkt, 8)
            elif code == 6:  # previous close + previous OI
                d["prev_close"], d["prev_oi"] = struct.unpack_from("<fI", pkt, 8)
            elif code == 8:  # full
                (d["ltp"], _, d["ltt"], _, d["volume"], _, _, d["oi"], _, _, d["open"], d["day_close"],
                 d["high"], d["low"]) = struct.unpack_from("<fHIfIIIIIIffff", pkt, 8)
                bq, aq, _, _, bp, ap = struct.unpack_from("<IIHHff", pkt, 62)
                d["bid"], d["ask"] = (bp or None), (ap or None)
            elif code == 50:  # server disconnect
                (d["reason"],) = struct.unpack_from("<H", pkt, 8)
        except struct.error:
            break
        out.append(d)
        if not (8 <= length <= len(buf) - i):
            break
        i += length
    return out


def load_nifty_master(today: date | None = None) -> list[dict]:
    """NIFTY rows of Dhan's scrip master, cached per day (the full file is ~28 MB)."""
    today = today or datetime.now(IST).date()
    cache = DATA_DIR / f"dhan_nifty_{today}.csv"
    if not cache.exists():
        for old in DATA_DIR.glob("dhan_nifty_*.csv"):
            old.unlink()
        rows = []
        with httpx.stream("GET", SCRIP_MASTER, timeout=120) as r:
            r.raise_for_status()
            lines = (ln for ln in r.iter_lines())
            reader = csv.DictReader(lines)
            for row in reader:
                if row["SEM_EXM_EXCH_ID"] == "NSE" and row["SEM_TRADING_SYMBOL"].split("-")[0] == "NIFTY":
                    rows.append(row)
        if not rows:
            raise RuntimeError("No NIFTY rows in Dhan scrip master")
        with cache.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    with cache.open() as f:
        return list(csv.DictReader(f))


def universe_from_master(rows: list[dict], today: date | None = None) -> Universe:
    today = today or datetime.now(IST).date()

    def exp(r) -> date:
        return date.fromisoformat(r["SEM_EXPIRY_DATE"][:10])

    futs = sorted((r for r in rows if r["SEM_INSTRUMENT_NAME"] == "FUTIDX" and exp(r) >= today), key=exp)
    if not futs:
        raise RuntimeError("No NIFTY future found in Dhan scrip master")
    f = futs[0]
    lot = int(float(f["SEM_LOT_UNITS"]))
    fut = Instrument(int(f["SEM_SMST_SECURITY_ID"]), f["SEM_TRADING_SYMBOL"], "FUT", exp(f), 0, lot)
    opts = [r for r in rows if r["SEM_INSTRUMENT_NAME"] == "OPTIDX" and exp(r) >= today]
    e = min(exp(r) for r in opts)
    options = [Instrument(int(r["SEM_SMST_SECURITY_ID"]), r["SEM_CUSTOM_SYMBOL"] or r["SEM_TRADING_SYMBOL"],
                          r["SEM_OPTION_TYPE"], e, float(r["SEM_STRIKE_PRICE"]), int(float(r["SEM_LOT_UNITS"])))
               for r in opts if exp(r) == e and r["SEM_OPTION_TYPE"] in ("CE", "PE")]
    return Universe(Instrument(NIFTY_INDEX_TOKEN, "NIFTY 50", "IDX"), fut, options, e)


# ------------------------------------------------------------------ auth
def consent_login_url(s: Settings) -> str:
    """Step 1 of Dhan's API key login: returns the browser URL to log in at."""
    r = httpx.post(f"{AUTH}/app/generate-consent", params={"client_id": s.dhan_client_id},
                   headers={"app_id": s.dhan_api_key, "app_secret": s.dhan_api_secret}, timeout=20)
    d = r.json()
    if r.status_code != 200 or d.get("status") != "success":
        raise RuntimeError(f"Dhan consent failed: {d}")
    return f"{AUTH}/login/consentApp-login?consentAppId={d['consentAppId']}"


def consume_consent(s: Settings, token_id: str) -> tuple[str, datetime | None]:
    """Step 3: exchange the tokenId from the redirect for an access token."""
    r = httpx.get(f"{AUTH}/app/consumeApp-consent", params={"tokenId": token_id},
                  headers={"app_id": s.dhan_api_key, "app_secret": s.dhan_api_secret}, timeout=20)
    d = r.json()
    if r.status_code != 200 or not d.get("accessToken"):
        raise RuntimeError(f"Dhan token exchange failed: {d}")
    return d["accessToken"], _expiry(d.get("expiryTime"))


def _expiry(v) -> datetime | None:
    if not v:
        return None
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=IST)
    except ValueError:
        return None


def check_token(s: Settings, token: str) -> dict:
    r = httpx.get(f"{API}/profile", headers={"access-token": token, "dhanClientId": s.dhan_client_id}, timeout=20)
    if r.status_code != 200:
        raise RuntimeError(f"Dhan rejected the token ({r.status_code}): {r.text[:200]}")
    return r.json()


# ------------------------------------------------------------------ feed
class DhanFeed(Feed):
    name, label = "dhan", "Dhan"

    @classmethod
    def missing_config(cls, s: Settings) -> str | None:
        return None if s.dhan_client_id else "Set DHAN_CLIENT_ID in .env"

    @classmethod
    def saved_token(cls, s: Settings) -> str | None:
        return load_token(cls.name, s.dhan_client_id) or s.dhan_access_token or None

    @classmethod
    def login_hint(cls) -> str:
        return "Login to Dhan"

    def __init__(self, settings: Settings, state: MarketState, access_token: str) -> None:
        super().__init__(settings, state)
        self.token = access_token
        self.headers = {"access-token": access_token, "client-id": settings.dhan_client_id,
                        "Content-Type": "application/json", "Accept": "application/json"}
        self.ws = None
        self.subscribed: set[int] = set()
        self.prev_close: dict[int, float] = {}
        self.last_oi: dict[int, float] = {}

    def start(self) -> None:
        threading.Thread(target=self._bootstrap, daemon=True).start()

    def stop(self) -> None:
        super().stop()
        try:
            if self.ws:
                self.ws.close()
        except Exception:
            pass

    # ---------------------------------------------------------- bootstrap
    def _bootstrap(self) -> None:
        st = self.state
        try:
            st.status = "loading instruments"
            u = universe_from_master(load_nifty_master())
            st.set_universe(u)
            st.status = "loading history"
            st.load_history(self._history(u.fut.token, days=8))
            threading.Thread(target=self._ws_loop, daemon=True).start()
            threading.Thread(target=self._recentre_loop, daemon=True).start()
        except Exception as e:
            log.exception("Dhan bootstrap failed")
            st.status = f"error: {e}"

    def _history(self, security_id: int, days: int) -> list[Candle]:
        """1-minute candles for the future. Dhan serves a few trading days per call."""
        out: dict[datetime, Candle] = {}
        end = datetime.now(IST)
        start = end - timedelta(days=days)
        t = start
        while t < end:
            chunk_end = min(end, t + timedelta(days=4))
            body = {"securityId": str(security_id), "exchangeSegment": "NSE_FNO", "instrument": "FUTIDX",
                    "interval": "1", "oi": False,
                    "fromDate": t.strftime("%Y-%m-%d %H:%M:%S"), "toDate": chunk_end.strftime("%Y-%m-%d %H:%M:%S")}
            r = httpx.post(f"{API}/charts/intraday", headers=self.headers, content=json.dumps(body), timeout=30)
            if r.status_code != 200:
                raise RuntimeError(f"Dhan history failed ({r.status_code}): {r.text[:200]}")
            d = r.json()
            d = d.get("data", d) if isinstance(d, dict) else {}
            for o, h, l, c, v, ts in zip(d.get("open", []), d.get("high", []), d.get("low", []),
                                         d.get("close", []), d.get("volume", []), d.get("timestamp", [])):
                when = dhan_time(int(ts))
                out[when] = Candle(when, o, h, l, c, v)
            t = chunk_end
            _time.sleep(0.3)
        return sorted(out.values(), key=lambda c: c.ts)

    # ---------------------------------------------------------- websocket
    def _ws_loop(self) -> None:
        import websocket
        backoff = 2
        while not self.stopped:
            url = f"{FEED_WSS}?version=2&token={self.token}&clientId={self.s.dhan_client_id}&authType=2"
            self.ws = websocket.WebSocketApp(url, on_open=self._on_open, on_message=self._on_message,
                                             on_error=self._on_error, on_close=self._on_close)
            self.ws.run_forever(ping_interval=10, ping_timeout=8)
            self.state.connected = False
            if self.stopped:
                break
            _time.sleep(backoff)
            backoff = min(backoff * 2, 60)

    def _on_open(self, ws) -> None:
        self.state.connected, self.state.status = True, "live"
        self.subscribed = set()
        self._sync_subscriptions()

    def _on_error(self, ws, err) -> None:
        self.state.status = f"ws error: {err}"

    def _on_close(self, ws, code, msg) -> None:
        self.state.connected = False
        if not self.stopped and not self.state.status.startswith("disconnected"):
            self.state.status = f"disconnected ({code})"

    def _send_sub(self, seg: str, ids: list[int], req: int) -> None:
        for i in range(0, len(ids), 100):
            batch = ids[i:i + 100]
            self.ws.send(json.dumps({"RequestCode": req, "InstrumentCount": len(batch),
                                     "InstrumentList": [{"ExchangeSegment": seg, "SecurityId": str(x)} for x in batch]}))

    def _sync_subscriptions(self) -> None:
        if not self.ws or not self.state.connected:
            return
        want = set(self.state.desired_tokens())
        new = want - self.subscribed
        if not new:
            return
        if NIFTY_INDEX_TOKEN in new:
            self._send_sub("IDX_I", [NIFTY_INDEX_ID], REQ_QUOTE)
        fno = [t for t in new if t != NIFTY_INDEX_TOKEN]
        if fno:
            self._send_sub("NSE_FNO", fno, REQ_FULL)
        self.subscribed |= new

    def _recentre_loop(self) -> None:
        while not self.stopped:
            _time.sleep(5)
            try:
                self._sync_subscriptions()
            except Exception:
                log.exception("resubscribe failed")

    def _token_of(self, seg: int, sid: int) -> int:
        return NIFTY_INDEX_TOKEN if seg == 0 and sid == NIFTY_INDEX_ID else sid

    def _on_message(self, ws, msg) -> None:
        if self.stopped or not isinstance(msg, (bytes, bytearray)):
            return
        out = []
        for p in parse_packets(bytes(msg)):
            tok = self._token_of(p["seg"], p["sid"])
            code = p["code"]
            if code == 6:
                self.prev_close[tok] = p["prev_close"]
                if p.get("prev_oi"):
                    self.state.prev_oi[tok] = p["prev_oi"]
                continue
            if code == 5:
                self.last_oi[tok] = p["oi"]
                continue
            if code == 50:
                reason = DISCONNECT_REASONS.get(p.get("reason"), p.get("reason"))
                self.state.status = f"disconnected: {reason}"
                if p.get("reason") in (806, 807, 808, 809):
                    self.stop()
                continue
            if code not in (2, 4, 8) or not p.get("ltp"):
                continue
            if p.get("oi") is not None:
                self.last_oi[tok] = p["oi"]
            # "day_close" in quote/full packets is only filled after the close;
            # the previous close comes from the separate code-6 packet.
            out.append((tok, Quote(ltp=round(p["ltp"], 2), prev_close=self.prev_close.get(tok),
                                   cum_volume=p.get("volume"), oi=self.last_oi.get(tok),
                                   bid=p.get("bid"), ask=p.get("ask"),
                                   ts=dhan_time(p["ltt"]) if p.get("ltt") else datetime.now(IST))))
        if out:
            self.state.on_ticks(out)
