"""Structure-break setups (signals work, slice two).

For every bar t (decided at the close of t, using only what is known then) this finds the setup a trader could
place an order for on the next bar: a bullish setup waits on the most recent CONFIRMED swing high that price has
not yet traded through; the entry is a buy-stop-limit at that level with a do-not-chase limit 0.25 ATR above it.
The stop is beyond the most recent confirmed, unbroken swing low (rule 'swing') or 2 ATR below the entry (rule
'atr'). Bearish setups are the exact mirror and are produced by flipping the price series upside down, so one code
path serves both sides.

Fixed design constants (owner approved 2026-12-13, not tuned): see the constants below.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from patternlab.swings import SWING_N, atr, find_swings

ATR_CAP = 3.0          # the swing level must be within this many ATR of the close
ZONE_ATR = 0.25        # do-not-chase limit above the entry level
STOP_BUFFER_ATR = 0.1  # swing stop sits this far beyond the swing
MIN_RISK_ATR = 0.5     # the stop must be at least this far from the entry
ATR_STOP_MULT = 2.0    # the 'atr' stop rule


def _prices(df: pd.DataFrame):
    pick = lambda a, b: df[a] if a in df.columns else df[b]
    return (pick("adj_open", "open").to_numpy(float), pick("adj_high", "high").to_numpy(float),
            pick("adj_low", "low").to_numpy(float), pick("adj_close", "close").to_numpy(float))


def active_level(swings: pd.DataFrame, kind: str, high: np.ndarray, low: np.ndarray) -> np.ndarray:
    """For every bar t: the price of the most recent confirmed swing of this kind that price has not yet traded
    through (a high is 'traded through' when a later bar's high reaches it, a low when a later bar's low reaches
    it). NaN when none exists. A swing is usable from its confirm bar until the bar that trades through it."""
    m = len(high)
    out = np.full(m, np.nan)
    s = swings[swings["kind"] == kind]
    for pos, conf, price in zip(s["pos"].to_numpy(), s["confirm_pos"].to_numpy(), s["price"].to_numpy()):
        after = high[pos + 1:] >= price if kind == "high" else low[pos + 1:] <= price
        hit = np.argmax(after) if after.any() else -1
        end = m if hit < 0 else pos + 1 + hit          # first bar that trades through it (unusable from then on)
        if conf < end:
            out[conf:end] = price                      # later swings overwrite earlier ones: most recent wins
    return out


def long_setups(o, h, l, c, swings: pd.DataFrame) -> dict[str, np.ndarray]:
    """Arrays over bars for the bullish side, in the series' own price units."""
    a = atr(h, l, c)
    lvl_hi = active_level(swings, "high", h, l)
    lvl_lo = active_level(swings, "low", h, l)
    entry = lvl_hi.copy()
    near = (entry - c) <= ATR_CAP * a
    ok = np.isfinite(entry) & np.isfinite(a) & near & (entry > c)
    entry = np.where(ok, entry, np.nan)
    upper = entry + ZONE_ATR * a
    stop_swing = lvl_lo - STOP_BUFFER_ATR * a
    risk_ok = (entry - stop_swing) >= MIN_RISK_ATR * a
    stop_swing = np.where(risk_ok & np.isfinite(stop_swing), stop_swing, np.nan)
    stop_atr = entry - ATR_STOP_MULT * a
    return dict(entry=entry, upper=upper, stop_swing=stop_swing, stop_atr=stop_atr, atr=a,
                trail_level=lvl_lo)


def structure_state(swings: pd.DataFrame, m: int) -> np.ndarray:
    """+1 uptrend (last two confirmed highs and lows both rising), -1 downtrend (both falling), 0 otherwise.
    As of each bar; uses confirmed swings only."""
    cols = {}
    for kind in ("high", "low"):
        s = swings[swings["kind"] == kind]
        conf = s["confirm_pos"].to_numpy()
        price = s["price"].to_numpy()
        idx = np.searchsorted(conf, np.arange(m), side="right") - 1
        last = np.where(idx >= 0, price[np.clip(idx, 0, None)] if len(price) else np.nan, np.nan)
        prev = np.where(idx >= 1, price[np.clip(idx - 1, 0, None)] if len(price) else np.nan, np.nan)
        cols[kind] = (last, prev)
    up = (cols["high"][0] > cols["high"][1]) & (cols["low"][0] > cols["low"][1])
    down = (cols["high"][0] < cols["high"][1]) & (cols["low"][0] < cols["low"][1])
    return np.where(up, 1, np.where(down, -1, 0)).astype(np.int8)


def stock_setups(df: pd.DataFrame, n: int = SWING_N) -> dict:
    """{'long': arrays, 'short': arrays (in flipped prices), 'prices_long': (o,h,l,c), 'prices_short': (...),
    'state': +1/0/-1 per bar}. The short side works on the price series multiplied by -1, so it is a long
    problem; its entry/stop/target numbers are negated real prices."""
    o, h, l, c = _prices(df)
    sw = find_swings(df, n)
    flipped = pd.DataFrame({"high": -l, "low": -h, "close": -c}, index=df.index)
    sw_flip = find_swings(flipped, n)
    out = {"long": long_setups(o, h, l, c, sw), "prices_long": (o, h, l, c),
           "short": long_setups(-o, -l, -h, -c, sw_flip), "prices_short": (-o, -l, -h, -c),
           "state": structure_state(sw, len(df))}
    return out
