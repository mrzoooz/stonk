import pandas as pd
import pytest
from pathlib import Path

from screener import vcp
from screener.config import load_config
from tests.synth import _bars, leg, stage2_vcp

CFG = load_config()


def build_base(t1_low=44.0, t2_low=48.6, t3_low=52.9, tail=54.4, last=54.5, seed=2):
    """A Stage 2 advance then three contractions, each above the last.

    Stepped, not a converging wedge: every rally clears the previous
    consolidation's high before the next one forms. That is the sequence the
    lectures teach - rise, consolidate, RISE, consolidate - and every worked
    example in them (Amgen, Dick's) steps its boxes upward. An earlier version
    of this fixture had the highs descending, which quietly encoded the
    opposite assumption into most of the suite.

    Defaults give depths of about 12%, 8.3% and 3.8%.
    """
    closes, vols = [], []

    def push(vals, vol):
        closes.extend(vals)
        vols.extend([vol] * len(vals))

    push(leg(20, 24, 120), 1_000_000)
    push(leg(24, 50, 200), 1_400_000)
    push(leg(50, t1_low, 18), 2_600_000)       # T1 off the 50 high
    push(leg(t1_low, 53, 15), 1_500_000)       # rally clears 50
    push(leg(53, t2_low, 12), 1_500_000)       # T2 off the 53 high
    push(leg(t2_low, 55, 10), 1_100_000)       # rally clears 53
    push(leg(55, t3_low, 8), 700_000)          # T3 off the 55 high
    push(leg(t3_low, tail, 7), 520_000)
    closes.append(last)
    vols.append(500_000)
    return _bars(closes, vols, wiggle=0.002, seed=seed)


def test_finds_three_shrinking_contractions():
    res = vcp.detect(build_base(), CFG)
    depths = [c.depth_pct for c in res.contractions]
    assert len(depths) == 3
    assert depths[0] > depths[1] > depths[2]
    assert depths[0] == pytest.approx(12, abs=2)
    assert depths[1] == pytest.approx(8.5, abs=2)
    assert depths[2] == pytest.approx(4, abs=1.5)


def test_volume_falls_across_contractions():
    res = vcp.detect(build_base(), CFG)
    vols = [c.avg_volume for c in res.contractions]
    assert vols[0] > vols[1] > vols[2]


def test_lows_are_non_decreasing_by_construction():
    res = vcp.detect(build_base(), CFG)
    lows = [c.low for c in res.contractions]
    assert lows == sorted(lows)


def test_highs_ascend_because_each_contraction_clears_the_last():
    """A new consolidation only starts once price is above the old range.

    This asserted the opposite until the lectures were checked against it: a
    base was allowed to have descending highs, which let a dip taken inside
    the previous range count as the next contraction. Every worked example in
    the course steps its consolidations upward.
    """
    res = vcp.detect(build_base(), CFG)
    highs = [c.high for c in res.contractions]
    assert highs == sorted(highs), highs
    assert len(set(highs)) == len(highs), "each contraction needs its own high"


def test_pivot_and_support_come_from_the_final_contraction():
    res = vcp.detect(build_base(), CFG)
    final = res.contractions[-1]
    assert res.metrics["pivot"] == pytest.approx(final.high, abs=1e-3)
    assert res.metrics["support"] == pytest.approx(final.low, abs=1e-3)


def test_risk_is_pivot_relative_to_the_stop_under_support():
    """The stop sits a fixed amount under the support line, and risk uses it.

    A stop exactly on the low is taken out by any wick that matches the prior
    low, so the buffer is part of the trade rather than a display detail - it
    has to be in the risk number too.
    """
    res = vcp.detect(build_base(), CFG)
    m = res.metrics
    buf = CFG["vcp"]["stop_buffer_dollars"]
    assert m["stop"] == pytest.approx(m["support"] - buf, abs=1e-6)
    expected = (m["pivot"] - m["stop"]) / m["pivot"] * 100
    assert m["risk_pct"] == pytest.approx(expected, abs=0.01)
    # Risk is now a shade wider than the consolidation's own depth.
    assert m["risk_pct"] > m["final_depth_pct"]


def test_tight_base_passes_and_wide_base_fails_the_risk_ceiling():
    tight = vcp.detect(build_base(), CFG)
    assert tight.passed, tight.reason
    assert tight.metrics["risk_pct"] <= CFG["risk"]["max_risk_pct"]

    wide = vcp.detect(build_base(t3_low=50.0, seed=5), CFG)
    assert not wide.passed
    assert "risk" in wide.reason


