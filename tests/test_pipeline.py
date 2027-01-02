import json

import pandas as pd
import pytest

from screener import run
from screener.fetch import PriceStore
from screener.run import evaluate_symbol, main
from tests.synth import _bars, benchmark_like, leg
from tests.test_vcp import build_base


def _seed(store: PriceStore, symbol: str, df: pd.DataFrame) -> None:
    frame = df.reset_index().rename(columns={"index": "date"})
    frame["date"] = frame["date"].dt.strftime("%Y-%m-%d")
    store.upsert(symbol, frame[["date", "open", "high", "low", "close", "volume"]])


@pytest.fixture
def screened(tmp_path):
    """Run the whole pipeline over three synthetic names and return the JSON."""
    store = PriceStore(tmp_path / "prices.sqlite")

    # Volume scaled so the $900M dollar-volume filter is satisfied.
    tight = build_base()
    wide = build_base(t3_low=50.0, seed=5)
    for df in (tight, wide):
        df["volume"] *= 40
    down_closes = leg(100, 40, 380) + [40.0]
    down = _bars(down_closes, [120_000_000] * len(down_closes), seed=7)
    # Long gone from its base: still Stage 2, but nothing to buy.
    ran = build_base(tail=54.9, last=68.0)
    ran["volume"] *= 40

    _seed(store, "TIGHT", tight)
    _seed(store, "WIDE", wide)
    _seed(store, "DOWN", down)
    _seed(store, "RAN", ran)

    bench = benchmark_like(tight["close"])
    _seed(
        store,
        "SPY",
        pd.DataFrame(
            {"open": bench, "high": bench * 1.004, "low": bench * 0.996,
             "close": bench, "volume": [1e8] * len(bench)},
            index=bench.index,
        ),
    )
    store.close()

    out = tmp_path / "out"
    assert main([
        "--no-fetch",
        "--cache", str(tmp_path / "prices.sqlite"),
        "--out", str(out),
        "--symbols", "TIGHT,WIDE,DOWN,RAN",
    ]) == 0
    return json.loads((out / "screen.json").read_text()), out


def test_buckets_split_by_hard_rules(screened):
    data, _ = screened
    assert [r["symbol"] for r in data["ready"]] == ["TIGHT"]
    assert [r["symbol"] for r in data["watch"]] == ["WIDE"]
    # The downtrend never reaches the VCP stage - Stage 2 rejects it outright.
    assert "DOWN" not in {r["symbol"] for r in data["ready"] + data["watch"]}
    assert "DOWN" not in {r["symbol"] for r in data["stage2"]}


def test_ready_row_carries_the_trade_levels(screened):
    data, _ = screened
    row = data["ready"][0]
    m = row["vcp"]["metrics"]
    assert m["support"] < m["pivot"] < m["target"]
    assert m["risk_pct"] <= data["config"]["max_risk_pct"]
    assert m["reward_risk"] >= data["config"]["min_reward_risk"]
    assert len(row["vcp"]["contractions"]) == m["contraction_count"]
    assert all(c["passed"] for c in row["stage2"]["checks"])


def test_watch_row_explains_why_it_missed(screened):
    data, _ = screened
    assert "risk" in data["watch"][0]["vcp"]["reason"]


def test_series_files_are_written_for_charting(screened):
    data, out = screened
    names = {p.stem for p in (out / "series").glob("*.json")}
    assert names == {"TIGHT", "WIDE", "RAN"}
    series = json.loads((out / "series" / "TIGHT.json").read_text())
    assert len(series["c"]) == len(series["d"]) == len(series["ma50"])
    assert series["ma200"][-1] is not None


def test_stage2_only_names_get_a_chart_too(screened):
    data, out = screened
    row = next(r for r in data["stage2"] if r["symbol"] == "RAN")
    assert row["has_series"] is True
    assert len(json.loads((out / "series" / "RAN.json").read_text())["c"]) > 100


def test_meta_is_written(screened):
    _, out = screened
    meta = json.loads((out / "meta.json").read_text())
    assert meta["counts"]["ready"] == 1
    assert meta["as_of"]


def test_a_stale_symbol_is_dropped(tmp_path):
    """A delisted stock keeps its history; it must not be screened as current."""
    import pandas as pd
    from screener.config import load_config

    cfg = load_config()
    df = build_base()
    df["volume"] *= 40
    bench = benchmark_like(df["close"])

    fresh = evaluate_symbol("X", "", "", df, bench, cfg, market_date=df.index[-1])
    assert fresh is not None and fresh["bucket"] != "rejected"

    # Same data, but the market has moved on by a month.
    stale = evaluate_symbol(
        "X", "", "", df, bench, cfg,
        market_date=df.index[-1] + pd.Timedelta(days=30),
    )
    assert stale is None


@pytest.mark.parametrize("source_up", [True, False])
def test_listed_names_say_what_they_do_and_are_worth(screened, tmp_path, monkeypatch, source_up):
    """And nothing about what was picked depends on that lookup working."""
    before, _ = screened
    close = before["ready"][0]["price"]
    monkeypatch.setattr(run, "fetch_profiles", lambda symbols, _cfg: {
        s: {"sector": "Cybersecurity", "market_cap": 2e9, "price": close * 2}
        for s in symbols if s in ("TIGHT", "RAN") and source_up})
    monkeypatch.setattr(run, "update_prices",
                        lambda symbols, *a, **k: {"ok": len(symbols), "empty": 0, "total": len(symbols)})
    out = tmp_path / "out2"
    assert main(["--cache", str(tmp_path / "prices.sqlite"), "--out", str(out),
                 "--symbols", "TIGHT,WIDE,DOWN,RAN"]) == 0
    after = json.loads((out / "screen.json").read_text())

    row = after["ready"][0]
    assert row["vcp"] == before["ready"][0]["vcp"] and row["score"] == before["ready"][0]["score"]
    assert row["sector"] == ("Cybersecurity" if source_up else None)
    # Restated at the row's own close; a missing profile is blank, not zero.
    assert row["market_cap"] == (pytest.approx(1e9, abs=1) if source_up else None)
    assert after["watch"][0]["sector"] is None and after["watch"][0]["market_cap"] is None
    ran = next(r for r in after["stage2"] if r["symbol"] == "RAN")
    assert ran["sector"] == ("Cybersecurity" if source_up else None)


@pytest.mark.parametrize("missed,status,bucket", [
    ([], "actionable", "ready"),
    (["dry_up"], "actionable", "almost"),
    (["dry_up", "base_length"], "actionable", "almost"),
    (["low_held"], "actionable", "almost"),                               # T still forming
    (["low_held", "risk"], "actionable", "watch"),
    (["dry_up", "base_length", "first_depth"], "actionable", "watch"),   # too many
    (["risk"], "actionable", "watch"),                                    # never negotiable
    (["dry_up", "reward_risk"], "actionable", "watch"),
    (["contractions"], "actionable", "watch"),
    (["dry_up", "pivot_unbroken"], "broke_out", "watch"),                 # already gone
    (["dry_up", "near_pivot"], "extended", "stage2"),
])
def test_almost_takes_only_the_rules_that_can_be_missed(missed, status, bucket):
    from screener.config import load_config
    from screener.run import bucket_for
    from screener.vcp import VCPResult
    res = VCPResult(not missed, status, contractions=[object()], missed=missed)
    assert bucket_for(res, load_config(None)) == bucket
