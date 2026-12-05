"""FastAPI server: dashboard, snapshot API, Kite login flow."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from .config import settings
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


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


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
