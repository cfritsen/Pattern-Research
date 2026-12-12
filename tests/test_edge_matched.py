import numpy as np
import pandas as pd
from patternlab.search import evaluate_condition
from patternlab.reports import confirm_edge


def make_case(excess_true: float, seed=0):
    """A pattern that only fires on the days the market did well. Each occurrence returns the market's
    return that day plus `excess_true` plus noise, so the date-matched Edge is excess_true."""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2010-01-01", periods=1500)
    market_ret = np.where(np.arange(len(dates)) % 2 == 0, 0.01, -0.002)       # half the days are strong
    market = pd.DataFrame({"fwd_ret": market_ret}, index=dates)
    fire = dates[::2]                                                         # fires on the strong days only
    rows = []
    for t in range(40):
        for i, d in enumerate(fire):
            rows.append((f"T{t}", d, d.year, i * 10, market.loc[d, "fwd_ret"] + excess_true + rng.normal(0, 0.02)))
    sub = pd.DataFrame(rows, columns=["ticker", "date", "year", "bar_pos", "fwd_ret_5"])
    sub["up_hit"] = (sub["fwd_ret_5"] > 0).astype(float)
    sub["down_hit"] = (sub["fwd_ret_5"] < 0).astype(float)
    # the market's overall mean over all days is 0.004, below the 0.01 it averaged on this pattern's days
    return sub, market


def test_edge_ignores_date_timing_and_return_equals_edge_plus_baseline():
    sub, market = make_case(excess_true=0.0)
    r = evaluate_condition(sub, market, "all", 5)
    assert abs(r["effect"]) < 0.002                                  # no real excess, so no Edge
    assert abs(r["baseline_mean"] - 0.01) < 1e-9                     # the market on the pattern's own days
    assert np.isclose(r["mean_fwd_return"], r["effect"] + r["baseline_mean"])
    old_style = r["mean_fwd_return"] - market["fwd_ret"].mean()
    assert old_style > 0.005                                         # what the old Edge would have claimed
    assert r["breadth_years"] < 0.85    # the old breadth (raw return vs the overall mean) would read 1.0 here


def test_real_excess_is_still_found_and_sets_direction():
    sub, market = make_case(excess_true=0.004, seed=1)
    r = evaluate_condition(sub, market, "all", 5)
    assert abs(r["effect"] - 0.004) < 0.001 and r["effect"] > 0
    assert r["p_value"] < 0.05
    assert r["breadth_years"] > 0.9 and r["breadth_stocks"] > 0.9
    bear, market = make_case(excess_true=-0.004, seed=2)
    rb = evaluate_condition(bear, market, "all", 5)
    assert rb["effect"] < 0 and np.isclose(rb["mean_fwd_return"], rb["effect"] + rb["baseline_mean"])


def test_confirm_edge_prefers_stored_confirm_edge_and_falls_back():
    row = pd.Series({"confirm_effect_all": 0.003, "confirm_mean_fwd_return_all": 0.05, "baseline_mean_all": 0.04})
    assert confirm_edge(row, "all") == 0.003
    row = pd.Series({"confirm_mean_fwd_return_all": 0.05, "baseline_mean_all": 0.04})
    assert np.isclose(confirm_edge(row, "all"), 0.01)
    row = pd.Series({"confirm_mean_fwd_return_all": np.nan, "baseline_mean_all": 0.04})
    assert pd.isna(confirm_edge(row, "all"))


def make_beta_case(beta_true: float, alpha: float = 0.0, seed=2):
    """Stocks that move beta_true times the market plus alpha. The market is up on average, so a high-beta
    pattern looks like an edge unless the Edge is beta-adjusted."""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2010-01-01", periods=1500)
    market_ret = rng.normal(0.004, 0.01, len(dates))
    market = pd.DataFrame({"fwd_ret": market_ret}, index=dates)
    rows = []
    for t in range(40):
        for i, d in enumerate(dates[::2]):
            rows.append((f"T{t}", d, d.year, i * 10,
                         beta_true * market.loc[d, "fwd_ret"] + alpha + rng.normal(0, 0.01), beta_true))
    sub = pd.DataFrame(rows, columns=["ticker", "date", "year", "bar_pos", "fwd_ret_5", "beta"])
    sub["up_hit"] = (sub["fwd_ret_5"] > 0).astype(float)
    sub["down_hit"] = (sub["fwd_ret_5"] < 0).astype(float)
    return sub, market


def test_high_beta_without_alpha_has_no_edge():
    sub, market = make_beta_case(beta_true=1.5)
    r = evaluate_condition(sub, market, "all", 5)
    assert abs(r["effect"]) < 0.0007                                  # beta-adjusted: nothing left
    assert abs(r["avg_beta"] - 1.5) < 1e-9
    assert np.isclose(r["mean_fwd_return"], r["effect"] + r["baseline_mean"])
    unadjusted = r["mean_fwd_return"] - market["fwd_ret"].mean()
    assert unadjusted > 0.0015                                        # the old Edge would have claimed this


def test_alpha_on_top_of_beta_is_still_found():
    sub, market = make_beta_case(beta_true=1.5, alpha=0.003, seed=3)
    r = evaluate_condition(sub, market, "all", 5)
    assert abs(r["effect"] - 0.003) < 0.0007 and r["effect"] > 0


def test_occurrences_without_a_beta_are_left_out():
    sub, market = make_beta_case(beta_true=1.0)
    sub.loc[sub.index[:1000], "beta"] = np.nan
    r = evaluate_condition(sub, market, "all", 5)
    assert r is not None and np.isclose(r["avg_beta"], 1.0)