def test_a_broken_support_is_not_a_finished_consolidation():
    """If price undercuts the last low, that low was only a midpoint."""
    res = vcp.detect(build_base(tail=52.0, last=51.5), CFG)
    assert not res.passed


def test_a_stock_that_cleared_its_pivot_is_a_missed_entry_not_a_candidate():
    """The entry is the break above the pivot; a nightly screen sees it after
    the fact, so a stock already through it has to be excluded."""
    res = vcp.detect(build_base(tail=54.8, last=55.8), CFG)
    assert res.status == "broke_out"
    assert not res.passed
    assert "pivot already broken" in res.reason
    assert res.metrics["pivot_broken"] is True


def test_an_intraday_pierce_counts_even_if_it_closed_back_below():
    """A bar that traded through the pivot took the entry with it."""
    import pandas as pd

    df = build_base()
    base = vcp.detect(df, CFG)
    assert base.passed, base.reason
    pivot = base.metrics["pivot"]

    poked = df.copy()
    idx = poked.index[-1] + pd.Timedelta(days=1)
    # High clears the pivot, close settles under it.
    poked.loc[idx] = {"open": pivot * 0.99, "high": pivot * 1.01,
                      "low": pivot * 0.98, "close": pivot * 0.995,
                      "volume": float(poked["volume"].tail(50).mean())}
    res = vcp.detect(poked, CFG)
    assert res.metrics["distance_to_pivot_pct"] < 0, "closed below the pivot"
    assert res.status == "broke_out"
    assert not res.passed


def test_a_stock_still_under_its_pivot_stays_actionable():
    res = vcp.detect(build_base(), CFG)
    assert res.status == "actionable"
    assert res.metrics["pivot_broken"] is False
    assert res.metrics["high_since_support"] <= res.metrics["pivot"]
    assert res.passed, res.reason


def test_status_flags_an_extended_stock():
    res = vcp.detect(build_base(tail=54.9, last=68.0), CFG)
    assert res.status == "extended"
    assert not res.passed


def test_no_base_when_price_only_goes_straight_up():
    closes = leg(20, 120, 400)
    df = _bars(closes, [1_000_000] * len(closes), wiggle=0.001, seed=4)
    res = vcp.detect(df, CFG)
    assert not res.passed


def test_min_contractions_is_enforced():
    cfg = load_config()
    cfg["vcp"]["min_contractions"] = 5
    res = vcp.detect(build_base(), cfg)
    assert not res.passed
    assert "contraction" in res.reason


def test_short_history_is_rejected_cleanly():
    df = _bars(leg(10, 12, 20), [1_000] * 20)
    res = vcp.detect(df, CFG)
    assert not res.passed
    assert res.contractions == []


def _append_breakout(df, pivot, days=2, vol_multiple=3.2):
    """Extend a base with a textbook breakout: through the pivot on big volume."""
    import numpy as np
    import pandas as pd

    avg50 = float(np.mean(df["volume"].to_numpy()[-50:]))
    out = df.copy()
    for step in range(1, days + 1):
        px = pivot * (1 + 0.012 * step)
        idx = out.index[-1] + pd.Timedelta(days=1)
        out.loc[idx] = {"open": px * 0.995, "high": px * 1.005, "low": px * 0.99,
                        "close": px, "volume": avg50 * vol_multiple}
    return out


def test_dryup_survives_the_breakout_it_is_supposed_to_precede():
    """A breakout's own volume surge must not read as "no dry-up".

    Measuring dry-up over the trailing sessions rejected valid patterns at the
    exact moment they triggered, because the breakout volume landed inside the
    measurement window.
    """
    base = build_base()
    quiet = vcp.detect(base, CFG)
    assert quiet.passed, quiet.reason

    broken_out = vcp.detect(_append_breakout(base, quiet.metrics["pivot"]), CFG)
    # It is excluded for having already broken out - but never for dry-up,
    # which is the measurement this test is about.
    assert broken_out.status == "broke_out"
    assert "dry-up" not in broken_out.reason, broken_out.reason
    assert broken_out.metrics["volume_dryup_ratio"] < CFG["vcp"]["dryup_ratio"]


def test_dryup_is_stable_as_bars_are_added_after_the_pattern():
    """The reading describes the consolidation, so it must not drift with time."""
    base = build_base()
    before = vcp.detect(base, CFG).metrics["volume_dryup_ratio"]
    after = vcp.detect(
        _append_breakout(base, vcp.detect(base, CFG).metrics["pivot"]), CFG
    ).metrics["volume_dryup_ratio"]
    assert before == pytest.approx(after, rel=0.02)


