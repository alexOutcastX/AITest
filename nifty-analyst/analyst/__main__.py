import argparse

import uvicorn

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Nifty Analyst dashboard")
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to open from your phone")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--require-pin", action="store_true",
                    help="refuse to start without ACCESS_PIN (use when behind a public reverse proxy)")
    a = ap.parse_args()
    from analyst.config import settings
    if (a.require_pin or a.host not in ("127.0.0.1", "localhost")) and not settings.access_pin:
        raise SystemExit("Set ACCESS_PIN in .env before exposing the dashboard on the network.")
    # proxy_headers: trust X-Forwarded-Proto from a local reverse proxy (Caddy) so
    # the app knows the phone connected over HTTPS.
    uvicorn.run("analyst.server:app", host=a.host, port=a.port, proxy_headers=True,
                forwarded_allow_ips="127.0.0.1")
