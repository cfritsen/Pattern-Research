"""Trailing market beta per stock and day (BF-13 follow-up, diagnostic only).

The shuffle test showed that the date-matched Edge (stock return minus the market's return on the same day)
still carries beta: low-volatility stocks lag a drifting market and high-volatility stocks beat it, so
features that track beta (atr_pct first) can pass with no timing information. This module gives every
stock-day a beta estimated from PRIOR data only, so each pattern can report the average beta of its matches.
It changes no pass rule.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

BETA_WINDOW = 252       # trading days of daily returns behind each beta
BETA_MIN_PERIODS = 126  # no beta until this many days of history exist


def trailing_beta(returns: pd.DataFrame, window: int = BETA_WINDOW,
                  min_periods: int = BETA_MIN_PERIODS) -> pd.DataFrame:
    """returns: daily returns, one row per date (sorted), one column per ticker. The market is the
    equal-weighted mean of the columns on each date. Each beta uses that day and the days before it only
    (no look-ahead). NaN where a stock has fewer than min_periods valid days or the market has no variance."""
    market = returns.mean(axis=1)
    valid = returns.notna()
    x0 = returns.fillna(0.0)
    roll = lambda df: df.rolling(window, min_periods=1).sum()
    n = roll(valid.astype(float))
    sx = roll(x0)
    sm = roll(valid.mul(market, axis=0))
    sxm = roll(x0.mul(market, axis=0))
    smm = roll(valid.mul(market ** 2, axis=0))
    with np.errstate(divide="ignore", invalid="ignore"):
        cov = sxm / n - sx * sm / (n * n)
        var = smm / n - (sm / n) ** 2
        beta = cov / var
    beta = beta.where((n >= min_periods) & (var > 1e-12))
    return beta


def attach_beta(panel: pd.DataFrame, ret_col: str = "ret_1") -> pd.DataFrame:
    """Adds a 'beta' column to a panel indexed by date with a 'ticker' column. NaN if ret_col is missing."""
    if ret_col not in panel.columns:
        panel["beta"] = np.nan
        return panel
    wide = panel.set_index("ticker", append=True)[ret_col].unstack("ticker").sort_index()
    stacked = trailing_beta(wide).stack()
    key = pd.MultiIndex.from_arrays([panel.index, panel["ticker"].to_numpy()])
    panel["beta"] = stacked.reindex(key).to_numpy()
    return panel
