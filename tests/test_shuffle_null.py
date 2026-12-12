import numpy as np
import pandas as pd
from patternlab.shuffle_null import day_keys, shuffle_bars, shuffle_levels


def make_frame(dates, seed, start=100.0):
    rng = np.random.default_rng(seed)
    n = len(dates)
    close = start * np.cumprod(1 + rng.normal(0.0004, 0.015, n))
    prev = np.r_[close[0], close[:-1]]
    op = prev * (1 + rng.normal(0, 0.004, n))
    hi = np.maximum(op, close) * (1 + rng.uniform(0, 0.01, n))
    lo = np.minimum(op, close) * (1 - rng.uniform(0, 0.01, n))
    df = pd.DataFrame({"open": op, "high": hi, "low": lo, "close": close, "adj_close": close,
                       "adj_open": op, "adj_high": hi, "adj_low": lo,
                       "volume": rng.integers(1000, 5000, n).astype(float), "source": "t"},
                      index=dates)
    return df


DATES = pd.bdate_range("2015-01-01", periods=400)


def test_total_return_and_move_sizes_preserved():
    df = make_frame(DATES, 1)
    keys = day_keys([df.index], seed=7)
    out = shuffle_bars(df, keys)
    assert np.isclose(out["adj_close"].iloc[-1], df["adj_close"].iloc[-1])
    r_in = np.sort(df["adj_close"].pct_change().dropna().to_numpy())
    r_out = np.sort(out["adj_close"].pct_change().dropna().to_numpy())
    assert np.allclose(r_in, r_out)


def test_bars_stay_consistent_and_time_order_is_broken():
    df = make_frame(DATES, 2)
    out = shuffle_bars(df, day_keys([df.index], seed=3))
    assert (out["adj_high"] >= out[["adj_open", "adj_close"]].max(axis=1) - 1e-9).all()
    assert (out["adj_low"] <= out[["adj_open", "adj_close"]].min(axis=1) + 1e-9).all()
    assert np.isfinite(out[["adj_open", "adj_high", "adj_low", "adj_close", "volume"]].to_numpy()).all()
    assert not np.allclose(out["adj_close"].to_numpy(), df["adj_close"].to_numpy())
    assert out["open"].equals(out["adj_open"])


def test_stocks_on_the_same_days_move_together():
    a, b = make_frame(DATES, 4), make_frame(DATES, 5)
    keys = day_keys([a.index, b.index], seed=11)
    sa, sb = shuffle_bars(a, keys), shuffle_bars(b, keys)
    # Day i of both stocks must come from the same source day.
    ra = a["adj_close"].pct_change().to_numpy()[1:]
    rb = b["adj_close"].pct_change().to_numpy()[1:]
    na = sa["adj_close"].pct_change().to_numpy()[1:]
    nb = sb["adj_close"].pct_change().to_numpy()[1:]
    src_a = [int(np.argmin(np.abs(ra - x))) for x in na]
    src_b = [int(np.argmin(np.abs(rb - x))) for x in nb]
    assert src_a == src_b


def test_serial_correlation_is_destroyed():
    rng = np.random.default_rng(0)
    # Strongly autocorrelated returns in, ~zero autocorrelation out.
    n = 3000
    dates = pd.bdate_range("2000-01-01", periods=n)
    e = rng.normal(0, 0.01, n)
    ret = np.zeros(n)
    for i in range(1, n):
        ret[i] = 0.6 * ret[i - 1] + e[i]
    close = 100 * np.exp(np.cumsum(ret))
    df = pd.DataFrame({c: close for c in ("open", "high", "low", "close", "adj_close",
                                          "adj_open", "adj_high", "adj_low")}, index=dates)
    df["volume"] = 1000.0
    df["source"] = "t"
    out = shuffle_bars(df, day_keys([dates], seed=1))
    r0 = df["adj_close"].pct_change().dropna()
    r1 = out["adj_close"].pct_change().dropna()
    assert r0.autocorr() > 0.4
    assert abs(r1.autocorr()) < 0.1


def test_same_seed_same_result_and_different_seed_differs():
    df = make_frame(DATES, 6)
    k1, k2 = day_keys([df.index], 9), day_keys([df.index], 9)
    assert shuffle_bars(df, k1).equals(shuffle_bars(df, k2))
    assert not shuffle_bars(df, k1).equals(shuffle_bars(df, day_keys([df.index], 10)))


def test_shorter_history_still_works_and_vix_levels_are_a_permutation():
    full = make_frame(DATES, 7)
    short = make_frame(DATES[150:], 8)
    keys = day_keys([full.index, short.index], seed=2)
    out = shuffle_bars(short, keys)
    assert len(out) == len(short) and out.index.equals(short.index)
    vix = pd.Series(np.linspace(12, 40, len(DATES)), index=DATES, name="adj_close")
    sv = shuffle_levels(vix, keys)
    assert sorted(sv.to_numpy()) == sorted(vix.to_numpy())
    assert sv.index.equals(vix.index)


def test_demean_removes_drift_but_keeps_move_sizes_and_bar_shape():
    df = make_frame(DATES, 12)
    out = shuffle_bars(df, day_keys([df.index], seed=5), demean=True)
    logr = np.log(out["adj_close"]).diff().dropna()
    assert abs(logr.mean()) < 1e-9
    assert (out["adj_high"] >= out[["adj_open", "adj_close"]].max(axis=1) - 1e-9).all()
    assert (out["adj_low"] <= out[["adj_open", "adj_close"]].min(axis=1) + 1e-9).all()
    raw = np.log(df["adj_close"]).diff().dropna()
    assert np.isclose(logr.std(), raw.std())
    plain = shuffle_bars(df, day_keys([df.index], seed=5))
    assert not np.isclose(plain["adj_close"].iloc[-1], out["adj_close"].iloc[-1])
