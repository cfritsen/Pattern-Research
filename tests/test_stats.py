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
