"""FastAPI server: dashboard, snapshot API, broker switching and login flows."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from .brokers import BROKERS, current_broker, save_broker
from .brokers.base import clear_token, save_token
from .config import DATA_DIR, settings
from .state import MarketState

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("server")
STATIC = Path(__file__).parent / "static"


class Manager:
    """Owns the current broker feed and market state; swaps them on a broker switch."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.broker = current_broker()
        self.state = MarketState(settings)
        self.feed = None

    def start(self, broker: str | None = None, token: str | None = None) -> None:
        with self.lock:
            if self.feed:
                self.feed.stop()
                self.feed = None
            self.broker = broker or self.broker
            self.state = MarketState(settings, record=self.broker != "demo")
            cls = BROKERS[self.broker]
            if self.broker == "demo":
                self.feed = cls(settings, self.state)
                self.feed.start()
                return
            missing = cls.missing_config(settings)
            if missing:
                self.state.status = missing
                return
            token = token or cls.saved_token(settings)
            if not token:
                self.state.status = "login required"
                return
            self.feed = cls(settings, self.state, token)
            self.feed.start()

    def info(self) -> dict:
        cls = BROKERS[self.broker]
        return {
            "name": self.broker, "label": cls.label,
            "options": [{"name": n, "label": c.label} for n, c in BROKERS.items()],
            "login_hint": cls.login_hint(),
            "missing": cls.missing_config(settings) if self.broker != "demo" else None,
            # Dhan: the API key login needs key+secret; otherwise paste a token
            "can_redirect_login": self.broker == "zerodha" or bool(settings.dhan_api_key and settings.dhan_api_secret),
            "can_paste_token": self.broker == "dhan",
        }


mgr = Manager()


@asynccontextmanager
async def lifespan(app: FastAPI):
    mgr.start()
    threading.Thread(target=_daily_refresh, daemon=True).start()
    yield


