"""Which free source says what a company does, and how specifically?

Always exits 0 - a probe reports failures, it is not one.
"""
from __future__ import annotations

import re

from tools.probe_live import hit

SA = "https://stockanalysis.com"


def show(label: str, url: str, around: str | None = None) -> None:
    status, secs, body = hit(url, 10)
    print(f"=== {label} {status} {secs:.1f}s {len(body)} bytes", flush=True)
    if status != 200:
        return
    if not around:
        print("   ", body[:400].replace("\n", " "))
        return
    for m in list(re.finditer(around, body, re.I))[:5]:
        print("   ", re.sub(r"\s+", " ", body[max(0, m.start() - 80):m.end() + 170]))


def main() -> int:
    show("info NTSK", f"{SA}/api/symbol/s/ntsk/info", r"marketCap|\"ms\"|sector")
    status, _, body = hit(f"{SA}/api/symbol/s/ntsk/info", 10)
    print("   ", body[380:1500])
    status, _, body = hit(f"{SA}/stocks/ntsk/company/__data.json", 10)
    print("=== company data in full")
    print("   ", body[380:6715])
    status, _, body = hit(f"{SA}/stocks/ntsk/__data.json", 10)
    print("=== overview data", status, len(body))
    print("   ", body[380:6500])
    for s in ("brk.b", "gsat", "tsm", "nope123"):
        show(f"{s} overview data", f"{SA}/stocks/{s}/__data.json", r"marketCap|\"Sector\"")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
