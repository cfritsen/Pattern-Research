"""Two more signal families (owner-approved designs, spec 2026-12-15): moving-average break and Fibonacci pullback.

MOVING-AVERAGE BREAK (family `ma_break`). Bullish side: the 50-day average is above the 200-day average and the close
crosses above the 50 (close[t] > SMA50[t] and close[t-1] <= SMA50[t-1]). The signal bar is t; the trade is a MARKET order
at the open of t + 1 with a 2 ATR stop below the entry. Rule sets: targets of 1.5, 2 and 3 R, or a 2 ATR trailing stop
below the highest close since the entry. Every rule set also exits when the close is below the 50 after the fill (a market
order at the next open). The bearish side is the exact mirror (flipped prices).

FIBONACCI PULLBACK (family `fib`). 0 = the swing low L, 100 = the swing high H of the latest up-leg: the most recent
confirmed swing high and the last confirmed swing low before it, decided on the bar that confirms the high. The leg must
be at least FIB_MIN_LEG_ATR ATR, and price must not have traded down to the entry level since the high. A buy limit rests
at the 61.8 level (the top of the 50-61.8 zone) for FIB_EXPIRE bars. Stops: FIB_BUFFER_ATR below the 23.6 level, or below
the 0 level; targets at the 100, 123.6, 138.2 or 161.8 level (a different multiple of the risk for every trade). Two stops
x four targets = eight rule sets. The bearish side is the mirror. Constants are fixed design values (never tuned on results).

FIBONACCI WITH A WEEKLY TREND FILTER (family `fib_wk`, owner 2026-12-16): the same setups and rule sets, kept only while the WEEKLY
chart is in an uptrend (longs) or a downtrend (shorts), by the tool's own `structure_state` on weekly bars (the last two
confirmed swing highs and lows both rising / both falling); no new parameter. The standard test compares it with random entries on ANY day (does gate + entry beat random entry);
`--match-regime` in scripts/random_control.py restricts the random entries to the same weekly regime (does the entry add to the gate).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from patternlab.signals import ATR_STOP_MULT, MIN_RISK_ATR, STOP_BUFFER_ATR, _prices, structure_state
from patternlab.swings import SWING_N, atr, find_swings, resample_ohlc

MA_FAST, MA_SLOW = 50, 200
MA_RULE_SETS = [("atr_1.5R", "atr", 1.5), ("atr_2R", "atr", 2.0), ("atr_3R", "atr", 3.0), ("atr_trail", "atr", None)]
MA_TRAIL_ATR = 2.0

FIB_ENTRY = 0.618
FIB_STOP_LEVELS = {"s236": 0.236, "s0": 0.0}
FIB_TARGET_LEVELS = {"t100": 1.0, "t1236": 1.236, "t1382": 1.382, "t1618": 1.618}
FIB_MIN_LEG_ATR = 3.0
FIB_EXPIRE = 10
FIB_BUFFER_ATR = STOP_BUFFER_ATR          # 0.1 ATR beyond the stop level, as in the structure family
FIB_RULE_SETS = [(f"{s}_{t}", s, t) for s in FIB_STOP_LEVELS for t in FIB_TARGET_LEVELS]


def ma_setups(o: np.ndarray, h: np.ndarray, l: np.ndarray, c: np.ndarray) -> dict[str, np.ndarray]:
    """Bullish side, indexed by the signal bar t (NaN where there is no signal)."""
    m = len(c)
    cs = pd.Series(c)
    fast = cs.rolling(MA_FAST, min_periods=MA_FAST).mean().to_numpy()
    slow = cs.rolling(MA_SLOW, min_periods=MA_SLOW).mean().to_numpy()
    a = atr(h, l, c)
    out = {k: np.full(m, np.nan) for k in ("entry", "stop_atr")}
    out["atr"] = a
    out["trail_level"] = None
    flag = np.zeros(m, dtype=bool)
    flag[np.isfinite(fast)] = c[np.isfinite(fast)] < fast[np.isfinite(fast)]
    out["exit_flag"] = flag
    t = np.arange(1, m - 1)
    ok = (np.isfinite(slow[t]) & np.isfinite(fast[t]) & np.isfinite(a[t]) & (fast[t] > slow[t])
          & (c[t] > fast[t]) & (c[t - 1] <= fast[t - 1]))
    t = t[ok]
    entry = o[t + 1]
    stop = entry - ATR_STOP_MULT * a[t]
    good = np.isfinite(entry) & np.isfinite(stop) & (entry > stop) & (entry - stop >= MIN_RISK_ATR * a[t])
    out["entry"][t[good]], out["stop_atr"][t[good]] = entry[good], stop[good]
    return out


def stock_ma_setups(df: pd.DataFrame) -> dict:
    o, h, l, c = _prices(df)
    return {"long": ma_setups(o, h, l, c), "prices_long": (o, h, l, c),
            "short": ma_setups(-o, -l, -h, -c), "prices_short": (-o, -l, -h, -c)}


def fib_setups(h: np.ndarray, l: np.ndarray, c: np.ndarray, swings: pd.DataFrame) -> dict[str, np.ndarray]:
    """Bullish side, indexed by the bar that confirms the swing high (the decision bar)."""
    m = len(c)
    a = atr(h, l, c)
    keys = ["entry"] + [f"stop_{k}" for k in FIB_STOP_LEVELS] + [f"tgt_{k}" for k in FIB_TARGET_LEVELS] + ["leg_atr"]
    out = {k: np.full(m, np.nan) for k in keys}
    out["atr"] = a
    out["trail_level"] = np.full(m, np.nan)
    pos = swings["pos"].to_numpy()
    conf = swings["confirm_pos"].to_numpy()
    price = swings["price"].to_numpy(float)
    is_high = (swings["kind"] == "high").to_numpy()
    low_idx = np.nonzero(~is_high)[0]
    for k in np.nonzero(is_high)[0]:
        t = int(conf[k])
        if t >= m - 1 or not np.isfinite(a[t]) or a[t] <= 0:
            continue
        before = low_idx[pos[low_idx] < pos[k]]
        if before.size == 0:
            continue
        lo, hi = price[before[-1]], price[k]
        leg = hi - lo
        if leg < FIB_MIN_LEG_ATR * a[t]:
            continue
        entry = lo + FIB_ENTRY * leg
        if l[pos[k] + 1:t + 1].min() <= entry:                 # price has already pulled back to the entry
            continue
        stops = {n: lo + lv * leg - FIB_BUFFER_ATR * a[t] for n, lv in FIB_STOP_LEVELS.items()}
        if not all(entry - s_ >= MIN_RISK_ATR * a[t] for s_ in stops.values()):
            continue
        out["entry"][t] = entry
        for n, s_ in stops.items():
            out[f"stop_{n}"][t] = s_
        for n, lv in FIB_TARGET_LEVELS.items():
            out[f"tgt_{n}"][t] = lo + lv * leg
        out["leg_atr"][t] = leg / a[t]
    return out


def weekly_state_daily(df: pd.DataFrame, n: int = SWING_N) -> np.ndarray:
    """The weekly trend as of every daily bar: +1 weekly uptrend, -1 weekly downtrend, 0 otherwise, using the tool's own
    definition (`structure_state`: the last two confirmed swing highs and the last two confirmed swing lows, on WEEKLY
    bars, both rising / both falling; a swing is confirmed n weekly bars after it). A daily bar uses the latest weekly bar
    that has CLOSED by that day (weekly bars end on Friday; a week whose last trading day is earlier counts only from the
    next week), so nothing is looked up from the future."""
    wk = resample_ohlc(df, "W")
    if len(wk) < 3 * n:
        return np.zeros(len(df), dtype=np.int8)
    state = structure_state(find_swings(wk, n), len(wk))
    ends = wk.index.to_numpy()                                    # Friday labels
    i = np.searchsorted(ends, df.index.to_numpy(), side="right") - 1
    return np.where(i >= 0, state[np.clip(i, 0, None)], 0).astype(np.int8)


def stock_fib_setups(df: pd.DataFrame, n: int = SWING_N, weekly: bool = False) -> dict:
    """weekly=True (family `fib_wk`): keep a long setup only while the weekly trend is up, a short one only while it is
    down (decided on the setup's decision bar)."""
    o, h, l, c = _prices(df)
    sw = find_swings(df, n)
    flipped = pd.DataFrame({"high": -l, "low": -h, "close": -c}, index=df.index)
    sw_flip = find_swings(flipped, n)
    out = {"long": fib_setups(h, l, c, sw), "prices_long": (o, h, l, c),
           "short": fib_setups(-l, -h, -c, sw_flip), "prices_short": (-o, -l, -h, -c)}
    if weekly:
        st = weekly_state_daily(df, n)
        for side, want in (("long", 1), ("short", -1)):
            drop = st != want
            for k, v in out[side].items():
                if isinstance(v, np.ndarray) and k not in ("atr", "trail_level"):
                    v[drop] = np.nan
    return out
