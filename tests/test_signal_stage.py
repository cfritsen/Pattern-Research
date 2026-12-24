import numpy as np

from patternlab.replay import CLOSED, INVALIDATED, MISSED
from patternlab.signal_stage import greedy_nonoverlap, run_after_true, pattern_cell, baseline_cell


def test_greedy_keeps_the_first_then_only_signals_after_the_trade_resolved():
    gp = np.array([10, 11, 12, 20, 21, 40])
    occ = np.array([5, 5, 5, 3, 1, 2])
    assert list(greedy_nonoverlap(gp, occ)) == [0, 3, 5]        # 10 occupies to 15, 20 to 23, 40 is free


def test_greedy_signal_on_the_exit_bar_is_still_blocked():
    assert list(greedy_nonoverlap(np.array([10, 15, 16]), np.array([5, 1, 1]))) == [0, 2]


def test_run_after_true_counts_consecutive_following_days_in_one_stock():
    truth = np.array([1, 1, 1, 0, 1, 1, 1, 1], dtype=bool)
    same_next = np.array([1, 1, 1, 1, 1, 1, 0, 0], dtype=bool)  # a new stock starts at index 7, gap before 7
    ra = run_after_true(truth, same_next)
    assert list(ra) == [2, 1, 0, 3, 2, 1, 0, 0]   # row 3 is false itself, but 3 true days follow it


def outcome(status, fill_k, exit_k, end_k, r):
    n = len(status)
    return dict(status=np.array(status, dtype=np.int8), fill_k=np.array(fill_k, dtype=np.int16),
                exit_k=np.array(exit_k, dtype=np.int16), end_k=np.array(end_k, dtype=np.int16),
                r=np.array(r, dtype=np.float32), risk=np.full(n, 0.05, dtype=np.float32))


def test_pattern_cell_cancels_a_trade_that_fills_after_the_pattern_turned_false():
    # three signals in three different stocks, so none blocks another
    o = outcome([CLOSED, CLOSED, MISSED], [1, 3, 0], [4, 6, 0], [4, 6, 1], [1.0, 2.0, np.nan])
    occ_rows = np.array([0, 1, 2])
    run_after = np.array([0, 1, 5])        # signal 1 fills at k=3 but the pattern only lasted 1 more day: cancelled
    ticker_id = np.array([0, 1, 2])
    bar_pos = np.array([100, 100, 100])
    dates = np.array(["2025-01-02", "2025-01-02", "2025-01-02"], dtype="datetime64[ns]")
    c = pattern_cell(o, occ_rows, run_after, ticker_id, bar_pos, dates)
    assert c["n_signals"] == 3 and c["n_trades"] == 1                 # only the first one is a trade
    assert np.isclose(c["mean_r"], 1.0)
    assert np.isclose(c["fill_rate"], 1 / 3)


def test_pattern_cell_thins_overlapping_signals_in_one_stock():
    o = outcome([CLOSED, CLOSED, CLOSED], [1, 1, 1], [8, 8, 8], [8, 8, 8], [1.0, 3.0, -1.0])
    occ_rows = np.array([0, 1, 2])
    run_after = np.array([9, 9, 9])
    ticker_id = np.array([0, 0, 0])
    bar_pos = np.array([100, 102, 120])                                # the second overlaps the first trade
    dates = np.array(["2025-01-02", "2025-01-06", "2025-02-03"], dtype="datetime64[ns]")
    c = pattern_cell(o, occ_rows, run_after, ticker_id, bar_pos, dates)
    assert c["n_signals"] == 2 and np.isclose(c["mean_r"], 0.0)       # kept: the first and the third


def test_baseline_ignores_rows_without_a_setup():
    o = outcome([-1, CLOSED, INVALIDATED], [0, 1, 0], [0, 3, 0], [0, 3, 2], [np.nan, 0.5, np.nan])
    b = baseline_cell(o, np.array([0, 0, 1]), np.array([10, 12, 10]))
    assert b["n_signals"] == 2 and b["n_trades"] == 1 and np.isclose(b["mean_r"], 0.5)


def test_delay_curve_gives_each_delay_its_own_baseline_mean():
    from patternlab.signal_stage import delay_curve, expected_r
    k = np.array([1] * 100 + [30] * 100)
    r = np.array([0.5] * 100 + [-0.5] * 100)
    curve = delay_curve(k, r)
    assert np.allclose(expected_r(curve, np.array([1, 30])), [0.5, -0.5])


def test_sparse_delay_bins_borrow_from_the_neighbour_below():
    from patternlab.signal_stage import delay_curve, expected_r
    k = np.array([1] * 200 + [100] * 5)                # delay 100 has only 5 trades
    r = np.array([0.2] * 200 + [9.0] * 5)
    curve = delay_curve(k, r)
    assert np.isfinite(expected_r(curve, np.array([100]))[0])
    assert expected_r(curve, np.array([100]))[0] < 1.0         # not driven by 5 trades


