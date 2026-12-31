"""Would a rule change have helped? Replays the screen over the cached history.

Every stock, every session, judged only on bars up to that day, then
followed forward: bought at the pivot if it trades there within 10 sessions
(never more than 5% above it), sold at the stop, at +20%, or after 40 sessions.

Limits: today's list of stocks, so names since delisted are missing, and about
a year of one market. Good for comparing rules, not for promising returns.
"""
from __future__ import annotations

import copy
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from screener import adjust, vcp
from screener import indicators as ind
from screener.config import ROOT, load_config
from screener.fetch import PriceStore

CFG = load_config(None)
DB = ROOT / "cache" / "prices.sqlite"
HOLD, WAIT = 40, 10


def variant(**kw):
    c = copy.deepcopy(CFG)
    for path, val in kw.items():
        sec, key = path.split("__")
        c[sec][key] = val
    return c


# name -> (config, which up-week rule)
def tier(soft=(), most=9, risk=8.0, rr=0.0, dry=9.0):
    """Names missing only `soft` rules, at most `most` of them."""
    def ok(res):
        m = res.metrics
        return (res.status == "actionable" and set(res.missed) <= set(soft) and len(res.missed) <= most
                and m["risk_pct"] <= risk and (m["reward_risk"] or 0) >= rr
                and (m["volume_dryup_ratio"] or 0) <= dry)
    return ok


NOLIMIT = variant(vcp__min_swing_bars=1)
WIDE = variant(vcp__min_swing_bars=1, risk__max_risk_pct=10.0, vcp__final_depth_max_pct=10.0)
SOFT = ("dry_up", "base_length", "first_depth")
# name -> (config, which names it keeps)
VARIANTS = {
    "today's rules": (variant(), tier()),
    "no 5-day limit": (NOLIMIT, tier()),
    "may miss: dry-up": (NOLIMIT, tier(["dry_up"])),
    "  dry-up, but under 1.0x": (NOLIMIT, tier(["dry_up"], dry=1.0)),
    "may miss: base length": (NOLIMIT, tier(["base_length"])),
    "may miss: T1 depth": (NOLIMIT, tier(["first_depth"])),
    "may miss: R:R, 1.5+": (NOLIMIT, tier(["reward_risk"], rr=1.5)),
    "may miss: R:R, any": (NOLIMIT, tier(["reward_risk"])),
    "may miss: 2 Ts (+R:R)": (NOLIMIT, tier(["contractions", "reward_risk"])),
    "risk up to 10%": (WIDE, tier(risk=10.0)),
    "any 2 of volume/length/T1": (NOLIMIT, tier(SOFT, 2)),
    "  same + R:R 1.5+": (NOLIMIT, tier(SOFT + ("reward_risk",), 2, rr=1.5)),
}


def follow(o, h, l, c, i, pivot, stop):
    """Return in % and R from buying the breakout, or None if never bought."""
    n = len(c)
    for j in range(i + 1, min(i + 1 + WAIT, n)):
        if h[j] > pivot:
            if o[j] > pivot * 1.05:
                return None
            entry = max(o[j], pivot)
            break
        if l[j] < stop:
            return None
    else:
        return None
    risk = entry - stop
    out = c[min(j + HOLD, n - 1)]
    if c[j] < stop:
        out = c[j]
    else:
        for k in range(j + 1, min(j + 1 + HOLD, n)):
            if l[k] < stop:
                out = min(o[k], stop)
                break
            if h[k] >= entry * 1.2:
                out = max(o[k], entry * 1.2)
                break
    return (out / entry - 1) * 100, (out - entry) / risk


