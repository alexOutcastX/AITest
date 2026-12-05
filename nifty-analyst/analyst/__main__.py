import argparse

import uvicorn

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Nifty Analyst dashboard")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    a = ap.parse_args()
    uvicorn.run("analyst.server:app", host=a.host, port=a.port)
