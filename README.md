# Stage 2 + VCP Stock Screener

A free, phone-first screener for US stocks that applies Mark Minervini's Stage 2
trend template and then looks for a Volatility Contraction Pattern, reporting the
pivot, the stop-loss line, the risk percentage and the reward-to-risk ratio for
every setup it finds.

It runs as a scheduled GitHub Action and publishes a static, installable web app
to GitHub Pages. There is nothing to host and no API key to buy.

---

## First, an honest note about "every second, 24/7"

The screen is built on **daily** bars: 50/150/200-day moving averages, weekly
candles, and consolidations measured in weeks. None of those can change more
than once a day. The US market is also only open 9:30–16:00 ET on weekdays, so
there is no 24/7 data to react to.

Re-scanning ~6,000 tickers every second is also not something any free data
source will allow — you would be rate-limited within minutes.

So this runs **once per trading day, after the close**, and gives you the
complete picture the next morning: which stocks are in Stage 2, which have a
valid VCP, where the pivot is, and where the stop goes. The only thing that
genuinely moves intraday is whether price has crossed the pivot — and that is a
single number per stock that your broker or TradingView alert already watches
for free.

If you later want live intraday tracking of the shortlist, the cleanest free
route is your own free API key (Finnhub, Alpaca) held in the browser's local
storage, polling only the 10–40 names on the list. Ask and it can be added.

---

## Setup (about five minutes, once)

1. **Merge this branch into your default branch.** GitHub only runs `schedule:`
   workflows from the default branch — a nightly scan on a feature branch will
   never fire.
2. **Settings → Pages → Source: GitHub Actions.** The workflow deploys the app
   itself; you do not need a `gh-pages` branch.
3. **Actions → Nightly scan → Run workflow.** Start with `limit = 300` for a
   quick first run that proves the pipeline end to end (a couple of minutes).
   Then run it again with `limit = 0` for the full universe. The first full run
   backfills two years of history for every symbol and takes roughly 30–60
   minutes; later runs reuse the cache and take a few minutes.
4. **Open the Pages URL on your phone** (Actions run summary → `github-pages`
   environment) and add it to your home screen: Safari → Share → *Add to Home
   Screen*, or Chrome → ⋮ → *Add to Home screen*. It then behaves like an app,
   works offline from the last scan, and remembers your starred names.

Keep the repository **public** — public repos get unlimited GitHub Actions
minutes, so the whole thing stays free.

### Why this stays running

GitHub disables scheduled workflows after **60 days of repository inactivity**,
and Pages here is deployed from an artifact rather than a commit — so the
nightly runs would otherwise leave no trace in the repo and the schedule would
switch itself off after about two months, silently. Each run therefore records
its result to `state/last-scan.json` and commits it. That both keeps the cron
alive and gives you a history of when the scan last ran and what it found.

If you ever see the app's date going stale, check Actions first: GitHub emails
the repo owner before disabling a schedule, and re-enabling is one click.

---

## What the screen actually checks

### Stage 2 trend template

| # | Rule | Where it lives |
|---|------|----------------|
| 1 | 150MA is above the 200MA | `stage2.ma_mid`, `stage2.ma_long` |
| 2 | Both the 150MA and 200MA slope upward | `stage2.slope_lookback_days` (default: higher than 20 sessions ago) |
| 3 | Price is above both the 150MA and 200MA | — |
| 4 | Price > 50MA > 150MA > 200MA, stacked in order | `stage2.ma_short` |
| 5 | More up weeks than down weeks | `stage2.weekly_lookback_weeks` (52 weeks; a green week closes above its own open) |

### The TradingView filters, reproduced

