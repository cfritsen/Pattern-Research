import numpy as np
import pandas as pd

from patternlab.structure import (DOWN, NONE, SIDEWAYS, UP, bars_since, break_events, last_two, structure_frame,
                                  trend_state)


def _state(dh, dl, tol=0.5):
    a = np.array([1.0])
    return int(trend_state(np.array([10.0 + dh]), np.array([10.0]), np.array([5.0 + dl]), np.array([5.0]), a, tol)[0])


def test_state_up_down_sideways_and_mixed():
    assert _state(2, 2) == UP
    assert _state(-2, -2) == DOWN
    assert _state(0.3, -0.4) == SIDEWAYS
    assert _state(2, -2) == NONE            # expanding
    assert _state(-2, 2) == NONE            # contracting
    assert _state(2, -0.2) == NONE          # highs rising, lows slightly falling: mixed
    assert _state(np.nan, 1) == NONE


def _events(c, state, hi, lo):
    m = len(c)
    return break_events(np.array(c, float), np.full(m, state, dtype=np.int8), np.full(m, float(hi)), np.full(m, float(lo)))


def test_a_new_high_in_an_uptrend_is_continuation_not_a_break():
    bull, bear = _events([10, 11, 12, 13], UP, 11.5, 9.0)        # closes through the last high, state UP
    assert not bull.any() and not bear.any()


def test_a_close_below_the_last_low_in_an_uptrend_is_a_bearish_break_on_the_first_close_only():
    bull, bear = _events([10, 9.5, 8.5, 8.0], UP, 12.0, 9.0)
    assert bear.tolist() == [False, False, True, False] and not bull.any()


def test_downtrend_breaks_up_but_a_new_low_is_continuation():
    bull, bear = _events([10, 9, 8, 7], DOWN, 12.0, 9.5)         # new lows: nothing
    assert not bull.any() and not bear.any()
    bull, bear = _events([10, 11, 12.5, 13], DOWN, 12.0, 9.5)
    assert bull.tolist() == [False, False, True, False] and not bear.any()


def test_sideways_channel_breaks_both_ways_and_mixed_structure_never():
    assert _events([10, 12.5], SIDEWAYS, 12.0, 8.0)[0].tolist() == [False, True]
    assert _events([10, 7.5], SIDEWAYS, 12.0, 8.0)[1].tolist() == [False, True]
    b, r = _events([10, 12.5, 7.0], NONE, 12.0, 8.0)
    assert not b.any() and not r.any()


def test_bars_since_counts_from_the_event_bar_and_drops_after_the_cap():
    ev = np.zeros(30, dtype=bool)
    ev[5] = True
    out = bars_since(ev, cap=10)
    assert np.isnan(out[:5]).all()
    assert out[5] == 0 and out[15] == 10 and np.isnan(out[16:]).all()


def test_last_two_uses_only_confirmed_swings():
    sw = pd.DataFrame({"kind": ["high", "high", "high"], "price": [10.0, 11.0, 12.0], "confirm_pos": [3, 8, 20]})
    last, prev = last_two(sw, "high", 25)
    assert np.isnan(last[2]) and last[3] == 10 and np.isnan(prev[3])
    assert last[8] == 11 and prev[8] == 10 and last[19] == 11 and last[20] == 12 and prev[20] == 11


def _synth(n=700, seed=3):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2012-01-01", periods=n)
    close = 50 * np.exp(np.cumsum(rng.normal(0.0003, 0.015, n)))
    open_ = close * (1 + rng.normal(0, 0.004, n))
    high = np.maximum(open_, close) * (1 + rng.uniform(0, 0.01, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, 0.01, n))
    return pd.DataFrame({"adj_open": open_, "adj_high": high, "adj_low": low, "adj_close": close}, index=idx)


def test_features_exist_have_sensible_ranges_and_mirror_under_a_flip():
    df = _synth()
    f = structure_frame(df)
    assert (f["dist_support_atr"].dropna() > 0).all() and (f["dist_resistance_atr"].dropna() > 0).all()
    assert f["bars_since_bull_break"].dropna().between(0, 10).all()
    assert f["bars_since_bear_break"].notna().any() and f["bars_since_bull_break"].notna().any()
    # flipping the price series upside down swaps the bullish and the bearish side exactly
    flip = pd.DataFrame({"adj_open": 1000 - df["adj_open"], "adj_high": 1000 - df["adj_low"],
                         "adj_low": 1000 - df["adj_high"], "adj_close": 1000 - df["adj_close"]}, index=df.index)
    g = structure_frame(flip)
    pd.testing.assert_series_equal(f["bars_since_bull_break"], g["bars_since_bear_break"], check_names=False)
    pd.testing.assert_series_equal(f["bars_since_bear_break"], g["bars_since_bull_break"], check_names=False)


def test_recent_break_flags_are_zero_one_and_match_bars_since():
    df = _synth()
    f = structure_frame(df)
    for side in ("bull", "bear"):
        flag, bs = f[f"{side}_break_10d"], f[f"bars_since_{side}_break"]
        assert set(flag.dropna().unique()) <= {0.0, 1.0}
        assert ((flag == 1.0) == bs.notna() & flag.notna()).all()


def test_flags_are_their_own_bucket_and_only_bucket_one_is_tested():
    from patternlab.buckets import FLAGS, bucket_feature
    s = pd.Series([0.0, 1.0, 1.0, np.nan, 0.0], name="bull_break_10d")
    b, edges = bucket_feature(s, pd.Series(True, index=s.index))
    assert "bull_break_10d" in FLAGS and edges == [] and b.dropna().tolist() == [0, 1, 1, 0]
    from patternlab.humanize import describe_bucket
    assert "within 10 Days" in describe_bucket("bull_break_10d", 1) and "No Recent" in describe_bucket("bull_break_10d", 0)
