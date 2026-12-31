"""Refresh last-sale prices for the published names and write state/quotes.json.

Deliberately does not re-run the screen. The pattern is fixed until tonight's
close; only the price against the pivot moves, and that is all this updates.

The file is committed to the repo rather than deployed to Pages: Pages has a
soft limit of about ten builds an hour, which frequent refreshes
would blow through, and raw.githubusercontent.com serves with permissive CORS so
the app can read it directly.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from screener.config import ROOT, load_config
from screener.fetch import NEW_YORK
from screener.quotes import fetch_quotes

OPEN, CLOSE = (9, 35), (16, 5)     # a few minutes past the bell either side


def seconds_to_next(now: datetime, every_min: int = 60) -> int:
    """How long to wait before the next refresh. 0 means the day is over."""
    ny = now.astimezone(NEW_YORK)
    opens = ny.replace(hour=OPEN[0], minute=OPEN[1], second=0, microsecond=0)
    closes = ny.replace(hour=CLOSE[0], minute=CLOSE[1], second=0, microsecond=0)
    if ny.weekday() >= 5 or ny >= closes:
        return 0
    target = opens if ny < opens else min(ny + timedelta(minutes=every_min), closes)
    return max(1, int((target - ny).total_seconds()))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default=str(ROOT / "docs" / "data" / "screen.json"))
    ap.add_argument("--out", default=str(ROOT / "state" / "quotes.json"))
    ap.add_argument("--max-symbols", type=int, default=200)
    ap.add_argument("--next-wait", action="store_true",
                    help="print the seconds until the next refresh is due, and exit")
    args = ap.parse_args()
    if args.next_wait:
        print(seconds_to_next(datetime.now(timezone.utc)))
        return 0

    results = Path(args.results)
    if not results.exists():
        print("no screen.json - nothing to refresh")
        return 0
    data = json.loads(results.read_text())
    cfg = load_config()
    tol = float(cfg["vcp"].get("pivot_break_tolerance_pct", 0.0)) / 100.0

    # Only names with a pivot: a Stage 2 row with no base has nothing intraday
    # worth watching.
    levels: dict[str, dict] = {}
    for bucket in ("ready", "almost", "watch"):
        for row in data.get(bucket, []):
            m = (row.get("vcp") or {}).get("metrics") or {}
            if m.get("pivot") is None:
                continue
            levels[row["symbol"]] = {
                "pivot": m["pivot"], "support": m.get("support"),
                "stop": m.get("stop"), "bucket": bucket,
                "close": row.get("price"),
            }
    symbols = list(levels)[: args.max_symbols]
    print(f"refreshing {len(symbols)} symbols")

    quotes = fetch_quotes(symbols)
    print(f"got {len(quotes)} quotes")
    if not quotes:
        # Leave the previous feed in place; the app ages it out on its own.
        print("::warning::no quotes could be fetched - keeping the last feed")
        return 0

    out: dict[str, dict] = {}
    for sym, q in quotes.items():
        lv = levels[sym]
        pivot = float(lv["pivot"])
        price = float(q["price"])
        dist = (price - pivot) / pivot * 100.0 if pivot > 0 else None
        row = {
            "price": price,
            "change_pct": q.get("change_pct"),
            "dist_to_pivot_pct": round(dist, 2) if dist is not None else None,
            # Judged on the day's high, as the scan does: a spike through the
            # pivot that fell back before this refresh still took the entry.
            "through_pivot": pivot > 0
                             and max(price, float(q.get("day_high") or 0)) > pivot * (1.0 + tol),
            "below_stop": lv.get("stop") is not None and price < float(lv["stop"]),
        }
        if q.get("as_of"):
            row["quote_time"] = q["as_of"]
        out[sym] = row

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "screen_as_of": data.get("as_of"),
        "session": max((q["session"] for q in quotes.values() if q.get("session")), default=None),
        "count": len(out),
        "quotes": out,
    }
    dest = Path(args.out)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(payload, separators=(",", ":")))
    through = sum(1 for r in out.values() if r["through_pivot"])
    print(f"wrote {dest}  ({through} now above their pivot)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
