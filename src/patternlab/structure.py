"""Structure features for the pattern stage (owner decisions 2026-12-15).

Two ideas, four feature columns (each with its inverse):
  * dist_support_atr / dist_resistance_atr: distance from the close to the nearest support zone below (resistance zone
    above), in ATR of the bar. Zones are the ones in zones.py (lines, ZONE_LINK_ATR linking, close-based breaks). Missing
    only when no zone exists on that side. Quantile-bucketed like the other continuous features.
  * bull_break_10d / bear_break_10d: a flat 0/1 flag, 1 when the last BREAK OF STRUCTURE (bullish / bearish) was within
    RECENT_BARS bars (owner decision 2026-12-15: NOT bucketed, because quantile buckets of a time measure would test only
    the extremes). The flag is the bucket itself (see buckets.FLAGS); only bucket 1 is tested. structure_frame also
    returns bars_since_* for checks, but they are not features.

A break of structure is a close through the level that defines the established structure, AGAINST it:
  * uptrend (last two confirmed highs and lows both rising): a close below the last confirmed swing low is a bearish break;
    a new high is CONTINUED structure, never a break;
  * downtrend (both falling): a close above the last confirmed swing high is a bullish break; a new low is continuation;
  * sideways channel (last two highs within SIDEWAYS_TOL_ATR of each other AND last two lows within SIDEWAYS_TOL_ATR):
    a close above the last confirmed high is a bullish break, a close below the last confirmed low a bearish break;
  * any other swing sequence (expanding or contracting) defines no break.
The break bar is the first bar that closes through the level after a bar that did not. Everything is known at the close of
the bar (confirmed swings only), so no feature looks ahead.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from patternlab.signals import _prices
from patternlab.swings import SWING_N, atr, find_swings
from patternlab.zones import prepare, support_zones

SIDEWAYS_TOL_ATR = 0.5       # PROVISIONAL (proposed to the owner 2026-12-15): to be fixed from the discovery-period measurement (scripts/structure_check.py)
RECENT_BARS = 10             # 'recently' = within this many bars of the break (owner decision 2026-12-15)
UP, DOWN, SIDEWAYS, NONE = 1, -1, 2, 0


def last_two(swings: pd.DataFrame, kind: str, m: int) -> tuple[np.ndarray, np.ndarray]:
    """For every bar: the price of the last and of the previous CONFIRMED swing of this kind (NaN if none)."""
    s = swings[swings["kind"] == kind]
    conf = s["confirm_pos"].to_numpy()
    price = s["price"].to_numpy(float)
    idx = np.searchsorted(conf, np.arange(m), side="right") - 1
    last = np.full(m, np.nan)
    prev = np.full(m, np.nan)
    if len(price):
        ok = idx >= 0
        last[ok] = price[idx[ok]]
        ok = idx >= 1
        prev[ok] = price[idx[ok] - 1]
    return last, prev


def trend_state(last_h, prev_h, last_l, prev_l, a, tol: float) -> np.ndarray:
    """SIDEWAYS when both the highs and the lows moved by no more than tol ATR; else UP when both rose, DOWN when both
    fell, else NONE (mixed, no structure to break)."""
    with np.errstate(invalid="ignore", divide="ignore"):
        dh = (last_h - prev_h) / a
        dl = (last_l - prev_l) / a
    known = np.isfinite(dh) & np.isfinite(dl)
    side = known & (np.abs(dh) <= tol) & (np.abs(dl) <= tol)
    up = known & ~side & (dh > 0) & (dl > 0)
    down = known & ~side & (dh < 0) & (dl < 0)
    return np.where(side, SIDEWAYS, np.where(up, UP, np.where(down, DOWN, NONE))).astype(np.int8)


def break_events(c: np.ndarray, state: np.ndarray, last_h: np.ndarray, last_l: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(bull, bear) boolean arrays: the bar on which a close goes through the structure level against the structure that
    held at the end of the previous bar (the level and the state are those of the previous bar)."""
    m = len(c)
    bull = np.zeros(m, dtype=bool)
    bear = np.zeros(m, dtype=bool)
    if m < 2:
        return bull, bear
    st, hh, ll = state[:-1], last_h[:-1], last_l[:-1]
    with np.errstate(invalid="ignore"):
        bull[1:] = (c[1:] > hh) & (c[:-1] <= hh) & ((st == DOWN) | (st == SIDEWAYS))
        bear[1:] = (c[1:] < ll) & (c[:-1] >= ll) & ((st == UP) | (st == SIDEWAYS))
    return bull, bear


def bars_since(event: np.ndarray, cap: int = RECENT_BARS) -> np.ndarray:
    """Bars since the last True (0 on the event bar), NaN when none or more than cap bars ago."""
    idx = np.arange(len(event))
    last = np.maximum.accumulate(np.where(event, idx, -1))
    out = (idx - last).astype(float)
    return np.where((last >= 0) & (out <= cap), out, np.nan)


def zone_distance(h: np.ndarray, l: np.ndarray, c: np.ndarray, swings: pd.DataFrame) -> np.ndarray:
    """Distance from the close to the top of the nearest support zone below it, in ATR (NaN if none). Prices as given:
    the resistance side calls this on the flipped series."""
    prep = prepare(h, l, c, swings)
    m = len(c)
    out = np.full(m, np.nan)
    a = prep["atr"]
    for t in range(m):
        z = support_zones(prep, t, first_only=True)
        if z:
            out[t] = (c[t] - z[0][1]) / a[t]
    return out


def structure_frame(df: pd.DataFrame, tol: float | None = None, n: int = SWING_N) -> pd.DataFrame:
    """The four feature columns for one stock, plus 'state' (not a feature, for checks)."""
    tol = SIDEWAYS_TOL_ATR if tol is None else tol
    o, h, l, c = _prices(df)
    m = len(c)
    a = atr(h, l, c)
    sw = find_swings(df, n)
    flipped = pd.DataFrame({"high": -l, "low": -h, "close": -c}, index=df.index)
    sw_flip = find_swings(flipped, n)
    last_h, prev_h = last_two(sw, "high", m)
    last_l, prev_l = last_two(sw, "low", m)
    state = trend_state(last_h, prev_h, last_l, prev_l, a, tol)
    bull, bear = break_events(c, state, last_h, last_l)
    return pd.DataFrame({
        "dist_support_atr": zone_distance(h, l, c, sw),
        "dist_resistance_atr": zone_distance(-l, -h, -c, sw_flip),
        "bars_since_bull_break": bars_since(bull),
        "bars_since_bear_break": bars_since(bear),
        "bull_break_10d": np.where(np.isfinite(a), np.isfinite(bars_since(bull)).astype(float), np.nan),
        "bear_break_10d": np.where(np.isfinite(a), np.isfinite(bars_since(bear)).astype(float), np.nan),
        "state": state}, index=df.index)


_cache: dict = {}


def _column(name: str):
    def fn(df: pd.DataFrame) -> pd.Series:
        hit = _cache.get("df")
        if hit is None or hit[0] is not df:
            _cache["df"] = (df, structure_frame(df))
        return _cache["df"][1][name]
    fn.__name__ = name
    return fn


dist_support_atr = _column("dist_support_atr")
dist_resistance_atr = _column("dist_resistance_atr")
bull_break_10d = _column("bull_break_10d")
bear_break_10d = _column("bear_break_10d")