def study(symbols):
    store = PriceStore(DB)
    spy = store.load("SPY")["close"]
    picks, gaps = [], []
    seen = defaultdict(set)
    stat = defaultdict(int)
    for sym in symbols:
        df = store.load(sym, 800)
        if len(df) < 262 or adjust.detect_splits(df):
            continue
        c = df["close"]
        m50, m150, m200 = (ind.sma(c, k) for k in (50, 150, 200))
        dv = (c * df["volume"]).rolling(21).sum()
        ok = ((c > m50) & (m50 > m150) & (m150 > m200) & (m150 > m150.shift(20))
              & (m200 > m200.shift(20)) & (dv >= 9e8) & (c >= 5)).to_numpy()
        o, h, l, cl, v = (df[k].to_numpy(float) for k in ("open", "high", "low", "close", "volume"))
        v50 = df["volume"].rolling(50).mean().shift(1).to_numpy()
        for i in range(259, len(df)):
            # An earnings-style gap: up 8%+ at the open, 3x volume, strong close.
            if (i + 1 < len(df) and dv.iloc[i] >= 9e8 and cl[i] >= 5 and o[i] >= cl[i - 1] * 1.08
                    and v[i] >= 3 * v50[i] and cl[i] >= o[i] and cl[i] > m50.iloc[i] > m200.iloc[i]):
                entry, stop, out = o[i + 1], l[i], cl[min(i + 1 + HOLD, len(df) - 1)]
                if entry > stop:
                    for k in range(i + 1, min(i + 1 + HOLD, len(df))):
                        if l[k] < stop:
                            out = min(o[k], stop) if k > i + 1 else stop
                            break
                        if h[k] >= entry * 1.2:
                            out = max(entry * 1.2, o[k]) if k > i + 1 else entry * 1.2
                            break
                    gaps.append((sym, str(df.index[i])[:10], (out / entry - 1) * 100,
                                 (out - entry) / (entry - stop), (entry - stop) / entry * 100, bool(ok[i])))
            if not ok[i]:
                continue
            past = df.iloc[: i + 1]
            if not ind.beta(past["close"], spy[spy.index <= df.index[i]], 252) >= 1:
                continue
            up, dn = ind.up_down_weeks(past, 52)
            up2, dn2 = ind.up_down_weeks(past, 26)
            weeks = {"52": up > dn, "26": up2 > dn2, "none": True}
            stat["stage2 days"] += 1
            stat["fail only 52-week count"] += not weeks["52"]
            atr = ind.atr_pct(past)
            stat["atr so high Ready is impossible"] += atr * 1.5 > 8
            j = min(i + HOLD, len(df) - 1)
            stat["fwd n"] += 1
            stat["fwd sum"] += (cl[j] / cl[i] - 1) * 100
            if not weeks["52"]:
                continue
            seen_cfg = {}
            for name, (cfg, keep) in VARIANTS.items():
                if id(cfg) not in seen_cfg:
                    seen_cfg[id(cfg)] = vcp.detect(past, cfg)
                res = seen_cfg[id(cfg)]
                if not res.contractions or not keep(res):
                    continue
                key = (sym, res.metrics["pivot_date"])
                if key in seen[name]:
                    continue
                seen[name].add(key)
                got = follow(o, h, l, cl, i, res.metrics["pivot"], res.metrics["stop"])
                picks.append((name, sym, str(df.index[i])[:10], res.metrics["risk_pct"], atr, got,
                              res.metrics["pivot_date"],
                              res.contractions[-1].end_idx - res.contractions[-1].high_idx + 1))
    store.close()
    return picks, gaps, dict(stat)


def line(label, n, rows):
    if not rows:
        return f"{label:28} found {n:4}  bought    0"
    pct, r = np.array([x[0] for x in rows]), np.array([x[1] for x in rows])
    se = r.std() / np.sqrt(len(r))
    return (f"{label:28} found {n:4}  bought {len(rows):4}  won {100 * (pct > 0).mean():3.0f}%  "
            f"hit+20 {100 * (pct >= 19.9).mean():3.0f}%  avg {pct.mean():+5.1f}%  avgR {r.mean():+5.2f} (+/-{2 * se:.2f})")


def main():
    store = PriceStore(DB)
    syms = [s for s in store.last_dates() if s != "SPY"]
    spy = store.load("SPY")["close"]
    store.close()
    picks, gaps, stat = [], [], defaultdict(float)
    with ProcessPoolExecutor(4) as pool:
        for p, g, s in pool.map(study, [syms[k::32] for k in range(32)]):
            picks += p
            gaps += g
            for k, x in s.items():
                stat[k] += x
    print(f"=== study: {len(syms)} symbols, screened {spy.index[259]:%Y-%m-%d}..{spy.index[-1]:%Y-%m-%d}")
    n = stat["stage2 days"]
    print(f"stage 2 stock-days {n:.0f}; blocked only by the 52-week count "
          f"{100 * stat['fail only 52-week count'] / n:.0f}%; too volatile to ever be Ready "
          f"{100 * stat['atr so high Ready is impossible'] / n:.0f}%")
    print(f"any stage 2 stock held 40 sessions: {stat['fwd sum'] / stat['fwd n']:+.1f}%; "
          f"SPY {((spy.shift(-40) / spy - 1).iloc[259:].mean()) * 100:+.1f}%")
    base = {(p[1], p[6]) for p in picks if p[0] == "no 5-day limit"}
    for name in VARIANTS:
        mine = [p for p in picks if p[0] == name]
        print(line(name, len(mine), [p[5] for p in mine if p[5]]))
        extra = [p for p in mine if (p[1], p[6]) not in base]
        if name != "today's rules":
            print("   " + line("only the added ones", len(extra), [p[5] for p in extra if p[5]]))
    print(line("gap 8%+ on 3x volume", len(gaps), [(g[2], g[3]) for g in gaps]))
    s2 = [g for g in gaps if g[5]]
    print(line("  ...already in stage 2", len(s2), [(g[2], g[3]) for g in s2]))
    if gaps:
        print(f"   gap entries: median risk to the gap day's low {np.median([g[4] for g in gaps]):.1f}%")
    for name in VARIANTS:
        lens = [p[7] for p in picks if p[0] == name]
        print(f"{name:28} final T sessions: median {np.median(lens) if lens else 0:.0f}, "
              f"longest {max(lens, default=0)}; first-half/second-half avgR", *[
              f"{np.mean(x):+.2f}(n{len(x)})" if (x := [p[5][1] for p in picks if p[0] == name and p[5]
                                                       and (p[2] < mid) == h]) else "-"
              for mid in [str(spy.index[259 + (len(spy) - 259) // 2])[:10]] for h in (True, False)])
    print("NTSK:", [p for p in picks if p[1] == "NTSK"], [g for g in gaps if g[0] == "NTSK"])


if __name__ == "__main__":
    main()