def _daily_refresh() -> None:
    """Restart the feed every trading morning at 08:45 IST: picks up the new
    weekly expiry, a fresh instrument list and that day's login."""
    import time
    from datetime import datetime, timedelta
    from .config import IST
    while True:
        now = datetime.now(IST)
        nxt = now.replace(hour=8, minute=45, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        time.sleep((nxt - now).total_seconds())
        if datetime.now(IST).weekday() < 5:
            log.info("daily refresh")
            try:
                mgr.start()
            except Exception:
                log.exception("daily refresh failed")


app = FastAPI(title="Nifty Analyst", lifespan=lifespan)

# ------------------------------------------------------------------ PIN lock
COOKIE = "na_auth"
PUBLIC = {"/pin", "/manifest.webmanifest", "/icon.svg", "/sw.js"}


def _cookie_secret() -> bytes:
    f = DATA_DIR / "cookie_secret"
    if not f.exists():
        f.write_text(secrets.token_hex(32))
    return f.read_text().strip().encode()


def _auth_value() -> str:
    return hmac.new(_cookie_secret(), settings.access_pin.encode(), hashlib.sha256).hexdigest()


@app.middleware("http")
async def pin_lock(request: Request, call_next):
    if not settings.access_pin or request.url.path in PUBLIC:
        return await call_next(request)
    if hmac.compare_digest(request.cookies.get(COOKIE, "").encode(), _auth_value().encode()):
        return await call_next(request)
    if request.url.path.startswith("/api/"):
        return JSONResponse({"error": "locked"}, status_code=401)
    return RedirectResponse("/pin")


PIN_PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0e1116"><link rel="manifest" href="/manifest.webmanifest">
<title>Nifty Analyst</title><style>
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0e1116;color:#d6dbe1;font:16px system-ui}
form{display:grid;gap:12px;width:min(280px,80vw);text-align:center}
input{font:24px system-ui;letter-spacing:.3em;text-align:center;padding:12px;border-radius:10px;border:1px solid #2a323c;background:#151a21;color:#fff}
button{font:16px system-ui;padding:12px;border-radius:10px;border:0;background:#d4a72c;color:#111;font-weight:600}
.e{color:#e5534b;min-height:1.2em}</style></head><body>
<form method="post" action="/pin"><b>Nifty Analyst</b>
<input name="pin" type="password" inputmode="numeric" autocomplete="current-password" autofocus placeholder="PIN">
<div class="e">%s</div><button>Unlock</button></form></body></html>"""


@app.get("/pin")
def pin_page():
    return HTMLResponse(PIN_PAGE % "")


@app.post("/pin")
async def pin_submit(request: Request, pin: str = Form("")):
    if settings.access_pin and hmac.compare_digest(pin.encode(), settings.access_pin.encode()):
        r = RedirectResponse("/", status_code=303)
        r.set_cookie(COOKIE, _auth_value(), max_age=90 * 86400, httponly=True, samesite="lax",
                     secure=request.url.scheme == "https")
        return r
    await asyncio.sleep(1.5)  # slow down guessing
    return HTMLResponse(PIN_PAGE % "Wrong PIN", status_code=401)


# ------------------------------------------------------------------ pages
@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/icon.svg")
def icon():
    return FileResponse(STATIC / "icon.svg", media_type="image/svg+xml")


@app.get("/sw.js")
def sw():
    return FileResponse(STATIC / "sw.js", media_type="text/javascript")


@app.get("/api/snapshot")
def snapshot():
    snap = mgr.state.snapshot()
    snap["broker"] = mgr.info()
    return JSONResponse(snap)


@app.post("/api/broker")
async def switch_broker(req: Request):
    body = await req.json()
    name = body.get("broker", "")
    if name not in BROKERS:
        raise HTTPException(400, f"unknown broker {name}")
    save_broker(name)
    await asyncio.to_thread(mgr.start, name)
    return {"ok": True, "broker": mgr.info()}


@app.post("/api/broker/token")
async def paste_token(req: Request):
    """Dhan: use an access token generated on web.dhan.co (valid 24 hours)."""
    if mgr.broker != "dhan":
        raise HTTPException(400, "Token paste is for Dhan")
    token = ((await req.json()).get("token") or "").strip()
    if len(token) < 20:
        raise HTTPException(400, "That doesn't look like a Dhan access token")
    from .brokers.dhan import check_token
    try:
        await asyncio.to_thread(check_token, settings, token)
    except Exception as e:
        raise HTTPException(400, str(e))
    from datetime import datetime, timedelta
    from .config import IST
    save_token("dhan", settings.dhan_client_id, token, datetime.now(IST) + timedelta(hours=23, minutes=50))
    await asyncio.to_thread(mgr.start, "dhan", token)
    return {"ok": True}


@app.post("/api/logout")
async def logout():
    clear_token(mgr.broker)
    await asyncio.to_thread(mgr.start)
    return {"ok": True}


@app.post("/api/settings")
async def update_settings(req: Request):
    body = await req.json()
    tf_changed = False
    if "capital" in body:
        settings.capital = max(1000.0, float(body["capital"]))
    if "risk_pct" in body:
        settings.risk_pct = min(10.0, max(0.05, float(body["risk_pct"])))
    if "timeframe" in body and int(body["timeframe"]) in (1, 3, 5, 15):
        tf_changed = int(body["timeframe"]) != settings.timeframe_min
        settings.timeframe_min = int(body["timeframe"])
    if tf_changed:
        mgr.state.reset_signals()
    else:
        mgr.state.replan()
    return {"ok": True}


@app.get("/login")
def login():
    if mgr.broker == "zerodha":
        from kiteconnect import KiteConnect
        return RedirectResponse(KiteConnect(api_key=settings.api_key).login_url())
    if mgr.broker == "dhan":
        if not (settings.dhan_api_key and settings.dhan_api_secret):
            raise HTTPException(400, "Set DHAN_API_KEY and DHAN_API_SECRET, or paste an access token in the app")
        from .brokers.dhan import consent_login_url
        return RedirectResponse(consent_login_url(settings))
    raise HTTPException(400, "Demo mode needs no login")


@app.get("/kite/callback")
def kite_callback(request_token: str = "", status: str = ""):
    if not request_token:
        raise HTTPException(400, f"Login failed (status={status})")
    from kiteconnect import KiteConnect
    kite = KiteConnect(api_key=settings.api_key)
    data = kite.generate_session(request_token, api_secret=settings.api_secret)
    save_token("zerodha", settings.api_key, data["access_token"])
    mgr.start("zerodha", data["access_token"])
    return RedirectResponse("/")


@app.get("/dhan/callback")
def dhan_callback(tokenId: str = ""):
    if not tokenId:
        raise HTTPException(400, "Dhan login failed: no tokenId in redirect")
    from .brokers.dhan import consume_consent
    token, expires = consume_consent(settings, tokenId)
    save_token("dhan", settings.dhan_client_id, token, expires)
    mgr.start("dhan", token)
    return RedirectResponse("/")
