"""Null data for the shuffle test (spec Section 8).

Builds price histories with the real data's day-to-day moves but no time
structure, so a correct pipeline should find (almost) nothing in them.

How: each trading day gets a random key. A stock's bars are reordered by
those keys, so every stock that traded on the same days is reordered the same
way. That keeps the cross-section (market-wide up and down days hit all stocks
together, exactly as in the real data), the size distribution of each stock's
moves, intraday bar shapes and gaps, and the total return of each stock. It
destroys everything that depends on order in time: trends, momentum, mean
reversion, volatility clustering and calendar effects. Prices are rebuilt by
compounding the reordered moves, so every field stays consistent
(low <= open, close <= high).
"""
from __future__ import annotations
import numpy as np
import pandas as pd

PRICE_COLS = ("open", "high", "low", "close")


def day_keys(indexes, seed: int) -> pd.Series:
    """One random key per distinct trading day across all given date indexes."""
    days = sorted(set().union(*[set(ix) for ix in indexes]))
    rng = np.random.default_rng(seed)
    return pd.Series(rng.random(len(days)), index=pd.DatetimeIndex(days))


def shuffle_bars(df: pd.DataFrame, keys: pd.Series, demean: bool = False) -> pd.DataFrame:
    """Reorder one stock's bars by the shared day keys (see module docstring).

    demean=True first removes the stock's long-run drift: every bar's moves are
    scaled by the same factor so the average daily log return of the close is zero.
    Bar shapes, gaps and the size of moves are kept. This leaves no stock-level
    drift for patterns to pick up, so what a pipeline still finds is a statistical
    error and not a stock-selection effect (see BF-13)."""
    n = len(df)
    if n < 3:
        return df.copy()
    c_prev = df["adj_close"].to_numpy(float)[:-1]
    ratios = {}
    for col in PRICE_COLS:
        r = df["adj_" + col].to_numpy(float)[1:] / c_prev
        r[~np.isfinite(r) | (r <= 0)] = 1.0
        ratios[col] = r
    if demean:
        drift = float(np.mean(np.log(ratios["close"])))
        for col in PRICE_COLS:
            ratios[col] = ratios[col] * np.exp(-drift)
    vol = df["volume"].to_numpy(float)[1:]

    order = np.argsort(keys.reindex(df.index[1:]).to_numpy(), kind="stable")
    close = np.empty(n)
    close[0] = df["adj_close"].iloc[0]
    close[1:] = close[0] * np.cumprod(ratios["close"][order])
    prev = close[:-1]
    out = df.copy()
    adj = {"open": df["adj_open"].to_numpy(float).copy(),
           "high": df["adj_high"].to_numpy(float).copy(),
           "low": df["adj_low"].to_numpy(float).copy(),
           "close": close}
    for col in ("open", "high", "low"):
        adj[col][1:] = prev * ratios[col][order]
    for col in PRICE_COLS:
        out["adj_" + col] = adj[col]
        out[col] = adj[col]
    v = df["volume"].to_numpy(float).copy()
    v[1:] = vol[order]
    out["volume"] = v
    return out


def shuffle_levels(s: pd.Series, keys: pd.Series) -> pd.Series:
    """Reorder a level series (VIX) by the same day keys, so it stays paired
    with the shuffled days of the stocks it is used with."""
    order = np.argsort(keys.reindex(s.index).to_numpy(), kind="stable")
    return pd.Series(s.to_numpy()[order], index=s.index, name=s.name)
