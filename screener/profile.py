"""What a company does and what it is worth, for the names that get listed.

Read from stockanalysis.com's company page data. Display only: nothing here
decides what is picked, and a company whose page cannot be read just goes
without.
"""
from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor

import requests

from .fetch import UA, _Breaker

log = logging.getLogger(__name__)

URL = "https://stockanalysis.com/stocks/{}/company/__data.json"

# The source files every security company under a general software industry,
# which hides the group traders actually watch. Its own description says so.
_SECURITY = re.compile(r"cyber[\s-]?security|cloud security", re.I)


def _unpack(flat: list, ref, depth: int = 0):
    """Follow the page's format, where every value is an index into one list."""
    if not isinstance(ref, int) or isinstance(ref, bool) or not 0 <= ref < len(flat) or depth > 6:
        return None
    value = flat[ref]
    if isinstance(value, dict):
        return {k: _unpack(flat, v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [_unpack(flat, v, depth + 1) for v in value]
    return value


def _label(industry: str | None, sector: str | None, description: str) -> str | None:
    """The most specific plain name for what the company does."""
    # Only the opening paragraph, which says what the company is. Further down,
    # plenty of ordinary software firms mention security as a feature.
    first = description.split("</p>")[0]
    if industry and industry.startswith("Software") and _SECURITY.search(first):
        return "Cybersecurity"
    return industry or sector


def parse(payload: dict) -> dict:
    """{sector, market_cap, price} from a company page, whatever is present."""
    info: dict = {}
    page: dict = {}
    for node in payload.get("nodes") or []:
        flat = (node or {}).get("data")
        if not isinstance(flat, list) or not flat or not isinstance(flat[0], dict):
            continue
        head = flat[0]
        if "info" in head:
            info = _unpack(flat, head["info"]) or {}
        if "profile" in head:
            page = {k: _unpack(flat, head[k]) for k in ("profile", "description") if k in head}

    facts = page.get("profile") or {}
    named = {k: (facts.get(k) or {}).get("value") for k in ("industry", "sector")}
    out: dict = {}
    label = _label(named["industry"], named["sector"], page.get("description") or "")
    if label:
        out["sector"] = label
    cap, price = info.get("marketCap"), (info.get("quote") or {}).get("p")
    if isinstance(cap, (int, float)) and cap > 0:
        out["market_cap"] = float(cap)
        if isinstance(price, (int, float)) and price > 0:
            out["price"] = float(price)
    return out


def fetch_profiles(symbols: list[str], cfg: dict) -> dict[str, dict]:
    dcfg = cfg.get("data", {})
    timeout = int(dcfg.get("request_timeout", 10))
    breaker = _Breaker(limit=int(dcfg.get("provider_failure_limit", 8)), cooldown=5.0)
    session = requests.Session()

    def one(symbol: str) -> tuple[str, dict]:
        for _ in range(2):
            if not breaker.allows("profiles"):
                break
            try:
                resp = session.get(URL.format(symbol.lower()), timeout=timeout,
                                   headers={"User-Agent": UA, "Accept": "application/json"})
                if resp.status_code != 404:
                    resp.raise_for_status()
                found = {} if resp.status_code == 404 else parse(resp.json())
            except Exception as exc:  # noqa: BLE001 - a missing label must not stop a scan
                breaker.failed("profiles", type(exc).__name__)
                continue
            breaker.ok("profiles")
            return symbol, found
        return symbol, {}

    with ThreadPoolExecutor(max_workers=int(dcfg.get("max_workers", 4))) as pool:
        return {sym: found for sym, found in pool.map(one, symbols) if found}
