"""Parser tests for the two keyless daily-bar sources.

Payload shapes here are copied from what the sources actually returned from a
CI runner, so the parsers are checked against reality rather than a guess.
"""
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from screener import fetch


class FakeResponse:
    def __init__(self, payload=None, status=200, text=""):
        self._payload = payload
        self.status_code = status
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeSession:
    """Replays a queued list of responses and records the URLs requested."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.urls = []

    def get(self, url, **kwargs):
        self.urls.append(url)
        return self._responses.pop(0)


def nasdaq_payload(rows):
    return {"data": {"symbol": "X", "totalRecords": len(rows), "tradesTable": {"rows": rows}}}


NASDAQ_ROWS = [
    {"date": "09/04/2026", "close": "$319.97", "volume": "39,606,880",
     "open": "$328.305", "high": "$328.93", "low": "$317.86"},
    {"date": "09/03/2026", "close": "$328.21", "volume": "37,225,838",
     "open": "$324.87", "high": "$330.81", "low": "$324.11"},
]


def test_nasdaq_strips_currency_and_thousands_separators():
    session = FakeSession([FakeResponse(nasdaq_payload(NASDAQ_ROWS))])
    frame = fetch.fetch_nasdaq(session, "AAPL", pd.Timestamp("2026-08-01").date(), 10)
    assert list(frame.columns) == ["date", "open", "high", "low", "close", "volume"]
    assert frame["close"].tolist() == [328.21, 319.97]
    assert frame["volume"].tolist() == [37225838.0, 39606880.0]
    assert frame["open"].tolist() == [324.87, 328.305]


def test_nasdaq_returns_ascending_dates():
    """The API sends newest first; everything downstream assumes oldest first."""
    session = FakeSession([FakeResponse(nasdaq_payload(NASDAQ_ROWS))])
    frame = fetch.fetch_nasdaq(session, "AAPL", pd.Timestamp("2026-08-01").date(), 10)
    assert frame["date"].tolist() == ["2026-09-03", "2026-09-04"]
    assert frame["date"].is_monotonic_increasing


def test_nasdaq_retries_an_empty_stock_result_as_an_etf():
    """SPY, the benchmark, only returns rows under assetclass=etf."""
    session = FakeSession([
        FakeResponse(nasdaq_payload([])),
        FakeResponse(nasdaq_payload(NASDAQ_ROWS)),
    ])
    frame = fetch.fetch_nasdaq(session, "SPY", pd.Timestamp("2026-08-01").date(), 10)
    assert len(frame) == 2
    assert "assetclass=stocks" in session.urls[0]
    assert "assetclass=etf" in session.urls[1]


def test_nasdaq_skips_unparseable_sessions_without_losing_the_symbol():
    rows = NASDAQ_ROWS + [
        {"date": "09/02/2026", "close": "N/A", "volume": "N/A",
         "open": "N/A", "high": "N/A", "low": "N/A"},
    ]
    session = FakeSession([FakeResponse(nasdaq_payload(rows))])
    frame = fetch.fetch_nasdaq(session, "AAPL", pd.Timestamp("2026-08-01").date(), 10)
    assert len(frame) == 2


def test_nasdaq_404_is_an_empty_frame_not_an_error():
    session = FakeSession([FakeResponse(status=404), FakeResponse(status=404)])
    assert fetch.fetch_nasdaq(session, "NOPE", pd.Timestamp("2026-08-01").date(), 10).empty


def test_nasdaq_429_raises_rate_limited():
    session = FakeSession([FakeResponse(status=429)])
    with pytest.raises(fetch.RateLimited):
        fetch.fetch_nasdaq(session, "AAPL", pd.Timestamp("2026-08-01").date(), 10)


SA_ROWS = [
    {"a": 319.97, "c": 319.97, "h": 328.93, "l": 317.86, "o": 328.305,
     "t": "2026-09-04", "v": 39606884, "ch": -2.51},
    {"a": 328.21, "c": 328.21, "h": 330.81, "l": 324.11, "o": 324.87,
     "t": "2026-09-03", "v": 37225838, "ch": 1},
]


def test_stockanalysis_parses_and_sorts_ascending():
    session = FakeSession([FakeResponse({"status": 200, "data": {"data": SA_ROWS}})])
    frame = fetch.fetch_stockanalysis(session, "AAPL", pd.Timestamp("2026-08-01").date(), 10)
    assert frame["date"].tolist() == ["2026-09-03", "2026-09-04"]
    assert frame["close"].tolist() == [328.21, 319.97]


def test_stockanalysis_accepts_a_bare_list_payload():
    """The endpoint returns data as a list for some ranges and a dict for others."""
    session = FakeSession([FakeResponse({"status": 200, "data": SA_ROWS})])
    frame = fetch.fetch_stockanalysis(session, "AAPL", pd.Timestamp("2026-08-01").date(), 10)
    assert len(frame) == 2


def test_clean_number_rejects_placeholders():
    assert fetch._clean_number("$1,234.50") == 1234.5
    for bad in ("N/A", "--", "", None):
        with pytest.raises(ValueError):
            fetch._clean_number(bad)


def test_stockanalysis_finds_an_etf_after_a_stock_404():
    """SPY is only under /e/. Missing it left the benchmark frozen."""
    session = FakeSession([FakeResponse(status=404), FakeResponse({"data": {"data": SA_ROWS}})])
    frame = fetch.fetch_stockanalysis(session, "SPY", date.today() - timedelta(days=20), 10)
    assert len(frame) == 2
    assert "/symbol/s/spy/" in session.urls[0] and "/symbol/e/spy/" in session.urls[1]


def test_stockanalysis_asks_for_the_long_range_only_when_backfilling():
    for days, deep in ((20, False), (800, True)):
        session = FakeSession([FakeResponse({"data": {"data": SA_ROWS}})])
        fetch.fetch_stockanalysis(session, "AAPL", date.today() - timedelta(days=days), 10)
        assert ("range=5Y" in session.urls[0]) is deep


def _bars(*dates):
    return pd.DataFrame({"date": list(dates), "open": 1.0, "high": 1.0, "low": 1.0,
                         "close": 1.0, "volume": 1.0})


def test_todays_bar_is_dropped_only_while_the_session_is_running():
    frame = _bars("2026-12-21", "2026-12-22")
    midday = datetime(2026, 12, 22, 18, 0, tzinfo=timezone.utc)      # 13:00 ET
    evening = datetime(2026, 12, 23, 4, 0, tzinfo=timezone.utc)      # 23:00 ET on the 22nd
    assert fetch.drop_unfinished_session(frame, midday)["date"].tolist() == ["2026-12-21"]
    assert len(fetch.drop_unfinished_session(frame, evening)) == 2


def _run_update(monkeypatch, tmp_path, primary, backup, n=200):
    monkeypatch.setattr(fetch, "PROVIDERS", {"a": primary, "b": backup})
    monkeypatch.setattr(fetch.time, "sleep", lambda s: None if s >= 0.5 else REAL_SLEEP(s))
    store = fetch.PriceStore(tmp_path / "p.sqlite")
    cfg = {"data": {"providers": ["a", "b"], "max_workers": 4, "retries": 3,
                    "provider_failure_limit": 8, "provider_cooldown_s": 0}}
    stats = fetch.update_prices([f"S{i}" for i in range(n)], store, cfg)
    store.close()
    return stats


REAL_SLEEP = fetch.time.sleep


def test_a_source_that_hangs_is_retired_instead_of_waited_on(monkeypatch, tmp_path):
    """December 2026: every request timed out, three times, for every symbol."""
    calls = []

    def hangs(*_):
        calls.append(1)
        raise TimeoutError

    stats = _run_update(monkeypatch, tmp_path, hangs, lambda *_: _bars("2026-01-02"))
    assert stats["ok"] == 200, "the backup still serves every symbol"
    assert len(calls) < 25, f"{len(calls)} requests wasted on a dead source"


def test_scattered_failures_do_not_retire_a_working_source(monkeypatch, tmp_path):
    calls, backup = [], []

    def flaky(*_):
        calls.append(1)
        if len(calls) % 5 == 0:
            raise TimeoutError
        return _bars("2026-01-02")

    stats = _run_update(monkeypatch, tmp_path, flaky, lambda *_: backup.append(1) or _bars("2026-01-02"))
    assert stats["ok"] == 200 and not backup


def test_every_source_down_ends_quickly_and_says_so(monkeypatch, tmp_path):
    def down(*_):
        raise TimeoutError

    stats = _run_update(monkeypatch, tmp_path, down, down)
    assert stats["ok"] == 0 and stats["empty"] == 200


def _daily(start, closes):
    idx = pd.bdate_range(start, periods=len(closes))
    c = pd.Series(closes, index=idx, dtype=float)
    return pd.DataFrame({"open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 1000.0})


def test_older_bars_go_in_front_and_leave_the_screened_ones_alone():
    longer = _daily("2024-01-01", range(100, 130))
    df = longer.iloc[20:].copy()
    df["close"] += 0.1                       # what the screen judged must win
    out = fetch.extend_back(df, longer)
    assert len(out) == 30 and out.index.is_monotonic_increasing
    pd.testing.assert_frame_equal(out.iloc[20:], df, check_freq=False)
    assert list(out["close"].iloc[:20]) == list(longer["close"].iloc[:20])


def test_older_bars_are_scaled_when_a_split_was_restated():
    longer = _daily("2024-01-01", [50.0] * 30)            # restated after a 2-for-1
    df = _daily("2024-01-01", [100.0] * 30).iloc[20:]     # stored before it
    out = fetch.extend_back(df, longer)
    assert set(out["close"]) == {100.0}
    assert out["volume"].iloc[0] == 500


@pytest.mark.parametrize("longer", [
    None, pd.DataFrame(),
    _daily("2020-01-01", [5.0] * 10),        # stops before the stored bars begin
    _daily("2024-02-01", [5.0] * 10),        # a recent listing: nothing older
])
def test_no_usable_older_bars_changes_nothing(longer):
    df = _daily("2024-02-01", range(100, 110))
    assert fetch.extend_back(df, longer) is df


def test_long_history_skips_a_symbol_it_cannot_get(monkeypatch):
    def source(_session, symbol, _start, _timeout):
        if symbol == "BAD":
            raise TimeoutError
        return _bars("2026-01-02")
    monkeypatch.setattr(fetch, "PROVIDERS", {"a": source})
    monkeypatch.setattr(fetch.time, "sleep", lambda s: None)
    out = fetch.fetch_long(["GOOD", "BAD"], {"data": {"providers": ["a"]}}, date(2021, 1, 1))
    assert list(out) == ["GOOD"]
    assert out["GOOD"].index[0] == pd.Timestamp("2026-01-02")
