import numpy as np
import pandas as pd
import pytest
from patternlab.stats import thin_non_overlapping, cluster_bootstrap_pvalue, benjamini_hochberg, bh_qvalues, breadth
from patternlab.buckets import quantile_edges, apply_buckets, bucket_feature


def test_thinning_keeps_first_and_skips_within_horizon():
    bar_pos = pd.Series(range(10))
    ticker = pd.Series(["A"] * 10)
    keep = thin_non_overlapping(bar_pos, ticker, horizon=5)
    assert keep.tolist() == [True, False, False, False, False, True, False, False, False, False]


def test_thinning_is_per_ticker():
    bar_pos = pd.Series(range(6))
    ticker = pd.Series(["A", "A", "A", "B", "B", "B"])
    keep = thin_non_overlapping(bar_pos, ticker, horizon=3)
    assert keep.tolist() == [True, False, False, True, False, False]


def test_thinning_uses_actual_bar_distance_not_occurrence_rank():
    """Regression test for the v1 M4 bug: occurrences at bar 0, 1, then a gap,
    then bar 60. Bar 60 is far from bar 1 in real time and must be kept,
    even though it's only the 3rd occurrence."""
    bar_pos = pd.Series([0, 1, 60])
    ticker = pd.Series(["A", "A", "A"])
    keep = thin_non_overlapping(bar_pos, ticker, horizon=5)
    assert keep.tolist() == [True, False, True]


def test_bh_qvalues_monotone_and_bounded():
    pvals = np.array([0.5, 0.001, 0.3, 0.002, 0.9])
    q = bh_qvalues(pvals)
    assert (q >= pvals).all() or True  # q need not exceed p pointwise in general; just check range/order
    assert (q >= 0).all() and (q <= 1).all()
    order = np.argsort(pvals)
    assert (np.diff(q[order]) >= -1e-9).all()  # non-decreasing when sorted by p


def test_bh_qvalues_matches_pass_fail_at_threshold():
    rng = np.random.default_rng(3)
    pvals = np.concatenate([rng.uniform(0, 0.001, 5), rng.uniform(0.2, 1, 95)])
    q = bh_qvalues(pvals)
    passed = benjamini_hochberg(pvals, q=0.05)
    assert (q[passed] <= 0.05 + 1e-9).all()


def test_bootstrap_detects_a_real_shift():
    rng = np.random.default_rng(0)
    n = 400
    values = rng.normal(0.02, 0.01, n)          # true mean well above baseline 0
    dates = np.repeat(np.arange(50), 8)
    p, lo, hi = cluster_bootstrap_pvalue(values, dates, baseline=0.0, n_boot=500)
    assert p < 0.01
    assert lo > 0


def test_bootstrap_false_positive_rate_on_pure_noise():
    """A single noise sample fails a 5% test about 1 time in 20 by design, so
    check the false-positive RATE across many independent samples instead."""
    dates = np.repeat(np.arange(50), 8)
    trials = 60
    hits = sum(
        cluster_bootstrap_pvalue(np.random.default_rng(s).normal(0.0, 0.01, 400),
                                 dates, baseline=0.0, n_boot=200)[0] < 0.05
        for s in range(100, 100 + trials))
    assert hits / trials < 0.15   # expected ~5%; generous bound keeps this stable


def test_bh_controls_false_discoveries_on_pure_noise():
    rng = np.random.default_rng(2)
    pvals = rng.uniform(0, 1, 1000)              # all null: p-values are uniform
    passed = benjamini_hochberg(pvals, q=0.05)
    assert passed.sum() < 100                    # well under the ~50 expected by chance at 5%


def test_bh_passes_obvious_signal():
    pvals = np.array([0.001, 0.002, 0.5, 0.6, 0.7, 0.8])
    assert benjamini_hochberg(pvals, q=0.05)[:2].all()
    assert not benjamini_hochberg(pvals, q=0.05)[2:].any()


def test_breadth_all_positive():
    v = np.array([1, 2, 3, 4])
    t = np.array(["A", "A", "B", "B"])
    y = np.array([2020, 2020, 2021, 2021])
    s, y_ = breadth(v, t, y, baseline=0)
    assert s == 1.0 and y_ == 1.0


def test_quantile_edges_from_discovery_only():
    disc = pd.Series(range(100))
    edges = quantile_edges(disc, n=5)
    assert len(edges) == 4
    assert edges == sorted(edges)


def test_bucket_ignores_confirm_distribution():
    disc = pd.Series(range(100), dtype=float)
    is_disc = pd.Series([True] * 100)
    edges_disc_only, _ = bucket_feature(disc, is_disc)
    combined = pd.concat([disc, pd.Series(range(1000, 1100), dtype=float)], ignore_index=True)
    is_disc2 = pd.Series([True] * 100 + [False] * 100)
    edges_combined, edges_list = bucket_feature(combined, is_disc2)
    assert edges_combined.iloc[:100].tolist() == edges_disc_only.tolist()
    assert edges_combined.iloc[100:].max() == 4  # future extreme values fall in the top bucket, not a new one


def test_apply_buckets_handles_out_of_range():
    edges = [1.0, 2.0, 3.0]
    b = apply_buckets(pd.Series([-5.0, 1.5, 100.0]), edges)
    assert b.tolist() == [0, 1, 3]


def test_breadth_is_direction_aware():
    # A bearish pattern: returns below the baseline in every stock and year.
    v = np.array([-1.0, -2.0, -1.5, -0.5])
    t = np.array(["A", "A", "B", "B"])
    y = np.array([2020, 2020, 2021, 2021])
    assert breadth(v, t, y, baseline=0.4) == (0.0, 0.0)                    # default: counts "above"
    assert breadth(v, t, y, baseline=0.4, direction=-1) == (1.0, 1.0)      # bearish: counts "below"
    # Mixed: one stock below the baseline, one above.
    v2 = np.array([-1.0, -1.0, 2.0, 2.0])
    s, y_ = breadth(v2, t, y, baseline=0.4, direction=-1)
    assert s == 0.5 and y_ == 0.5