def test_matching_on_fill_delay_removes_the_quick_fill_selection():
    """R depends only on fill delay (quick fills are worse). A 'pattern' that keeps only quick fills has an
    unmatched effect below zero and a matched effect of zero."""
    from patternlab.signal_stage import delay_curve, expected_r
    rng = np.random.default_rng(0)
    k = rng.choice([1, 2, 40, 80], size=4000)
    r = np.where(k <= 2, -0.2, 0.3)
    curve = delay_curve(k, r)
    pat_k = np.array([1] * 300 + [2] * 300)            # the pattern only ever fills quickly
    pat_r = np.full(600, -0.2)
    assert pat_r.mean() - r.mean() < -0.2
    assert abs((pat_r - expected_r(curve, pat_k)).mean()) < 1e-9


def test_rotate_truth_keeps_each_stocks_count_and_moves_the_days():
    from patternlab.signal_stage import rotate_truth
    truth = np.zeros(1000, dtype=bool)
    truth[100:110] = True
    truth[600:605] = True
    starts, lens = np.array([0, 500]), np.array([500, 500])
    out = rotate_truth(truth, starts, lens, np.random.default_rng(1))
    assert out[:500].sum() == 10 and out[500:].sum() == 5            # per stock, same number of true days
    assert not np.array_equal(out, truth)
    assert not out[100:110].all()                                      # the days moved (offset at least 250 here)


def test_signal_z_cutoff_is_separate_from_the_pattern_z_cutoff():
    from patternlab.config import signal_z_cutoff_for, z_cutoff_for
    assert signal_z_cutoff_for({"z_cutoff": 3.0}) == 6.0              # the pattern cutoff does not leak in
    assert z_cutoff_for({"signal_z_cutoff": 4.0}) == z_cutoff_for({})  # nor the other way round
    assert signal_z_cutoff_for({"signal_z_cutoff": 4.0}) == 4.0


def _cells(rows):
    import pandas as pd
    return pd.DataFrame(rows, columns=["status", "effect", "z_adj", "mean_r", "side", "rule_set"])


def test_discovery_carry_survivor_warning_vetoed_and_too_few():
    from patternlab.signal_stage import discovery_carry
    c = _cells([("judged", 0.1, 1.5, 0.2, "long", "a"),      # positive, z above the veto bar: survivor
                ("judged", 0.1, 0.5, 0.2, "long", "a"),      # positive but weak: vetoed
                ("judged", -0.1, -2.5, -0.1, "long", "a"),   # clearly negative: warning
                ("judged", -0.1, -1.0, -0.1, "long", "a"),   # mildly negative: vetoed
                ("too_few", np.nan, np.nan, np.nan, "long", "a")])
    assert list(discovery_carry(c)) == ["survivor", "vetoed", "warning", "vetoed", "too_few"]


def test_pass_rule_tails_and_masks_are_independent():
    from patternlab.signal_stage import apply_pass_rule
    c = _cells([("judged", 0.2, 5.0, 0.3, "long", "a"), ("judged", -0.2, -5.0, -0.3, "long", "a"),
                ("judged", 0.2, 5.0, -0.1, "long", "a")])
    c["q_value"] = np.nan
    c["passed"] = 0
    apply_pass_rule(c, np.array([True, False, True]), 3.0, tail=1)
    apply_pass_rule(c, np.array([False, True, False]), 3.0, tail=-1)
    assert list(c["passed"]) == [1, 1, 0]      # the third has a positive effect but a negative mean R


def test_pooled_test_counts_a_shared_trade_once_and_averages_the_excess():
    import pandas as pd
    from patternlab.signal_stage import pooled_test, delay_bin, DELAY_EDGES
    d = pd.DataFrame(dict(pattern_id=[1, 2, 1, 2], side="long", rule_set="swing_2R",
                          ticker=["A", "A", "B", "C"],
                          date=pd.to_datetime(["2024-01-02", "2024-01-02", "2024-01-03", "2024-02-01"]),
                          fill_k=[1, 1, 2, 3], expected=0.0, excess=[0.4, 0.4, -0.2, 0.2]))
    reps = {("long", 1): np.zeros((50, len(DELAY_EDGES) - 1))}        # a baseline that is known exactly
    t = pooled_test(d, reps, n_boot=200)
    assert t["n_trades"] == 3 and t["n_cells"] == 2 and t["n_patterns"] == 2   # A on 2024-01-02 is one trade
    assert np.isclose(t["effect"], (0.4 - 0.2 + 0.2) / 3)
    assert t["base_se"] == 0.0 and t["se"] > 0


def test_pooled_test_adds_the_baselines_own_uncertainty():
    import pandas as pd
    from patternlab.signal_stage import pooled_test, DELAY_EDGES
    d = pd.DataFrame(dict(pattern_id=1, side="long", rule_set="swing_2R", ticker=list("ABCD"),
                          date=pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"]),
                          fill_k=1, expected=0.0, excess=[0.3, 0.1, 0.2, 0.2]))
    rng = np.random.default_rng(0)
    reps = {("long", 1): rng.normal(0, 0.05, (100, len(DELAY_EDGES) - 1))}
    t = pooled_test(d, reps, n_boot=200)
    assert 0.03 < t["base_se"] < 0.08
    assert t["z_adj"] < t["effect"] / max(t["se"], 1e-9)               # the adjusted z is the smaller one
