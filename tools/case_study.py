"""Replay the screener on one stock, day by day, as it would have run then.

    CASE_SYMBOL=NTSK CASE_FROM=2026-11-02 CASE_TO=2026-12-08 python -m tools.case_study

Each day is judged only on bars up to and including that day.
"""
from __future__ import annotations

import os
from datetime import date, timedelta

import requests

from screener import indicators as ind
from screener import stage2, vcp
from screener.config import load_config
from screener.fetch import fetch_stockanalysis


def load(symbol: str):
    import pandas as pd
    f = fetch_stockanalysis(requests.Session(), symbol, date.today() - timedelta(days=800), 15)
    return f.assign(date=pd.to_datetime(f["date"])).set_index("date").sort_index()


def main() -> int:
    sym = os.environ.get("CASE_SYMBOL") or "NTSK"
    lo, hi = os.environ.get("CASE_FROM") or "2026-11-02", os.environ.get("CASE_TO") or "2026-12-08"
    cfg = load_config(None)
    df, spy = load(sym), load("SPY")
    print(f"=== {sym}: {len(df)} bars {df.index[0]:%Y-%m-%d}..{df.index[-1]:%Y-%m-%d}")

    print("=== bars  date,open,high,low,close,vol(k),ma50,ma150,ma200,atr%")
    mas = {n: ind.sma(df["close"], n) for n in (50, 150, 200)}
    for i in range(max(0, len(df) - 190), len(df)):
        r, d = df.iloc[i], df.index[i]
        print(f"B {d:%y-%m-%d},{r.open:.2f},{r.high:.2f},{r.low:.2f},{r.close:.2f},{r.volume/1e3:.0f},"
              + ",".join(f"{mas[n].iloc[i]:.2f}" for n in mas) + f",{ind.atr_pct(df.iloc[:i+1]):.2f}")

    print("=== replay")
    for d in df.index[(df.index >= lo) & (df.index <= hi)]:
        past = df[df.index <= d]
        st = stage2.evaluate(past, cfg, spy[spy.index <= d]["close"])
        res = vcp.detect(past, cfg)
        fails = [f"{c.key}({c.detail})" for c in st.checks if not c.passed]
        ts = " | ".join(f"T{c.index} {c.high_date[5:]} {c.high:.2f}>{c.low_date[5:]} {c.low:.2f} "
                        f"{c.depth_pct:.1f}%" for c in res.contractions)
        print(f"{d:%m-%d} close {past['close'].iloc[-1]:.2f} bars={len(past)} "
              f"S2 {'ok' if st.passed else 'FAIL ' + '; '.join(fails)}")
        print(f"      VCP {res.status} passed={res.passed} {res.reason}  [{ts}] "
              f"dry={res.metrics.get('volume_dryup_ratio')} raw={len(res.raw_cycles)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
