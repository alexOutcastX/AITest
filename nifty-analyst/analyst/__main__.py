import argparse

import uvicorn

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Nifty Analyst dashboard")
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to open from your phone")
    ap.add_argument("--port", type=int, default=8000)
    a = ap.parse_args()
    from analyst.config import settings
    if a.host not in ("127.0.0.1", "localhost") and not settings.access_pin:
        raise SystemExit("Set ACCESS_PIN in .env before exposing the dashboard on the network.")
    uvicorn.run("analyst.server:app", host=a.host, port=a.port)