| Filter | Setting |
|--------|---------|
| 1. Price > SMA50 | included in the stack check above |
| 2. SMA50 > SMA150 | included in the stack check above |
| 3. SMA150 > SMA200 | rule 1 above |
| 4. Market cap floor | `stage2.min_market_cap` — **currently 0 (off)**, per your choice to let dollar volume do the filtering |
| 5. Monthly volume × price > $900M | `stage2.liquidity.min_dollar_volume`, summed over 21 sessions |
| 6. Beta ≥ 1 over 1 year | `stage2.beta` — computed from 252 daily returns against SPY |

Every check is reported individually, so each stock's detail page shows exactly
which rules it passes and by how much.

### VCP

The brief defines a consolidation by how it *ends*: price drops to A and bounces;
if it later breaks below A, then A was only a midpoint; when it drops to B and
never goes below B again, that consolidation is complete and B is the stop-loss
reference.

The detector implements that rule directly, using nested extremes:

```
H1 = highest high in the base window
L1 = lowest low after H1      -> nothing after L1 is lower, by construction
H2 = highest high after L1    -> H2 <= H1, by construction
L2 = lowest low after H2      -> L2 >= L1, by construction
...
```

Each `(Hn, Ln)` pair is one complete T cycle. Because each low is the minimum of
everything that follows its high, no low in the sequence is ever undercut later —
which is exactly the condition the brief describes. The same construction forces
descending highs and ascending lows, i.e. the wedge shape of a VCP.

A low that is later undercut does not end anything. In the reference material's
Amgen example, price falls to A, bounces, then breaks below A, and only reaches
its holding low at B: A is "a mid-decline rest", and the whole stretch is a
single consolidation whose low is B. That falls straight out of the rule above -
A is not the minimum of what follows it, so it never qualifies.

Once price breaks a T's high and pulls back again, the new T is the current one
straight away, even while its low is too recent to count as held
(`vcp.min_bars_since_final_low`). It supplies the pivot, and keeps the stock out
of Ready until the low has held.

A T is the **whole** stretch from its high until price trades above that high
again, not just the fall to its low. Its length (`vcp.min_swing_bars`) and its
volume are measured over all of it; the high day's own volume is left out,
because it belongs to the rise that made the high.

What the screen then verifies is that the pattern is genuinely *contracting*:

- each T is narrower than the one before it (`vcp.contraction_shrink_factor`).
  A pause that is *wider* than the one after it does not end the base - the
  reference is explicit that this is "not a perfect VCP" rather than not a VCP,
  since after a shakeout the stock keeps rising and another shakeout may
  follow. The sequence continues past it and the base is reported as imperfect,
  in amber, rather than the imperfection being silently stepped over
- average volume falls from each T to the next (`vcp.require_volume_contraction`)
- the final T is tight — within `vcp.final_depth_min_pct`–`final_depth_max_pct`
- volume has dried up: the **final contraction's own** average volume is under
  85% of the 50-day average as it stood on that contraction's last day
  (`vcp.dryup_ratio`)
- the first contraction is under 50% deep (`vcp.max_first_depth_pct`) - a fall
  beyond that says stage 4 has not finished and this is not a base
- the base has run long enough to mean something (`vcp.min_base_bars`)
- the final low has held for at least a few sessions (`vcp.min_bars_since_final_low`)
- price is still near the pivot rather than extended away from it

### The trade levels

- **Pivot** = the high of the final contraction. This is the resistance line to
  break, and the buy trigger is a break above it on surging volume
  (`vcp.breakout_volume_multiple`, default 1.5× the 50-day average).
- **Support / stop** = the low of the final contraction — the low the pattern
  says should not be broken.
- **Risk** = `(pivot − support) / pivot`, capped at **5%** (`risk.max_risk_pct`).
- **Target** = the measured move: `pivot + (base high − base low)`.
- **Reward:risk** = `(target − pivot) / (pivot − support)`, minimum 3
  (`risk.min_reward_risk`).