def test_a_noisy_final_contraction_still_fails_the_dryup_check():
    """The check must keep rejecting patterns whose final T is not quiet."""
    import numpy as np

    df = build_base()
    res = vcp.detect(df, CFG)
    final = res.contractions[-1]
    loud = df.copy()
    col = loud.columns.get_loc("volume")
    loud.iloc[final.high_idx:final.low_idx + 1, col] *= 12
    out = vcp.detect(loud, CFG)
    assert not out.passed
    assert "dry-up" in out.reason


def test_recent_volume_is_reported_but_not_decisive():
    base = build_base()
    res = vcp.detect(_append_breakout(base, vcp.detect(base, CFG).metrics["pivot"]), CFG)
    # The trailing window is loud during a breakout...
    assert res.metrics["recent_volume_vs_50d"] > 1.0
    # ...but the contraction itself was quiet, and that is what decides.
    assert res.metrics["volume_dryup_ratio"] < CFG["vcp"]["dryup_ratio"]
    assert "dry-up" not in res.reason


def test_a_long_base_keeps_its_most_recent_contractions():
    """Walking must reach the present.

    The walk used to halt at a fixed count, so a base with many cycles was
    abandoned part-way and the "final" contraction - the one that supplies the
    pivot - came from the middle of the base instead of the end.
    """
    import numpy as np
    from tests.synth import _bars

    closes, vols = [], []
    closes.extend(leg(20, 40, 150))
    vols.extend([1_000_000] * 150)
    # Fifteen shrinking swings, far more than the old cap of twelve.
    level, swing = 40.0, 6.0
    for _ in range(15):
        closes.extend(leg(level, level - swing, 7))
        closes.extend(leg(level - swing, level + 0.2, 7))
        vols.extend([900_000] * 14)
        level += 0.2
        swing *= 0.88
    df = _bars(closes, vols, wiggle=0.001, seed=11)

    res = vcp.detect(df, CFG)
    assert res.contractions, "a base this busy must yield contractions"
    final = res.contractions[-1]
    # The final contraction has to sit at the end of the series, not mid-base.
    assert final.low_idx > len(df) - 40, (
        f"final contraction at bar {final.low_idx} of {len(df)} - walk stopped early"
    )
    assert res.metrics["pivot"] == pytest.approx(final.high, abs=1e-3)


def build_stepped_base(seed=21):
    """A VCP whose consolidations step *upward*, as in the training example.

    Highs ascend 70 -> 72 -> 74 while the pauses tighten 6.7% -> 6% -> 3.8%.
    Each consolidation forms above the previous one, after breaking out of it.
    """
    closes, vols = [], []

    def push(vals, vol):
        closes.extend(vals)
        vols.extend([vol] * len(vals))

    push(leg(40, 66, 220), 1_200_000)          # the prior advance
    # 1st consolidation: 70 -> 65.31 is 6.7%
    push(leg(66, 70.0, 10), 1_500_000)
    push(leg(70.0, 65.31, 12), 2_400_000)
    push(leg(65.31, 72.0, 14), 1_600_000)
    # 2nd: 72 -> 67.68 is 6.0%, and its high is ABOVE the first's
    push(leg(72.0, 67.68, 11), 1_500_000)
    push(leg(67.68, 74.0, 12), 1_100_000)
    # 3rd: 74 -> 71.19 is 3.8%, higher again and tighter
    push(leg(74.0, 71.19, 9), 700_000)
    push(leg(71.19, 73.6, 8), 520_000)
    closes.append(73.7)
    vols.append(500_000)
    return _bars(closes, vols, wiggle=0.0015, seed=seed)


def test_a_stepped_vcp_is_detected_even_though_its_highs_ascend():
    """Contraction is about the depth of each pause, not a fixed ceiling.

    Anchoring on the window's highest high imposed descending highs and
    collapsed any upward-stepping base into a single consolidation.
    """
    res = vcp.detect(build_stepped_base(), CFG)
    depths = [c.depth_pct for c in res.contractions]
    highs = [c.high for c in res.contractions]

    assert len(depths) == 3, f"expected three consolidations, got {depths}"
    assert highs == sorted(highs), f"highs should ascend here, got {highs}"
    assert depths[0] > depths[1] > depths[2], f"depths must tighten, got {depths}"
    assert depths[0] == pytest.approx(6.7, abs=1.2)
    assert depths[1] == pytest.approx(6.0, abs=1.2)
    assert depths[2] == pytest.approx(3.8, abs=1.2)


def test_lows_still_ascend_in_a_stepped_base():
    """The rule that survives in both shapes: no low is ever taken out again."""
    res = vcp.detect(build_stepped_base(), CFG)
    lows = [c.low for c in res.contractions]
    assert lows == sorted(lows), lows


