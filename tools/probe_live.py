"""What do the two price sources do right now, from a GitHub runner?

Answers the questions that decide provider order: does each respond or hang,
how fast, and what does it carry for the current price. Always exits 0 - a
probe reports failures, it is not one.
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor

import requests

from screener.fetch import UA

HEADERS = {"User-Agent": UA, "Accept": "application/json"}
SYMBOLS = ["AAPL", "MSFT", "F", "GSAT", "KMX", "NTRA", "STT", "BRK.B"]


def hit(url: str, timeout: int = 15):
    started = time.time()
    try:
        r = requests.get(url, headers=HEADERS, timeout=timeout)
        return r.status_code, time.time() - started, r.text
    except Exception as exc:  # noqa: BLE001
        return type(exc).__name__, time.time() - started, ""


def main() -> int:
    templates = {
        "nasdaq history": "https://api.nasdaq.com/api/quote/{u}/historical?assetclass=stocks"
                          "&fromdate=2026-12-01&todate=2026-12-31&limit=50",
        "nasdaq quote": "https://api.nasdaq.com/api/quote/{u}/info?assetclass=stocks",
        "sa history": "https://stockanalysis.com/api/symbol/s/{l}/history",
        "sa quote": "https://stockanalysis.com/api/quotes/s/{l}",
        "sa quote v2": "https://stockanalysis.com/api/symbol/s/{l}/quote",
    }
    for name, url in templates.items():
        print(f"=== {name}", flush=True)
        jobs = [url.format(u=s, l=s.lower()) for s in SYMBOLS]
        with ThreadPoolExecutor(4) as pool:
            for sym, (status, secs, body) in zip(SYMBOLS, pool.map(hit, jobs)):
                print(f"  {sym:6} {status!s:16} {secs:5.1f}s  {body[:110]!r}", flush=True)

    _, _, body = hit(templates["sa history"].format(l="aapl"))
    try:
        node = json.loads(body)["data"]
        rows = node["data"] if isinstance(node, dict) else node
        print("sa history rows", len(rows), "first", rows[0], "last", rows[-1])
    except Exception as exc:  # noqa: BLE001
        print("sa history unreadable", exc)
    for name in ("sa quote", "sa quote v2"):
        print(name, "full:", hit(templates[name].format(l="aapl"))[2][:900])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