> **A note on 4–8% versus 5% risk.** Because risk is defined as pivot-to-support,
> and the pivot and support are the two ends of the final contraction, the risk
> percentage *is* the final contraction's depth. A 5% risk ceiling therefore
> only admits final contractions of 5% or tighter — the bottom half of the 4–8%
> range in the brief. Setups whose shape is right but whose final T is 5–12% are
> not discarded: they land in the **Watch** tab with the reason shown. Raise
> `risk.max_risk_pct` to 8 if you would rather see them in **Ready**.

---

## The three tabs

- **Ready** — passes every Stage 2 rule, has a valid VCP, risk ≤ 5%, reward:risk
  ≥ 3, and price is in the buy zone. On most days this list is short or empty.
  That is the screen working, not a bug.
- **Almost** — still buyable, but short of Ready by one or two rules a chart can
  make up for (`almost.can_miss`): a last T still forming, no volume dry-up, a short base, or a deep T1.
  Everything else is non-negotiable. Each card says what is missing
- **Watch** — Stage 2 plus a real contraction structure, but one hard rule is not
  met yet (usually risk above 5%). The card states which.
- **Stage 2** — passes the trend template but has no valid base yet. This is your
  pool of candidates to keep an eye on.

Star any name to pin it to the ★ tab; stars are stored on your phone.

Each detail page carries the chart (candles, 50/150/200MAs, shaded T cycles,
pivot and stop lines), the trade plan, a position-size calculator, the
contraction table, and the full pass/fail checklist for both engines.

The chart can be **expanded** to fill the screen in place (no new tab, no
navigation - Escape or the close button returns you). The T price is in now is boxed in pink with its live depth, marked by the scan or not. Each consolidation band is labelled
with its depth, so the shrinking T1 -> T2 -> T3 sequence is readable without
cross-referencing the table.

It has two independent controls: **range** (Base / 3M / 6M / 1Y / 2Y) and
**interval** (daily or weekly candles).

**Base** frames the consolidations themselves, and expanding the chart selects
it automatically. On a stock that has run a long way, the base is a sliver at
the right-hand edge and unreadable at any wider range - and the long moving
averages make it worse, because including them in the vertical scale squashes
the price action into a fraction of the pane. In Base view the scale is fitted
to the candles and the pivot and stop levels; the 150 and 200MAs simply run off
the bottom, which is what the legend note says. Weekly is the view criterion 5 is
judged on - green weeks against red weeks - and it fits a whole base on a phone
screen. Weekly candles are aggregated in the browser from the same daily bars,
so switching costs no extra download.

One deliberate choice: on the weekly chart the moving averages remain the
*daily* 50/150/200 SMAs, sampled at each week's close. They are the lines the
Stage 2 template is actually judged on. Switching them to 50/150/200-*week*
averages would draw something the screen never tested.

---

### Required versus preferred

Several rules have a level that rejects and a level that is merely better. The
screen enforces the first and reports the second, so a setup that is admissible
but not ideal is visible as such rather than either hidden or presented as
equal:

| Rule | Rejected beyond | Preferred |
|------|-----------------|-----------|
| Risk (pivot to support) | 8% | 5% |
| Reward:risk | below 2 | 3 or better |
| Consolidations | fewer than 2 | 3 |
| Base duration | under 20 sessions | ~3 months (63) |
| First contraction | deeper than 50% | 30% |
| Final contraction | deeper than 8% | 5% |
| Each T versus the last | not narrower | at most half |

## Tuning

Everything is in [`config.yaml`](config.yaml); no code changes are needed. The
knobs you are most likely to want:

```yaml
risk:
  max_risk_pct: 5.0        # raise to 8 to match the 4-8% final-T range
  min_reward_risk: 3.0

stage2:
  min_market_cap: 0        # set 2_000_000_000 to restore the $2B floor
  liquidity:
    min_dollar_volume: 900000000

vcp:
  min_contractions: 2      # 3 is stricter and closer to textbook T1/T2/T3
  final_depth_max_pct: 12.0
  base_lookback_days: 130  # how far back a base may start
```