def test_the_pivot_of_a_stepped_base_is_the_final_high():
    res = vcp.detect(build_stepped_base(), CFG)
    final = res.contractions[-1]
    assert res.metrics["pivot"] == pytest.approx(final.high, abs=1e-3)
    # The pivot must be the most recent high, not the tallest earlier one.
    assert res.metrics["pivot"] == pytest.approx(max(c.high for c in res.contractions), abs=1e-3)


def build_base_with_broken_intermediate_low(seed=31):
    """One consolidation containing a low that gets undercut.

    From the training material's Amgen example: price falls to A, bounces,
    then breaks below A, and only later reaches B and holds. A is "a mid-decline
    rest", not the end of anything - the whole stretch is a single consolidation
    whose low is B.
    """
    closes, vols = [], []

    def push(vals, vol):
        closes.extend(vals)
        vols.extend([vol] * len(vals))

    push(leg(45, 70.0, 200), 1_200_000)
    # --- consolidation 1: A is undercut, B holds -------------------------
    push(leg(70.0, 66.0, 8), 2_200_000)      # down to A = 66
    push(leg(66.0, 68.2, 6), 1_800_000)      # bounce off A
    push(leg(68.2, 64.0, 7), 2_000_000)      # breaks below A - still the same period
    push(leg(64.0, 67.0, 6), 1_700_000)      # bounce
    push(leg(67.0, 63.0, 7), 1_900_000)      # down to B = 63
    push(leg(63.0, 72.0, 18), 1_500_000)     # rebounds, never revisits B
    # --- consolidation 2 --------------------------------------------------
    push(leg(72.0, 68.4, 9), 1_100_000)
    push(leg(68.4, 71.5, 10), 700_000)
    closes.append(71.6)
    vols.append(600_000)
    return _bars(closes, vols, wiggle=0.0012, seed=seed)


def test_a_low_that_is_undercut_does_not_end_a_consolidation():
    """A and B belong to one consolidation; only B, which held, closes it."""
    res = vcp.detect(build_base_with_broken_intermediate_low(), CFG)
    lows = [round(c.low, 1) for c in res.contractions]

    assert len(res.contractions) == 2, f"expected two consolidations, got {lows}"
    # B (~63), not A (~66), is the first consolidation's low.
    assert res.contractions[0].low == pytest.approx(63.0, abs=0.6), lows
    assert all(abs(low - 66.0) > 1.0 for low in lows), f"A leaked in as a low: {lows}"
    # And its high is the peak that started the whole stretch, not the bounce.
    assert res.contractions[0].high == pytest.approx(70.0, abs=0.6)


def test_the_second_consolidation_starts_after_the_first_low_held():
    res = vcp.detect(build_base_with_broken_intermediate_low(), CFG)
    first, second = res.contractions
    assert second.high_idx > first.low_idx, "a new period begins only after the last one closed"
    assert second.low > first.low, "lows must ascend"
    assert second.depth_pct < first.depth_pct, "and the pattern must tighten"


def test_a_base_that_has_barely_formed_is_rejected():
    """Criterion 4: the pattern should run months, not days.

    A base a few sessions long also produces a degenerate target, because the
    measured move projects the base's own depth and there is almost none.
    """
    import pandas as pd

    df = build_base()
    # Keep only the tail: a base that starts a handful of bars ago.
    short = df.tail(280).copy()
    res = vcp.detect(short, CFG)
    if res.contractions:
        assert res.metrics["base_length_bars"] >= CFG["vcp"]["min_base_bars"] or not res.passed


def test_base_length_below_the_floor_fails_with_a_clear_reason():
    cfg = load_config()
    cfg["vcp"]["min_base_bars"] = 500          # nothing can satisfy this
    res = vcp.detect(build_base(), cfg)
    assert not res.passed
    assert "base only" in res.reason


def test_first_contraction_beyond_fifty_percent_is_rejected():
    """Criterion 2: past 50% the stock is still in stage 4, not basing."""
    cfg = load_config()
    cfg["vcp"]["max_first_depth_pct"] = 50.0
    deep = build_base(t1_low=24.0)
    res = vcp.detect(deep, cfg)
    if res.contractions and res.contractions[0].depth_pct > 50:
        assert not res.passed
        assert "stage 4 has not finished" in res.reason


def test_max_entry_is_a_fixed_step_above_the_pivot():
    """The entry ceiling is measured from the pivot, so the range is never empty.

    Deriving it from the stop and the risk allowance put the ceiling *below*
    the pivot whenever risk exceeded that allowance, which printed an
    impossible instruction: "buy above 224.31, up to 218.74".
    """
    res = vcp.detect(build_base(), CFG)
    m = res.metrics
    step = CFG["vcp"]["max_entry_above_pivot_pct"]
    assert m["max_entry"] == pytest.approx(m["pivot"] * (1 + step / 100), abs=1e-3)
    assert m["max_entry"] > m["pivot"], "there must be room above the pivot to fill"


