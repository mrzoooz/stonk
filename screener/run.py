"""Nightly scan: universe -> prices -> Stage 2 -> VCP -> JSON for the web app.

Run with `python -m screener.run`. Output lands in docs/data/, which GitHub
Pages serves directly to the phone.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
import logging
import math
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from . import adjust as adjmod
from . import indicators as ind
from . import stage2 as s2mod
from . import vcp as vcpmod
from .config import ROOT, load_config
from .fetch import PriceStore, update_prices
from .profile import fetch_profiles
from .score import score
from .universe import build_universe

log = logging.getLogger("screener")


def _round(x, nd=2):
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if not math.isfinite(v) else round(v, nd)


def _series_payload(
    df: pd.DataFrame, bars: int, cfg: dict, bench_close: pd.Series | None = None
) -> dict:
    """Compact OHLCV + moving averages for the phone chart."""
    s2 = cfg.get("stage2", {})
    close = df["close"]
    mas = {
        f"ma{n}": ind.sma(close, int(n))
        for n in (s2.get("ma_short", 50), s2.get("ma_mid", 150), s2.get("ma_long", 200))
    }
    tail = df.tail(bars)
    payload = {
        "d": [d.strftime("%Y-%m-%d") for d in tail.index],
        "o": [_round(x, 4) for x in tail["open"]],
        "h": [_round(x, 4) for x in tail["high"]],
        "l": [_round(x, 4) for x in tail["low"]],
        "c": [_round(x, 4) for x in tail["close"]],
        "v": [int(x) if math.isfinite(x) else 0 for x in tail["volume"]],
    }
    for name, series in mas.items():
        payload[name] = [_round(x, 4) for x in series.tail(bars)]

    # The RS line: the stock priced in units of the benchmark. Its level is
    # arbitrary - only its direction matters - so it ships raw and the chart
    # scales it. The 21-day average is the "is this strength holding" line.
    if bench_close is not None and not bench_close.empty:
        ratio = (close / bench_close.reindex(close.index).ffill()).replace(
            [float("inf"), float("-inf")], float("nan")
        )
        span = int(cfg.get("stage2", {}).get("rs_line_ma", 21))
        payload["rs"] = [_round(x, 6) for x in ratio.tail(bars)]
        payload["rsma"] = [_round(x, 6) for x in ind.sma(ratio, span).tail(bars)]
    return payload


def evaluate_symbol(symbol: str, name: str, exchange: str, df: pd.DataFrame,
                    bench_close: pd.Series, cfg: dict,
                    market_date: pd.Timestamp | None = None) -> dict | None:
    """Run both engines against one symbol and return a result row."""
    ucfg = cfg.get("universe", {})
    if len(df) < int(ucfg.get("min_history_days", 260)):
        return None

    # A delisted or halted symbol keeps its history in the cache. Without this
    # its stale close would be screened as though it were today's price.
    max_stale = int(ucfg.get("max_staleness_days", 7) or 0)
    if market_date is not None and max_stale > 0:
        if (market_date - df.index[-1]).days > max_stale:
            return None
    price = float(df["close"].iloc[-1])
    if not math.isfinite(price) or price < float(ucfg.get("min_price", 0)):
        return None

    st = s2mod.evaluate(df, cfg, bench_close)
    st.metrics["rs_126d"] = _round(ind.relative_strength(df["close"], bench_close, 126))
    st.metrics["rs_63d"] = _round(ind.relative_strength(df["close"], bench_close, 63))

    prev = float(df["close"].iloc[-2]) if len(df) > 1 else float("nan")
    row = {
        "symbol": symbol,
        "name": name,
        "exchange": exchange,
        "price": _round(price, 4),
        "prev_close": _round(prev, 4),
        "change_pct": _round(ind.pct_from(price, prev)),
        "date": df.index[-1].strftime("%Y-%m-%d"),
        "stage2": st.as_dict(),
    }

    if not st.passed:
        row["bucket"] = "rejected"
        return row

    vres = vcpmod.detect(df, cfg)
    row["vcp"] = vres.as_dict()

    row["bucket"] = bucket_for(vres, cfg)
    row["score"] = score(vres.metrics, st.metrics)
    return row


def bucket_for(vres, cfg: dict) -> str:
    """Which list a Stage 2 stock goes on."""
    if vres.passed:
        return "ready"
    if not vres.contractions or vres.status not in ("actionable", "broke_out"):
        return "stage2"
    # Still buyable, but short of a rule or two that a chart can make up for.
    # Everything not named in `can_miss` is non-negotiable.
    rules = cfg.get("almost", {})
    if (vres.status == "actionable"
            and set(vres.missed) <= set(rules.get("can_miss", []))
            and len(vres.missed) <= int(rules.get("max_missing", 0))):
        return "almost"
    # The shape is there but a rule that matters (usually the risk ceiling) is
    # not met yet. Worth watching rather than discarding.
    return "watch"


# Maps a failure clause onto a stable label, so the nightly summary can show
# which rule is doing the filtering rather than thousands of unique strings.
_REASON_LABELS = (
    ("pivot already broken", "pivot already broken (missed entry)"),
    ("risk", "risk above ceiling"),
    ("reward:risk", "reward:risk below minimum"),
    ("final T volume", "no volume dry-up"),
    ("final T", "final contraction outside the tight range"),
    ("T1 too deep", "first contraction too deep"),
    ("T", "last T still forming"),
    ("only", "too few contractions"),
    ("price has broken", "support broken"),
    ("price", "too far from the pivot"),
)


def _reason_label(clause: str) -> str:
    text = clause.strip().lower()
    for prefix, label in _REASON_LABELS:
        if text.startswith(prefix.lower()):
            return label
    return clause.strip()


def summarise_reasons(rows: list[dict]) -> dict[str, int]:
    """Count why near-miss candidates were held back."""
    counts: Counter[str] = Counter()
    for row in rows:
        reason = (row.get("vcp") or {}).get("reason") or ""
        for clause in reason.split(";"):
            if clause.strip():
                counts[_reason_label(clause)] += 1
    return dict(counts.most_common())


def _thin_row(row: dict) -> dict:
    """Trim a Stage 2-only row down to what the list view needs."""
    m = row["stage2"]["metrics"]
    return {
        "symbol": row["symbol"],
        "name": row["name"],
        "exchange": row["exchange"],
        "price": row["price"],
        "change_pct": row.get("change_pct"),
        "date": row["date"],
        "bucket": row["bucket"],
        "score": row.get("score", 0),
        "rs_rating": row.get("rs_rating"),
        "has_series": row.get("has_series", False),
        "sector": row.get("sector"),
        "market_cap": row.get("market_cap"),
        "metrics": {
            k: m.get(k)
            for k in (
                "ma50", "ma150", "ma200", "ma150_slope_pct", "ma200_slope_pct",
                "up_weeks", "down_weeks", "beta", "dollar_volume",
                "rs_126d", "pct_off_52w_high", "stack_age_bars",
            )
        },
        "vcp_reason": (row.get("vcp") or {}).get("reason", ""),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage 2 + VCP stock screener")
    parser.add_argument("--config", default=None)
    parser.add_argument("--cache", default=str(ROOT / "cache" / "prices.sqlite"))
    parser.add_argument("--out", default=str(ROOT / "docs" / "data"))
    parser.add_argument("--limit", type=int, default=0, help="cap the universe size")
    parser.add_argument("--symbols", default="", help="comma-separated symbols to scan instead")
    parser.add_argument("--no-fetch", action="store_true", help="use only cached bars")
    parser.add_argument("--force-full", action="store_true", help="refetch full history")
    parser.add_argument(
        "--set", dest="overrides", action="append", default=[], metavar="PATH=VALUE",
        help="Override a config value for this run, e.g. --set vcp.base_lookback_days=180. "
             "Repeatable. Lets a threshold be tested without editing config.yaml.",
    )
    parser.add_argument(
        "--explain", default="", metavar="SYMBOL",
        help="Print the contraction walk for one symbol and exit. Shows what the "
             "base window covers, where the walk anchors, and what sits before "
             "that anchor and is therefore outside the base.",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )
    started = time.time()
    cfg = load_config(args.config)
    for override in args.overrides:
        if "=" not in override:
            raise SystemExit(f"--set expects PATH=VALUE, got {override!r}")
        path, _, raw = override.partition("=")
        node = cfg
        parts = path.strip().split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        try:
            value = json.loads(raw)
        except ValueError:
            value = raw
        node[parts[-1]] = value
        log.info("config override: %s = %r", path.strip(), value)
    if args.limit:
        cfg.setdefault("universe", {})["limit"] = args.limit

    if args.explain:
        store = PriceStore(args.cache)
        sym = args.explain.strip().upper()
        df = store.load(sym, int(cfg.get("data", {}).get("history_days", 800)))
        if df.empty:
            raise SystemExit(f"no cached bars for {sym}")
        df, _ = adjmod.back_adjust(df) if cfg.get("data", {}).get("adjust_splits") else (df, [])
        print(json.dumps(vcpmod.explain(df, cfg), indent=2))
        store.close()
        return 0

    out_dir = Path(args.out)
    series_dir = out_dir / "series"
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. universe -------------------------------------------------------
    if args.symbols:
        universe = [
            {"symbol": s.strip().upper(), "name": "", "exchange": ""}
            for s in args.symbols.split(",")
            if s.strip()
        ]
    else:
        universe = build_universe(cfg, ROOT / "cache" / "universe.json")
    log.info("universe: %d symbols", len(universe))

    benchmark = str(cfg.get("data", {}).get("benchmark", "SPY"))
    store = PriceStore(args.cache)

    # 2. prices ---------------------------------------------------------
    symbols = [r["symbol"] for r in universe]
    if not args.no_fetch:
        stats = update_prices(
            sorted({*symbols, benchmark}), store, cfg, force_full=args.force_full
        )
        log.info("fetch: %s", stats)
        # With every source down the cache still holds yesterday's prices, and
        # scanning those would republish old results stamped as new.
        if stats["ok"] < stats["total"] / 2:
            log.error("only %d of %d symbols updated - keeping the last good results",
                      stats["ok"], stats["total"])
            store.close()
            return 1
        store.prune(int(cfg.get("data", {}).get("history_days", 800)) + 60)

    adjust_splits = bool(cfg.get("data", {}).get("adjust_splits", False))
    bench_df = store.load(benchmark)
    if adjust_splits:
        bench_df, bench_splits = adjmod.back_adjust(bench_df)
        if bench_splits:
            log.info("benchmark %s back-adjusted for %d split(s)", benchmark, len(bench_splits))
    if bench_df.empty:
        log.error("no benchmark data for %s - beta and RS cannot be computed", benchmark)
        bench_close = pd.Series(dtype=float)
    else:
        bench_close = bench_df["close"]

    # 3. evaluate -------------------------------------------------------
    history_days = int(cfg.get("data", {}).get("history_days", 800))
    # The benchmark trades every session, so its last bar is the market's
    # newest session and the reference for judging a symbol stale.
    market_date = bench_df.index[-1] if not bench_df.empty else None
    rows: list[dict] = []
    # Raw RS scores for every symbol that loads, kept or not: "beats 90% of
    # all stocks" is only true if the ranking really is over all of them.
    rs_raw: dict[str, float] = {}
    rs_dv_days = int(cfg.get_path("stage2.rs_rank_dollar_volume_days") or 21)
    rs_min_dv = float(cfg.get_path("stage2.rs_rank_min_dollar_volume") or 0)
    errors = 0
    adjusted_symbols = 0
    for i, meta in enumerate(universe, start=1):
        sym = meta["symbol"]
        try:
            df = store.load(sym, history_days)
            if df.empty:
                continue
            # Detection only by default: see data.adjust_splits in config.yaml
            # for why inferring splits from price and volume is not safe.
            if adjust_splits:
                df, splits = adjmod.back_adjust(df)
            else:
                splits = adjmod.detect_splits(df)
            # Ranked only against names that can actually be traded. A field
            # that includes stocks turning over $100k a day puts spiking
            # microcaps in the top centile and pushes every real stock's
            # percentile down - a manual review of the top 45 by RS found 29
            # of them under $5M a day, several untradeable.
            if ind.dollar_volume(df, rs_dv_days, "mean") >= rs_min_dv:
                rs_raw[sym] = ind.rs_score(df["close"])
            if splits:
                adjusted_symbols += 1
                log.debug("%s: back-adjusted %d split(s): %s", sym, len(splits),
                          [(a.date, a.factor) for a in splits])
            row = evaluate_symbol(sym, meta.get("name", ""), meta.get("exchange", ""),
                                  df, bench_close, cfg, market_date)
            if row and row["bucket"] != "rejected":
                if splits:
                    # Reported so a suspect series is visible, not silently
                    # rewritten.
                    row["price_steps"] = [
                        {"date": a.date, "factor": a.factor} for a in splits
                    ]
                rows.append(row)
        except Exception as exc:  # noqa: BLE001 - one bad symbol must not stop the scan
            errors += 1
            log.debug("%s failed: %s", sym, exc)
        if i % 500 == 0:
            log.info("evaluated %d/%d (kept %d)", i, len(universe), len(rows))

    ratings = ind.rs_ratings(rs_raw)
    for r in rows:
        r["rs_rating"] = ratings.get(r["symbol"])

    order = {"ready": 0, "almost": 1, "watch": 2, "stage2": 3}
    rows.sort(key=lambda r: (order.get(r["bucket"], 9), -r.get("score", 0)))

    ready = [r for r in rows if r["bucket"] == "ready"]
    almost = [r for r in rows if r["bucket"] == "almost"]
    watch = [r for r in rows if r["bucket"] == "watch"]
    stage_only = [r for r in rows if r["bucket"] == "stage2"]

    ocfg = cfg.get("output", {})
    stage_only = stage_only[: int(ocfg.get("max_stage2_only", 600))]

    # 4. write ----------------------------------------------------------
    if series_dir.exists():
        shutil.rmtree(series_dir)
    series_dir.mkdir(parents=True, exist_ok=True)
    max_series = int(ocfg.get("max_series", 400))
    series_bars = int(ocfg.get("series_bars", 260))
    charted = (ready + almost + watch + stage_only)[:max_series]
    if charted and not args.no_fetch:
        profiles = fetch_profiles([r["symbol"] for r in charted], cfg)
        log.info("company profiles for %d/%d charted names", len(profiles), len(charted))
        for r in charted:
            found = profiles.get(r["symbol"], {})
            r["sector"] = found.get("sector")
            cap = found.get("market_cap")
            # Restated at the close the row shows, so the two always agree.
            if cap and found.get("price"):
                cap *= r["price"] / found["price"]
            r["market_cap"] = round(cap) if cap else None
    written = 0
    for row in charted:
        df = store.load(row["symbol"], history_days)
        if df.empty:
            continue
        payload_series = _series_payload(df, series_bars, cfg, bench_close)
        (series_dir / f"{row['symbol']}.json").write_text(
            json.dumps(payload_series, separators=(",", ":"))
        )
        # Contraction indices are positions in the full history; the chart only
        # receives the tail, so rebase them onto the series that ships with it.
        offset = len(df) - len(payload_series["c"])
        for c in row.get("vcp", {}).get("contractions", []):
            c["high_idx"] -= offset
            c["low_idx"] -= offset
            c["end_idx"] -= offset
        row["has_series"] = True
        written += 1

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "as_of": max((r["date"] for r in rows), default=None),
        "universe_size": len(universe),
        "counts": {
            "ready": len(ready),
            "almost": len(almost),
            "watch": len(watch),
            "stage2": len(stage_only),
            "errors": errors,
            "price_steps_flagged": adjusted_symbols,
        },
        "watch_reasons": summarise_reasons(watch),
        "almost_reasons": summarise_reasons(almost),
        # How many consolidations the detected bases actually have, so the cap
        # can be checked against reality rather than assumed.
        "contraction_counts": dict(sorted(Counter(
            (r.get("vcp") or {}).get("metrics", {}).get("contraction_count")
            for r in ready + almost + watch
            if (r.get("vcp") or {}).get("metrics", {}).get("contraction_count")
        ).items())),
        "config": {
            "max_risk_pct": cfg.get_path("risk.max_risk_pct"),
            "preferred_max_risk_pct": cfg.get_path("risk.preferred_max_risk_pct"),
            "min_reward_risk": cfg.get_path("risk.min_reward_risk"),
            "preferred_reward_risk": cfg.get_path("risk.preferred_reward_risk"),
            "benchmark": cfg.get_path("data.benchmark"),
            "quotes_url": cfg.get_path("output.quotes_url"),
            "min_rs_rating": cfg.get_path("stage2.min_rs_rating"),
            "early_stage2_max_bars": cfg.get_path("stage2.early_stage2_max_bars"),
            "preferred_rs_rating": cfg.get_path("stage2.preferred_rs_rating"),
            "min_contractions": cfg.get_path("vcp.min_contractions"),
            "final_depth_pct": [
                cfg.get_path("vcp.final_depth_min_pct"),
                cfg.get_path("vcp.final_depth_max_pct"),
            ],
            "dryup_ratio": cfg.get_path("vcp.dryup_ratio"),
            "preferred_contractions": cfg.get_path("vcp.preferred_contractions"),
            "preferred_base_bars": cfg.get_path("vcp.preferred_base_bars"),
            "preferred_first_depth_pct": cfg.get_path("vcp.preferred_first_depth_pct"),
            "preferred_final_depth_pct": cfg.get_path("vcp.preferred_final_depth_pct"),
            "preferred_shrink_factor": cfg.get_path("vcp.preferred_shrink_factor"),
            "min_dollar_volume": cfg.get_path("stage2.liquidity.min_dollar_volume"),
            "min_beta": cfg.get_path("stage2.beta.min_beta"),
            "min_market_cap": cfg.get_path("stage2.min_market_cap"),
        },
        "ready": ready,
        "almost": almost,
        "watch": watch,
        "stage2": [_thin_row(r) for r in stage_only],
    }
    (out_dir / "screen.json").write_text(json.dumps(payload, separators=(",", ":")))
    (out_dir / "meta.json").write_text(
        json.dumps(
            {
                "generated_at": payload["generated_at"],
                "as_of": payload["as_of"],
                "counts": payload["counts"],
                "watch_reasons": payload["watch_reasons"],
                "contraction_counts": payload["contraction_counts"],
                "elapsed_sec": round(time.time() - started, 1),
            },
            indent=2,
        )
    )
    store.close()

    log.info(
        "done in %.1fs - ready=%d almost=%d watch=%d stage2=%d series=%d errors=%d",
        time.time() - started, len(ready), len(almost), len(watch), len(stage_only), written, errors,
    )
    # How many Ts the detected bases actually have. Logged because it is the
    # quickest check that the consolidation threshold is set sensibly: the
    # reference bases carry three to five, and a distribution piling up at
    # seven or eight means wobbles are being counted as contractions.
    log.info("almost: %s", {r["symbol"]: r["vcp"]["missed"] for r in almost})
    log.info("contractions per base: %s", payload["contraction_counts"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
