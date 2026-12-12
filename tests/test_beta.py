import numpy as np
import pandas as pd

from patternlab.beta import trailing_beta, attach_beta


def _wide(n=600, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2020-01-01", periods=n)
    m = rng.normal(0, 0.01, n)
    cols = {"HI": 1.5 * m, "LO": 0.5 * m, "MID": m.copy()}
    df = pd.DataFrame({k: v + rng.normal(0, 0.002, n) for k, v in cols.items()}, index=idx)
    return df


def test_recovers_relative_betas():
    b = trailing_beta(_wide()).iloc[-1]
    assert b["HI"] > b["MID"] > b["LO"]
    assert b["HI"] / b["MID"] > 1.3 and b["LO"] / b["MID"] < 0.7


def test_no_look_ahead():
    w = _wide()
    b1 = trailing_beta(w)
    w2 = w.copy()
    w2.iloc[-50:] = 0.5          # rewrite the last 50 days
    b2 = trailing_beta(w2)
    assert np.allclose(b1.iloc[:-50].fillna(-9).to_numpy(), b2.iloc[:-50].fillna(-9).to_numpy())


def test_needs_min_history():
    b = trailing_beta(_wide(n=200), window=252, min_periods=126)
    assert b.iloc[:100].isna().all().all() and b.iloc[-1].notna().all()


def test_attach_beta_maps_back_to_panel():
    w = _wide()
    long = w.stack().rename("ret_1").reset_index()
    long.columns = ["date", "ticker", "ret_1"]
    panel = long.set_index("date")
    panel["ticker"] = long["ticker"].to_numpy()
    out = attach_beta(panel)
    last = out[out.index == out.index.max()].set_index("ticker")["beta"]
    assert last["HI"] > last["LO"]
    assert "beta" in out.columns


def test_missing_return_column_gives_nan():
    p = pd.DataFrame({"ticker": ["A"]}, index=pd.to_datetime(["2020-01-01"]))
    assert attach_beta(p)["beta"].isna().all()