def test_the_buy_range_is_never_empty_even_on_a_wide_base():
    """Whatever the risk, the ceiling stays above the pivot."""
    res = vcp.detect(build_base(t3_low=49.0), CFG)
    m = res.metrics
    if m.get("pivot") is not None:
        assert m["max_entry"] > m["pivot"], (m["max_entry"], m["pivot"], m["risk_pct"])


def test_preferred_levels_are_reported_separately_from_pass_fail():
    res = vcp.detect(build_base(), CFG)
    pref = res.metrics["preferred"]
    assert set(pref) == {"contractions", "base_length", "first_depth", "final_depth", "shrink"}
    assert all(isinstance(x, bool) for x in pref.values())
    # This fixture tightens 12.2% -> 8.5% -> 3.8%, so its worst step is 0.70 -
    # well short of the "at most half the last" ideal. Reported, not enforced:
    # the base still passes.
    assert res.metrics["worst_shrink_ratio"] == pytest.approx(0.70, abs=0.02)
    assert pref["shrink"] is False
    assert res.passed, res.reason


def test_a_base_that_truly_halves_each_time_meets_the_ideal():
    res = vcp.detect(build_base(t2_low=50.5, t3_low=53.6), CFG)
    if len(res.contractions) >= 2:
        ratios = [
            res.contractions[i].depth_pct / res.contractions[i - 1].depth_pct
            for i in range(1, len(res.contractions))
        ]
        assert res.metrics["preferred"]["shrink"] is (max(ratios) <= 0.5)


def test_a_shallow_wobble_between_consolidations_is_skipped_not_a_wall():
    """Reproduces NTRA: a five-day dip sat between two real consolidations.

    Raw cycles were 13.89% (288 -> 248), then 6.45% (326 -> 305), then 7.34%
    (343 -> 318). Walking back from the last, 7.34% is wider than 6.45%, so
    selection stopped there and reported a single consolidation - discarding
    the 13.89% base entirely and, with it, most of the measured move.
    """
    from screener.vcp import Contraction, _select_run

    def cyc(i, high, low, vol, hi_idx, lo_idx):
        depth = (high - low) / high * 100
        return Contraction(index=i, high_idx=hi_idx, low_idx=lo_idx,
                           high_date="", low_date="", high=high, low=low,
                           depth_pct=depth, bars=lo_idx - hi_idx + 1, avg_volume=vol)

    cycles = [
        cyc(1, 225.70, 204.16, 3.0e6, 10, 20),
        cyc(2, 227.90, 208.79, 2.8e6, 22, 30),
        cyc(3, 288.04, 248.03, 2.5e6, 40, 60),   # the real T1
        cyc(4, 326.03, 305.00, 2.2e6, 70, 75),   # five-day wobble
        cyc(5, 343.18, 318.00, 2.0e6, 85, 90),   # the real T2
    ]
    cfg = load_config()["vcp"]
    run = _select_run(cycles, cfg)
    depths = [round(c.depth_pct, 2) for c in run]

    assert len(run) >= 2, f"the 13.89% consolidation must survive, got {depths}"
    assert any(abs(d - 13.89) < 0.1 for d in depths), depths
    assert depths[-1] == pytest.approx(7.34, abs=0.05), "the final T still sets the pivot"
    # The wobble is part of the base too - it is shown, not deleted - and the
    # step that widens after it is marked as such.
    assert 6.45 in depths, depths
    assert [c.widened for c in run][-1] is True, "7.34% after 6.45% is a widening step"


def test_skipping_never_breaks_the_ascending_low_rule():
    """Skipping looks further back, so it must not pick up a lower structure."""
    res = vcp.detect(build_stepped_base(), CFG)
    lows = [c.low for c in res.contractions]
    assert lows == sorted(lows), lows


def _fake_cycles(rows):
    from screener.vcp import Contraction
    return [
        Contraction(index=i + 1, high_idx=i * 10, low_idx=i * 10 + 5,
                    high_date=d, low_date=d, high=h, low=l,
                    depth_pct=(h - l) / h * 100, bars=6, avg_volume=3e6 - i * 1e5)
        for i, (d, h, l) in enumerate(rows)
    ]


