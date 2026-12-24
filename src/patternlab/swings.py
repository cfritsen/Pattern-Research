"""Swing highs and swing lows (signals work, slice one).

A swing high is a bar whose high is above the highs of the n bars before it and at least as high as the
n bars after it (so of two equal highs side by side, the first counts). A swing low is the mirror image.
Because the n bars after the pivot must exist, a swing is only KNOWN n bars after it happened: bar i is
confirmed at bar i + n. Everything that uses a swing to make a decision on bar t must use only swings with
i + n <= t, which is what `asof_levels` returns. Nothing here looks into the future.

The same functions run on any timeframe: pass daily bars, or bars from `resample_ohlc` (weekly, monthly).
Detection uses adjusted prices when the frame has them (no fake swings at splits); a real order needs the
unadjusted price, which is a later step.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

SWING_N = 3          # bars on each side (owner decision 2026-12-12)
ATR_PERIOD = 14


def _hl(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    hi = "adj_high" if "adj_high" in df.columns else "high"
    lo = "adj_low" if "adj_low" in df.columns else "low"
    cl = "adj_close" if "adj_close" in df.columns else "close"
    return df[hi].to_numpy(float), df[lo].to_numpy(float), df[cl].to_numpy(float)


def atr(high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int = ATR_PERIOD) -> np.ndarray:
    """Simple rolling mean of the true range (uses the bar and earlier bars only)."""
    prev_close = np.concatenate([[np.nan], close[:-1]])
    tr = np.fmax(high - low, np.fmax(np.abs(high - prev_close), np.abs(low - prev_close)))
    tr[0] = high[0] - low[0]
    return pd.Series(tr).rolling(period, min_periods=period).mean().to_numpy()


def find_swings(df: pd.DataFrame, n: int = SWING_N) -> pd.DataFrame:
    """One row per swing, ordered by bar position: pos (bar position of the pivot), date, kind ('high' or
    'low'), price, confirm_pos (= pos + n, the first bar on which it is known), confirm_date, and size_atr
    (how far the swing is from the previous opposite swing, in ATR units at the pivot bar; NaN for the
    first swings)."""
    high, low, close = _hl(df)
    m = len(df)
    rows = []
    for i in range(n, m - n):
        left_h, right_h = high[i - n:i], high[i + 1:i + n + 1]
        left_l, right_l = low[i - n:i], low[i + 1:i + n + 1]
        if np.isnan(high[i]) or np.isnan(low[i]):
            continue
        if high[i] > left_h.max() and high[i] >= right_h.max():
            rows.append((i, "high", high[i]))
        if low[i] < left_l.min() and low[i] <= right_l.min():
            rows.append((i, "low", low[i]))
    out = pd.DataFrame(rows, columns=["pos", "kind", "price"]).sort_values(["pos", "kind"]).reset_index(drop=True)
    if out.empty:
        out["date"] = pd.DatetimeIndex([])
        out["confirm_pos"] = pd.Series(dtype=int)
        out["confirm_date"] = pd.DatetimeIndex([])
        out["size_atr"] = pd.Series(dtype=float)
        return out
    idx = df.index
    out["date"] = idx[out["pos"].to_numpy()]
    out["confirm_pos"] = out["pos"] + n
    out["confirm_date"] = idx[out["confirm_pos"].to_numpy()]
    a = atr(high, low, close)
    sizes, last_high, last_low = [], None, None
    for pos, kind, price in zip(out["pos"], out["kind"], out["price"]):
        opposite = last_low if kind == "high" else last_high
        sizes.append(abs(price - opposite) / a[pos] if opposite is not None and a[pos] > 0 else np.nan)
        if kind == "high":
            last_high = price
        else:
            last_low = price
    out["size_atr"] = sizes
    return out


def asof_levels(df: pd.DataFrame, swings: pd.DataFrame) -> pd.DataFrame:
    """For every bar t: the price and age (in bars) of the most recent swing high and swing low that was
    already confirmed on bar t (confirm_pos <= t). NaN until the first one exists. No look-ahead."""
    m = len(df)
    out = {}
    for kind in ("high", "low"):
        s = swings[swings["kind"] == kind]
        price = np.full(m, np.nan)
        pos = np.full(m, np.nan)
        price[s["confirm_pos"].to_numpy()] = s["price"].to_numpy()
        pos[s["confirm_pos"].to_numpy()] = s["pos"].to_numpy()
        price = pd.Series(price).ffill().to_numpy()
        pos = pd.Series(pos).ffill().to_numpy()
        out[f"last_swing_{kind}"] = price
        out[f"last_swing_{kind}_age"] = np.arange(m) - pos
    return pd.DataFrame(out, index=df.index)


def resample_ohlc(df: pd.DataFrame, freq: str = "W", drop_incomplete: bool = True) -> pd.DataFrame:
    """Weekly ('W') or monthly ('M') bars from daily bars: open = first, high = max, low = min,
    close = last, volume = sum (adjusted columns likewise). The last period is dropped when the data may
    stop before it ends, so an unfinished bar never produces a swing (conservative: a week ending on a
    holiday Friday is also dropped)."""
    rule = {"W": "W-FRI", "M": "ME"}.get(freq, freq)
    agg = {}
    for c in df.columns:
        if c.endswith("open"):
            agg[c] = "first"
        elif c.endswith("high"):
            agg[c] = "max"
        elif c.endswith("low"):
            agg[c] = "min"
        elif c.endswith("close"):
            agg[c] = "last"
        elif c == "volume":
            agg[c] = "sum"
    out = df[list(agg)].resample(rule).agg(agg).dropna(subset=[c for c in agg if c.endswith("close")][:1])
    if drop_incomplete and len(out):
        last_day = df.index[-1]
        next_bday = last_day + pd.offsets.BDay(1)
        if next_bday.to_period(freq if freq in ("W", "M") else "W") == last_day.to_period(freq if freq in ("W", "M") else "W"):
            out = out.iloc[:-1]
    return out
