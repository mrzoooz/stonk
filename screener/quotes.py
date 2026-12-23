"""Intraday last-sale quotes for the names already on the published lists.

The VCP itself cannot move during the session: the base, pivot, support and
contractions all come from completed daily bars and are fixed until tonight's
close. What does move is where price sits against the pivot - still in the buy
zone, or already through it and missed - so only that is refreshed intraday,
for the hundred-odd published names rather than the whole universe.
"""
from __future__ import annotations

import logging
import math
from concurrent.futures import ThreadPoolExecutor

import requests

from .fetch import UA

log = logging.getLogger(__name__)


def fetch_quote(session: requests.Session, symbol: str, timeout: int = 10) -> dict | None:
    """Last sale for one symbol, or None if it cannot be read."""
    for kind in ("s", "e"):
        resp = session.get(
            f"https://stockanalysis.com/api/quotes/{kind}/{symbol.lower()}",
            timeout=timeout,
            headers={"User-Agent": UA, "Accept": "application/json"},
        )
        if resp.status_code != 404:
            break
    resp.raise_for_status()
    data = (resp.json() or {}).get("data") or {}
    try:
        price = float(data["p"])
    except (KeyError, TypeError, ValueError):
        return None
    if not math.isfinite(price) or price <= 0:
        return None
    return {
        "price": round(price, 4),
        "change_pct": data.get("cp"),
        "day_high": data.get("h"),
        "session": data.get("td"),
        "as_of": data.get("u"),
    }


def fetch_quotes(symbols: list[str], max_workers: int = 4) -> dict[str, dict]:
    """Quotes for many symbols. A symbol that fails is simply absent."""
    with requests.Session() as session:
        def one(sym: str) -> tuple[str, dict | None]:
            try:
                return sym, fetch_quote(session, sym)
            except Exception as exc:            # noqa: BLE001 - one bad symbol is not fatal
                log.warning("%s quote failed: %s", sym, exc)
                return sym, None

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            return {sym: q for sym, q in pool.map(one, symbols) if q}