def test_kmx_keeps_the_consolidation_between_its_third_and_fourth_pause():
    """KMX's real cycles: the 8.06% pause must be part of the base.

    It was dropped because 7.83% is not <= 8.06% x 0.95 - a ratio of 0.971,
    rejected by a shrink factor stricter than "narrower than the last".
    """
    from screener.vcp import _select_run

    cycles = _fake_cycles([
        ("04-13", 49.44, 35.17), ("05-29", 45.43, 43.52), ("06-29", 54.51, 49.37),
        ("07-07", 52.51, 51.38), ("07-29", 61.15, 56.22), ("08-14", 60.84, 57.70),
        ("08-26", 65.28, 60.17),
    ])
    run = _select_run(cycles, load_config()["vcp"])
    depths = [round(c.depth_pct, 2) for c in run]
    assert 8.06 in depths and 7.83 in depths, depths
    assert depths[-1] == 7.83, "the newest consolidation still sets the pivot"
    # Consecutive: every cycle inside the base is present, in order.
    assert depths == sorted(depths, key=lambda d: depths.index(d))


def test_a_widening_pause_is_recorded_rather_than_ignored_or_fatal():
    """"Not a perfect VCP" - the run continues, the imperfection is reported."""
    from screener.vcp import _select_run

    cycles = _fake_cycles([
        ("07-06", 288.04, 248.03),   # 13.89%
        ("08-10", 326.03, 305.00),   #  6.45% - narrower than what follows
        ("08-27", 343.18, 318.00),   #  7.34%
    ])
    run = _select_run(cycles, load_config()["vcp"])
    assert [round(c.depth_pct, 2) for c in run] == [13.89, 6.45, 7.34]
    assert [c.widened for c in run] == [False, False, True]


def test_a_clean_base_reports_itself_as_perfect():
    res = vcp.detect(build_base(), CFG)
    assert res.metrics["perfect_vcp"] is True
    assert res.metrics["widening_pauses"] == []


def test_a_tiny_blip_between_consolidations_is_not_called_an_imperfection():
    """A 2% wobble between two 8% pauses is noise, not a widening step."""
    from screener.vcp import _select_run

    cycles = _fake_cycles([
        ("06-29", 54.51, 49.37),   # 9.43%
        ("07-07", 52.51, 51.38),   # 2.15% - far too small to be a consolidation
        ("07-29", 61.15, 56.22),   # 8.06%
    ])
    run = _select_run(cycles, load_config()["vcp"])
    # The blip is part of the sequence rather than hidden, and the step back up
    # to 8.06% after it is honestly marked as a widening one.
    assert [round(c.depth_pct, 2) for c in run] == [9.43, 2.15, 8.06]
    assert [c.widened for c in run] == [False, False, True]


def _c(idx, depth, vol, low):
    """A bare contraction for exercising the selection walk directly."""
    return vcp.Contraction(
        index=0, high_idx=idx * 10, low_idx=idx * 10 + 5,
        high_date=f"2025-0{idx}-01", low_date=f"2025-0{idx}-06",
        high=100.0, low=low, depth_pct=depth, bars=5, avg_volume=vol,
    )


def test_widening_and_volume_flags_are_reported_separately():
    """The two flags mean different things and are set independently.

    One says the base got looser, the other says it traded heavier; a
    consolidation can carry either, both, or neither.
    """
    cfg = load_config()["vcp"] | {"require_volume_contraction": True,
                                  "volume_shrink_factor": 1.0}
    # T3 is deeper than T2 (widens); T2 trades heavier than T1 (volume rose).
    cycles = [_c(1, 20.0, 500.0, 90.0), _c(2, 5.0, 900.0, 92.0),
              _c(3, 8.0, 800.0, 94.0)]
    run = vcp._select_run(cycles, cfg)

    assert [c.depth_pct for c in run] == [20.0, 5.0, 8.0]
    assert [c.widened for c in run] == [False, False, True]
    assert [c.volume_rose for c in run] == [False, True, False]


def test_rvmd_base_is_consecutive_and_bounded():
    """RVMD's real cycles: nothing between the base start and the pivot is hidden.

    The published chart showed a tidy 15.85 -> 15.05 -> 9.71 while the walk had
    actually found eleven consolidations and dropped seven of them, including
    the 9.2% July one that is plainly visible on the chart. The base is also
    bounded now: T1's high was 155.70 against a 224.31 pivot, 44% below it,
    which is a six-month advance rather than one base.
    """
    from screener.vcp import _select_run

    cycles = _fake_cycles([
        ("03-04", 102.00, 91.52), ("04-02", 101.00, 94.63),
        ("04-16", 155.70, 131.02), ("04-28", 150.00, 139.39),
        ("05-06", 151.43, 141.00), ("06-01", 166.50, 141.44),
        ("07-09", 193.82, 176.00), ("07-27", 194.56, 180.14),
        ("08-10", 208.76, 198.89), ("08-19", 220.34, 198.91),
        ("08-27", 224.31, 202.54),
    ])
    cfg = load_config()["vcp"] | {"require_volume_contraction": False}
    run = _select_run(cycles, cfg)
    depths = [round(c.depth_pct, 2) for c in run]

    # Every consolidation from the base start to the pivot, in order.
    assert depths == pytest.approx([9.2, 7.41, 4.73, 9.72, 9.71], abs=0.02), depths
    # The base stops where price ran away from it, not six months back.
    assert run[0].high_date.endswith("07-09"), run[0].high_date
    # And it is honestly not a VCP at the pivot: it tightened to 4.73% and
    # then blew back out to 9.72%.
    assert [c.widened for c in run] == [False, False, False, True, False]


