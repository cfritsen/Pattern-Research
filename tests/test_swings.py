import numpy as np
import pandas as pd

from patternlab.swings import find_swings, asof_levels, resample_ohlc, SWING_N


def make(highs, lows=None):
    highs = np.array(highs, float)
    lows = np.array(lows, float) if lows is not None else highs - 1.0
    idx = pd.bdate_range("2024-01-01", periods=len(highs))
    return pd.DataFrame({"high": highs, "low": lows, "close": (highs + lows) / 2, "open": lows, "volume": 100}, index=idx)


def test_single_peak_and_trough_are_found():
    #            0  1  2  3   4  5  6  7  8  9  10 11 12 13
    highs = [5, 6, 7, 20, 7, 6, 5, 4, 3, 2, 3, 4, 5, 6]
    lows = [h - 1 for h in highs]
    lows[9] = -10                      # a clear trough on bar 9
    s = find_swings(make(highs, lows), n=3)
    hi = s[s.kind == "high"]
    lo = s[s.kind == "low"]
    assert list(hi.pos) == [3] and hi.price.iloc[0] == 20
    assert list(lo.pos) == [9] and lo.price.iloc[0] == -10


def test_swing_is_only_known_n_bars_later():
    highs = [5, 6, 7, 20, 7, 6, 5, 4, 3, 2, 3, 4, 5, 6]
    df = make(highs)
    s = find_swings(df, n=3)
    peak = s[(s.kind == "high") & (s.pos == 3)].iloc[0]
    assert peak.confirm_pos == 6
    lv = asof_levels(df, s)
    assert np.isnan(lv["last_swing_high"].iloc[5])            # bar 5: not confirmed yet
    assert lv["last_swing_high"].iloc[6] == 20                # bar 6: confirmed
    assert lv["last_swing_high_age"].iloc[6] == 3


def test_equal_highs_count_once_the_first_one():
    highs = [5, 6, 7, 20, 20, 7, 6, 5, 4, 3]
    s = find_swings(make(highs), n=3)
    assert list(s[s.kind == "high"].pos) == [3]


def test_first_and_last_n_bars_cannot_be_swings():
    highs = [30, 5, 5, 5, 5, 5, 5, 5, 5, 30]
    s = find_swings(make(highs), n=3)
    assert 0 not in set(s.pos) and 9 not in set(s.pos)


def test_no_look_ahead_future_bars_do_not_change_past_levels():
    rng = np.random.default_rng(1)
    highs = 100 + np.cumsum(rng.normal(0, 1, 300))
    df = make(highs)
    base = asof_levels(df, find_swings(df))
    df2 = df.copy()
    df2.iloc[250:] = df2.iloc[250:] * 3.0                     # rewrite the last 50 bars
    changed = asof_levels(df2, find_swings(df2))
    upto = 250 + SWING_N - 1                                  # swings that need the rewritten bars are confirmed later
    a = base.iloc[:upto - SWING_N].fillna(-1).to_numpy()
    b = changed.iloc[:upto - SWING_N].fillna(-1).to_numpy()
    assert np.allclose(a, b)


def test_size_in_atr_is_filled_after_the_first_pair():
    rng = np.random.default_rng(2)
    highs = 100 + np.cumsum(rng.normal(0, 1, 200))
    s = find_swings(make(highs))
    assert s.size_atr.notna().sum() > 0 and (s.size_atr.dropna() > 0).all()


def test_weekly_bars_drop_the_unfinished_week():
    idx = pd.bdate_range("2024-01-01", "2024-01-18")          # Mon 1 Jan to Thu 18 Jan: last week unfinished
    df = pd.DataFrame({"open": 1.0, "high": np.arange(len(idx)) + 2.0, "low": 0.5, "close": 1.5, "volume": 10}, index=idx)
    w = resample_ohlc(df, "W")
    assert len(w) == 2                                        # weeks ending 5 Jan and 12 Jan; the week of the 15th is dropped
    assert w.iloc[0].high == df.loc["2024-01-01":"2024-01-05", "high"].max()
    assert w.iloc[0].open == df.iloc[0].open and w.iloc[0].volume == 50
