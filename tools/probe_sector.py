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
    for col in ("sector", "industry", "tags"):
        show(f"bulk {col}", f"{SA}/api/screener/s/d/{col}")
    show("bulk both", f"{SA}/api/screener/s/bd/sector+industry.json")
    for kind in ("overview", "profile", "company", "info"):
        show(f"api {kind}", f"{SA}/api/symbol/s/ntsk/{kind}")
    for s in ("ntsk", "crwd"):
        show(f"{s} overview page", f"{SA}/stocks/{s}/", r"industry|cyber ?security")
        show(f"{s} company page", f"{SA}/stocks/{s}/company/", r"industry|sic code|cyber ?security")
    show("company data", f"{SA}/stocks/ntsk/company/__data.json")
    show("theme list", f"{SA}/list/cybersecurity-stocks/", r"NTSK|CRWD")
    show("lists index", f"{SA}/list/", r"href=\"/list/[a-z-]+")
    show("industries index", f"{SA}/stocks/industry/all/", r"software")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