def test_base_height_cap_keeps_a_genuine_base_intact():
    """Highs may ascend across a base - the cap only stops a whole advance.

    The reference chart steps 70 -> 72 -> 74 with depths 6.7 -> 6.0 -> 3.8;
    every high sits well inside 25% of the pivot, so nothing is cut.
    """
    from screener.vcp import _select_run

    cycles = _fake_cycles([
        ("01-06", 70.00, 65.31), ("02-10", 72.00, 67.68), ("03-12", 74.00, 71.19),
    ])
    cfg = load_config()["vcp"] | {"require_volume_contraction": False}
    run = _select_run(cycles, cfg)
    assert [round(c.depth_pct, 2) for c in run] == [6.7, 6.0, 3.8]
    assert all(c.widened is False for c in run)


def test_profit_targets_and_breakeven_are_measured_from_the_pivot():
    """Fixed percentage levels, plus the break-even trigger.

    The trigger is the same arithmetic as the entry ceiling - a fixed step
    above the pivot - so the two land on the same price. That is intended:
    buying at the pivot, the price at which you may no longer chase is also
    the price at which the stop comes up to your entry.
    """
    res = vcp.detect(build_base(), CFG)
    m = res.metrics
    pivot = m["pivot"]

    assert [t["pct"] for t in m["profit_targets"]] == CFG["risk"]["profit_targets_pct"]
    for t in m["profit_targets"]:
        assert t["price"] == pytest.approx(pivot * (1 + t["pct"] / 100), abs=1e-3)

    be = CFG["risk"]["breakeven_move_pct"]
    assert m["breakeven_trigger"] == pytest.approx(pivot * (1 + be / 100), abs=1e-3)
    assert m["breakeven_trigger"] == pytest.approx(m["max_entry"], abs=1e-6)
    # Every target sits above the point where the trade is already risk-free.
    assert all(t["price"] > m["breakeven_trigger"] for t in m["profit_targets"])


def test_a_shallow_wobble_is_not_counted_as_a_contraction():
    """Only significant pauses are Ts, which is what keeps bases at 3-5.

    With a flat 1% floor and a 3-bar swing, every brief dip qualified and a
    base a trader would mark with three Ts was published with seven.
    """
    import numpy as np
    import pandas as pd

    # Three real consolidations (~9%, ~6%, ~4%) with small wobbles between.
    legs = [
        np.linspace(100, 109, 12), np.linspace(109, 99.2, 10),   # -9.0%
        np.linspace(99.2, 103, 8), np.linspace(103, 101, 4),     #  -1.9% wobble
        np.linspace(101, 112, 12), np.linspace(112, 105.3, 10),  # -6.0%
        np.linspace(105.3, 108, 6), np.linspace(108, 106.5, 4),  #  -1.4% wobble
        np.linspace(106.5, 115, 12), np.linspace(115, 110.4, 9), # -4.0%
        np.linspace(110.4, 113, 8),
    ]
    close = np.concatenate(legs)
    idx = pd.date_range("2025-01-01", periods=len(close), freq="B")
    df = pd.DataFrame({"open": close, "high": close * 1.004, "low": close * 0.996,
                       "close": close, "volume": np.full(len(close), 1e6)}, index=idx)

    cfg = load_config()
    res = vcp.detect(df, cfg)
    depths = [round(c.depth_pct, 1) for c in res.contractions]
    assert len(depths) <= 4, f"wobbles are being counted as contractions: {depths}"
    assert all(d >= 3.0 for d in depths), depths


