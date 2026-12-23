"""The hourly price refresh. Payloads copied from a CI runner's responses."""
import json
from datetime import datetime, timezone

import pytest

from screener import quotes
from tools import refresh_quotes as rq

QUOTE = {"c": 0.41, "h": 87.7, "l": 87.02, "o": 87.02, "p": 87.66, "cp": 0.47,
         "u": "Dec 22, 2026, 4:00 PM EST", "td": "2026-12-22", "ms": "closed"}


class Session:
    def __init__(self, by_kind):
        self.by_kind = by_kind

    def get(self, url, **_):
        status, data = self.by_kind["s" if "/quotes/s/" in url else "e"]

        class R:
            status_code = status

            def raise_for_status(self):
                if status >= 400:
                    raise RuntimeError(status)

            def json(self):
                return {"status": status, "data": data}
        return R()


def test_quote_carries_price_change_and_the_days_high():
    q = quotes.fetch_quote(Session({"s": (200, QUOTE)}), "GSAT")
    assert (q["price"], q["change_pct"], q["day_high"], q["session"]) == (87.66, 0.47, 87.7, "2026-12-22")


def test_etf_is_found_and_a_junk_price_is_not_a_quote():
    assert quotes.fetch_quote(Session({"s": (404, None), "e": (200, QUOTE)}), "SPY")["price"] == 87.66
    assert quotes.fetch_quote(Session({"s": (200, {"p": None})}), "X") is None


def _refresh(tmp_path, monkeypatch, fetched, screen=True):
    results, out = tmp_path / "screen.json", tmp_path / "quotes.json"
    if screen:
        results.write_text(json.dumps({"as_of": "2026-12-22", "watch": [
            {"symbol": "GSAT", "price": 87, "vcp": {"metrics": {"pivot": 87.68, "stop": 80}}}]}))
    monkeypatch.setattr(rq, "fetch_quotes", lambda syms: fetched)
    monkeypatch.setattr("sys.argv", ["x", "--results", str(results), "--out", str(out)])
    assert rq.main() == 0
    return json.loads(out.read_text()) if out.exists() else None


def test_a_spike_through_the_pivot_counts_even_after_price_falls_back(tmp_path, monkeypatch):
    q = {"price": 87.66, "change_pct": 0.4, "day_high": 87.7, "session": "2026-12-22", "as_of": "x"}
    feed = _refresh(tmp_path, monkeypatch, {"GSAT": q})
    assert feed["quotes"]["GSAT"]["through_pivot"] is True
    assert feed["session"] == "2026-12-22"


def test_nothing_fetched_or_no_scan_yet_leaves_the_feed_alone_without_failing(tmp_path, monkeypatch):
    assert _refresh(tmp_path, monkeypatch, {}) is None
    (tmp_path / "screen.json").unlink()
    assert _refresh(tmp_path, monkeypatch, {}, screen=False) is None


@pytest.mark.parametrize("utc,expected", [
    ((2026, 12, 22, 12, 35), 2 * 3600),     # 07:35 ET, waits for 09:35
    ((2026, 12, 22, 15, 0), 3600),          # mid-session, hourly
    ((2026, 12, 22, 20, 45), 20 * 60),      # 15:45 ET, last one just after the close
    ((2026, 12, 22, 21, 5), 0),             # done
    ((2026, 12, 26, 15, 0), 0),             # Saturday
    ((2026, 7, 1, 12, 35), 3600),           # daylight time: 08:35 ET
])
def test_next_refresh_follows_new_york_hours(utc, expected):
    assert rq.seconds_to_next(datetime(*utc, tzinfo=timezone.utc)) == expected