Market cap is currently off as a filter. Each listed name does show its market
value and what the company does, read from stockanalysis.com's company page at
the end of a scan (`screener/profile.py`), but only for names already picked.
Filtering on it would need that lookup for the whole universe first.

---

## Running it locally

```bash
pip install -r requirements.txt
python -m screener.run --limit 200 -v          # quick scan
python -m screener.run --symbols AAPL,NVDA,MSFT
python -m pytest                                # 28 tests, no network needed
python -m http.server 8000 --directory docs     # then open localhost:8000
```

`--no-fetch` reuses the local `cache/prices.sqlite` without touching the network.

## Layout

```
screener/
  universe.py    US common-stock list (NASDAQ Trader, SEC fallback)
  fetch.py       Stooq -> Yahoo daily bars, SQLite cache
  indicators.py  SMAs, slopes, weekly candles, beta, dollar volume
  stage2.py      the trend template and the TradingView filters
  vcp.py         contraction detection, pivot, support, risk, reward
  score.py       ranking
  run.py         orchestration and JSON output
docs/            the phone app (published to GitHub Pages)
tests/           synthetic-pattern tests for every engine
```

## Data sources

Daily bars and intraday quotes come from **stockanalysis.com**, with
**Nasdaq's public quote API** (`api.nasdaq.com`) as the backup for daily bars.
Nasdaq was the primary until 2026-12-17, when it began accepting connections
from GitHub's runners and never replying. The universe comes from the NASDAQ Trader
symbol directory, with the SEC ticker file as backup. All free, none requiring
an API key or an account.

Two notes worth keeping, both established by running `tools/probe_sources.py`
on a real runner rather than by assumption:

- **Stooq and Yahoo do not work from CI.** Stooq answers every request with a
  JavaScript browser challenge, on `.com` and `.pl` alike. Yahoo returns
  `429 Too Many Requests` in 200ms for GitHub's IP ranges, with or without
  browser headers and cookie priming. Neither is a rate limit that backing off
  will solve, so neither is used.
- **Nasdaq splits its universe by asset class.** `assetclass=stocks` returns an
  empty table for an ETF rather than an error, so an empty result is retried as
  `assetclass=etf`. The SPY benchmark needs this, and without it beta and
  relative strength silently fail for every stock.

**Splits are detected and reported, not corrected.** The feed is unadjusted, so a split leaves a step
change in the series: prices before it sit at the old scale. Left alone, a
split 100 sessions ago moves a 200-day average by about 45% and breaks five of
the Stage 2 checks, reads as a huge fake contraction, and inverts beta. Correcting this automatically turned out to be unsafe, and the attempt is
worth recording. A split and a stock that halves on bad news move price by the
same factor on elevated volume; price and volume alone cannot separate them.
Checked against an independent source, HTCO's 2025-03-24 halving (47.00 ->
23.50) still steps in that source's *adjusted* close - so it was a real 50%
fall - yet the detector had rescaled it, fabricating a smooth chart for a stock
that crashed.

The two errors are not symmetric. A missed split makes a stock **fail** the
screen: you lose a candidate. A fabricated adjustment can make a **collapsed
stock pass** it. So `data.adjust_splits` defaults to false: steps are detected
and reported on the row as `price_steps`, and nothing is rewritten.
`tools/audit_data.py` lists what was found - on a recent run, 25 of ~6,000
symbols carried split-shaped steps, of which 7 met the stricter bar.

stockanalysis.com's close appears to be split-adjusted, and it is now the
primary source, but a nightly top-up only rewrites the last six months. Bars
older than that keep whatever scale they were first stored at until a scan is
run with `force_full`.

A source that fails eight times running, hangs included, is paused and then
retired for the rest of the scan. If most symbols cannot be updated from any
source the scan stops and the last good results stay up. Re-run the **Probe data sources** workflow if a source ever
appears to break; it prints exactly what each one returns.

---

*This is a screening tool, not investment advice. It reports what the rules say;
the decisions are yours.*