def test_a_dip_inside_the_previous_range_is_not_a_new_contraction():
    """The lecture's point A: a rest inside the box, not the next box.

    The sequence is rise -> consolidate -> RISE -> consolidate, and each
    consolidation tops out above the one before it. A pullback taken while
    price is still inside the previous range never escaped it, so it belongs
    to that consolidation however neatly its low holds.
    """
    from screener.vcp import _walk_cycles
    import numpy as np

    #        T1: 100 -> 88 (-12%).  Then a rally to only 96 - still under the
    #        100 high - and a dip to 90. That is point A. Then a real breakout
    #        to 110 and a dip to 101, which is the true second consolidation.
    highs, lows = [], []
    def leg(a, b, n):
        seg = np.linspace(a, b, n)
        highs.extend(seg * 1.002); lows.extend(seg * 0.998)
    leg(90, 100, 8); leg(100, 88, 8)        # T1
    leg(88, 96, 8);  leg(96, 90, 8)         # point A - inside T1's range
    leg(90, 110, 10); leg(110, 101, 8)      # real T2, after clearing 100
    leg(101, 106, 8)
    h = np.array(highs); l = np.array(lows)
    v = np.full(len(h), 1e6)
    d = [f"d{i}" for i in range(len(h))]

    got = _walk_cycles(h, l, v, d, 0, len(h) - 1, 5, 3, 3.0, True)
    peaks = [round(c.high, 1) for c in got]
    assert len(got) == 2, f"point A was counted as a contraction: {peaks}"
    assert peaks[0] > 99 and peaks[1] > 109, peaks

    # With the rule off, the midpoint rest comes back as a third contraction.
    loose = _walk_cycles(h, l, v, d, 0, len(h) - 1, 5, 3, 3.0, False)
    assert len(loose) > len(got)


# --- a T is its whole period, not just the fall -----------------------------

def _prices(name, until):
    df = pd.read_csv(Path(__file__).parent / "data" / f"{name}.csv", parse_dates=["date"], index_col="date")
    df["volume"] = df.pop("volume_k") * 1e3
    return df[:until]


def _extr(until):
    return _prices("extr", until)


def test_a_quick_fall_that_then_goes_sideways_is_a_t():
    """EXTR fell for two days from 34.28, then sat in that range until 12/29."""
    last = vcp.detect(_extr("2026-12-30"), CFG).contractions[-1]
    assert (last.index, last.high_date, last.low_date) == (2, "2026-12-18", "2026-12-22")
    assert (last.high, last.low, last.bars) == (34.28, 32.10, 6)


def test_a_t_ends_the_day_before_price_breaks_its_high():
    df = _extr("2026-12-30")
    last = vcp.detect(df, CFG).contractions[-1]
    assert str(df.index[last.end_idx])[:10] == "2026-12-28"
    assert df["high"].iloc[last.end_idx + 1] > last.high


def test_the_high_days_own_volume_is_not_part_of_the_dry_up():
    """12/18 traded 2.8x normal making the high; the days after it were quiet."""
    df = _extr("2026-12-30")
    res = vcp.detect(df, CFG)
    last = res.contractions[-1]
    assert last.avg_volume == pytest.approx(df["volume"].iloc[last.high_idx + 1:last.end_idx + 1].mean())
    assert res.metrics["volume_dryup_ratio"] < CFG["vcp"]["dryup_ratio"]


def test_support_is_the_lowest_price_even_when_the_fall_was_quick():
    """The old count could skip a fast low and settle on a later, higher one."""
    df = build_base()
    res = vcp.detect(df, CFG)
    for c in res.contractions:
        assert c.low == pytest.approx(df["low"].iloc[c.high_idx + 1:c.end_idx + 1].min())


# --- a T under way is the current T, even before its low has held -----------

def test_a_new_low_deepens_the_current_t_instead_of_erasing_it():
    """AXTA's T2 dipped from 36.31 to 36.23 on 12/31 and the screen fell back to
    T1, calling a pivot broken four weeks earlier a missed entry."""
    before = vcp.detect(_prices("axta", "2026-12-30"), CFG)
    after = vcp.detect(_prices("axta", "2026-12-31"), CFG)
    assert before.contractions[-1].low == 36.31 and not before.contractions[-1].forming
    last = after.contractions[-1]
    assert (last.index, last.high, last.high_date, last.low) == (2, 39.52, "2026-12-04", 36.23)
    assert last.forming and after.metrics["pivot"] == 39.52
    assert after.status == "actionable" and after.metrics["pivot_broken"] is False


def test_a_t_still_forming_is_never_ready():
    res = vcp.detect(_prices("axta", "2026-12-31"), CFG)
    assert "low_held" in res.missed and not res.passed


def test_no_new_t_while_price_is_still_making_highs():
    """EXTR closed 12/30 at a new high: broken out, and nothing forming yet."""
    res = vcp.detect(_extr("2026-12-30"), CFG)
    assert not res.contractions[-1].forming and res.metrics["pivot_broken"]
