"""FastAPI server: dashboard, snapshot API, Kite login flow."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from .config import DATA_DIR, settings
from .feeds import DemoFeed, KiteFeed, load_saved_token, save_token
from .state import MarketState

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
STATIC = Path(__file__).parent / "static"

state = MarketState(settings, record=settings.mode == "live")
feed = None


def start_feed(token: str | None = None) -> None:
    global feed
    if settings.mode == "demo":
        feed = DemoFeed(settings, state)
        feed.start()
        return
    if not settings.api_key or not settings.api_secret:
        state.status = "set KITE_API_KEY and KITE_API_SECRET in .env"
        return
    token = token or load_saved_token(settings.api_key)
    if not token:
        state.status = "login required"
        return
    feed = KiteFeed(settings, state, token)
    feed.start()


@asynccontextmanager
async def lifespan(app: FastAPI):
    start_feed()
    yield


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
async def pin_submit(pin: str = Form("")):
    if settings.access_pin and hmac.compare_digest(pin.encode(), settings.access_pin.encode()):
        r = RedirectResponse("/", status_code=303)
        r.set_cookie(COOKIE, _auth_value(), max_age=90 * 86400, httponly=True, samesite="lax")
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
    return JSONResponse(state.snapshot())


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
        state.reset_signals()
    else:
        state.replan()
    return {"ok": True}


@app.get("/login")
def login():
    if settings.mode != "live":
        raise HTTPException(400, "MODE=demo; set MODE=live in .env to use Kite")
    from kiteconnect import KiteConnect
    return RedirectResponse(KiteConnect(api_key=settings.api_key).login_url())


@app.get("/kite/callback")
def kite_callback(request_token: str = "", status: str = ""):
    if not request_token:
        raise HTTPException(400, f"Login failed (status={status})")
    from kiteconnect import KiteConnect
    kite = KiteConnect(api_key=settings.api_key)
    data = kite.generate_session(request_token, api_secret=settings.api_secret)
    save_token(settings.api_key, data["access_token"])
    if feed is None:
        start_feed(data["access_token"])
    return RedirectResponse("/")