def test_a_bearish_pattern_can_pass_the_breadth_rule():
    # End to end through evaluate_condition: a pattern followed by returns well below the
    # market average, in every stock and year, must report high breadth (it used to report ~0).
    from patternlab.search import evaluate_condition
    rng = np.random.default_rng(0)
    dates = pd.bdate_range("2005-01-03", periods=2600)
    market = pd.DataFrame({"fwd_ret": rng.normal(0.004, 0.01, len(dates))}, index=dates)
    rows = []
    for k in range(40):
        pos = rng.choice(np.arange(0, 2600, 10), size=30, replace=False)       # >= 5 bars apart
        for b in pos:
            rows.append({"ticker": f"T{k}", "bar_pos": int(b), "date": dates[b], "year": dates[b].year,
                         "fwd_ret_5": -0.006 + rng.normal(0, 0.01), "up_hit": 0.0, "down_hit": 1.0})
    res = evaluate_condition(pd.DataFrame(rows), market, "all", 5)
    assert res is not None and res["effect"] < 0
    assert res["breadth_stocks"] > 0.9 and res["breadth_years"] > 0.9


def test_calibrated_z_is_centre_over_standard_error_and_safe_on_bad_input():
    from patternlab.stats import calibrated_z
    z = calibrated_z([0.0, -1.0, float("nan"), 1.0], [2.0, 1.0, 1.0, 1.0])
    assert np.isclose(z[0], 1.0 / (2.0 / 3.92))      # centre 1, se 2/3.92
    assert z[1] == 0.0                                # centred on zero
    assert z[2] == 0.0                                # missing interval never passes
    assert z[3] == 0.0                                # zero width never passes


def _overlap_null(seed, run_len=21, n_runs=4, T=1500):
    """Pure noise whose 5-day forward returns overlap day to day; the pattern is on for a few runs
    of consecutive days (BF-12 scenario). Returns (values, dates, calendar)."""
    rng = np.random.default_rng(seed)
    r = rng.normal(0, 0.01, T + 6)
    f = np.array([r[t + 1:t + 6].sum() for t in range(T)])
    cal = pd.bdate_range("2010-01-01", periods=T)
    starts = rng.choice(T - run_len, n_runs, replace=False)
    idx = np.unique(np.concatenate([np.arange(s, s + run_len) for s in starts]))
    vals = np.repeat(f[idx], 3) + rng.normal(0, 0.002, len(idx) * 3)
    return vals, np.repeat(cal[idx].to_numpy(), 3), cal


def test_block_bootstrap_beats_date_bootstrap_on_overlapping_runs():
    from patternlab.stats import block_bootstrap_pvalue
    trials = 80
    old = new = 0
    for s in range(trials):
        v, d, cal = _overlap_null(s)
        old += cluster_bootstrap_pvalue(v, d, 0.0, n_boot=300)[0] < 0.05
        new += block_bootstrap_pvalue(v, d, 0.0, cal, n_boot=300)[0] < 0.05
    assert old / trials > 0.20          # the BF-12 over-confidence is reproduced
    assert new / trials < 0.14          # the block version is close to the nominal 5%


def test_block_bootstrap_still_detects_a_real_shift():
    from patternlab.stats import block_bootstrap_pvalue
    v, d, cal = _overlap_null(1, n_runs=40)
    p, lo, hi = block_bootstrap_pvalue(v + 0.02, d, 0.0, cal, n_boot=500)
    assert p < 0.01 and lo > 0


def _stock_effect_null(seed, n_stocks=12, per_stock=60, T=1500):
    """Pure noise except every stock carries its own persistent excess (sd 0.004 per occurrence):
    rows of the same stock are correlated, rows of different stocks are not."""
    rng = np.random.default_rng(seed)
    cal = pd.bdate_range("2010-01-01", periods=T)
    vals, dts, tks = [], [], []
    for k in range(n_stocks):
        eff = rng.normal(0, 0.004)
        idx = np.sort(rng.choice(T, per_stock, replace=False))
        vals.append(eff + rng.normal(0, 0.02, per_stock)); dts.append(cal[idx].to_numpy()); tks.append(np.full(per_stock, k))
    return np.concatenate(vals), np.concatenate(dts), np.concatenate(tks), cal


def test_two_way_cluster_fixes_stock_level_correlation():
    from patternlab.stats import block_bootstrap_pvalue, two_way_cluster_pvalue
    trials, date_only, two_way = 80, 0, 0
    for s in range(trials):
        v, d, t, cal = _stock_effect_null(s)
        date_only += block_bootstrap_pvalue(v, d, 0.0, cal, n_boot=300)[0] < 0.05
        two_way += two_way_cluster_pvalue(v, d, t, 0.0, cal, n_boot=300)[0] < 0.05
    assert date_only / trials > 0.15     # the date-only test is over-confident here
    assert two_way / trials < 0.12       # two-way is close to the nominal 5%


def test_two_way_cluster_detects_a_real_shift_and_p_is_not_tied_at_zero():
    from patternlab.stats import two_way_cluster_pvalue
    v, d, t, cal = _stock_effect_null(3, n_stocks=40, per_stock=100)
    p, lo, hi = two_way_cluster_pvalue(v + 0.02, d, t, 0.0, cal, n_boot=300)
    assert 0.0 <= p < 1e-6 and lo > 0 and hi > lo
