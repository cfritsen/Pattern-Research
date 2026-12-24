"""Support and resistance zones from confirmed swings (bounce family, slice one).

A confirmed swing is a level, a plain line with no buffer. Two levels closer than ZONE_LINK_ATR (ATR on the bar being
decided) are linked, and a run of linked levels is one zone covering the space from its lowest to its highest level
(union). A level with no neighbour that close is a zone of zero width. Support levels (bullish side) are
  * confirmed swing lows that price has not traded through yet, and
  * swing highs price HAS traded through while the close is above them (a broken resistance becomes support).
A level is broken only when a bar CLOSES through it (owner decision 2026-12-14); a wick through leaves it valid.
The bearish side is the exact mirror and is produced by flipping the price series, as in signals.py.

Bounce setup, decided at the close of bar t using only what is known then: the nearest support zone below the close,
with its top below the close and no more than ATR_CAP ATR away. Entry is a limit at the near edge (top) of the zone;
the stop is ZONE_STOP_BUFFER_ATR beyond the far edge (bottom); the stop must be at least MIN_RISK_ATR from the entry.
A zone is never capped in width: linking can chain, and a later risk tolerance decides what is too wide.

Constants are fixed design values (owner approved and frozen 2026-12-14, never tuned on results). Two stop rules, as in the
breakout family: the zone stop (ZONE_STOP_BUFFER_ATR beyond the far edge) and the 2 ATR stop below the entry.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from patternlab.signals import ATR_CAP, ATR_STOP_MULT, MIN_RISK_ATR, _prices, active_level
from patternlab.swings import SWING_N, atr, find_swings

ZONE_LINK_ATR = 0.2          # two support levels closer than this many ATR are linked into one zone
ZONE_STOP_BUFFER_ATR = 1.0   # the zone stop sits this far beyond the far edge of the zone (frozen 2026-12-14)


def prepare(h: np.ndarray, l: np.ndarray, c: np.ndarray, swings: pd.DataFrame) -> dict:
    """Per swing: its price, whether it is a high, the bar it is confirmed on and the first later bar that CLOSES
    through it (len(c) if none: a wick through does not break a level); plus the close and the ATR per bar."""
    m = len(c)
    pos = swings["pos"].to_numpy()
    price = swings["price"].to_numpy(float)
    is_high = (swings["kind"] == "high").to_numpy()
    hit = np.full(len(pos), m, dtype=np.int64)
    for k in range(len(pos)):
        seg = (c[pos[k] + 1:] >= price[k]) if is_high[k] else (c[pos[k] + 1:] <= price[k])
        if seg.any():
            hit[k] = pos[k] + 1 + int(np.argmax(seg))
    return dict(m=m, pos=pos, conf=swings["confirm_pos"].to_numpy(), price=price, is_high=is_high, hit=hit,
                close=c, atr=atr(h, l, c))


def support_zones(prep: dict, t: int, first_only: bool = False) -> list[tuple[float, float, int, int, int]]:
    """Support zones as of the close of bar t, nearest to the price first: (low, high, swings in it, how many of those
    are broken highs acting as support, bar of the earliest swing in it). With first_only only the nearest is built."""
    a = prep["atr"][t]
    ct = prep["close"][t]
    if not (np.isfinite(a) and a > 0 and np.isfinite(ct)):
        return []
    price, is_high, hit, conf, pos = prep["price"], prep["is_high"], prep["hit"], prep["conf"], prep["pos"]
    unbroken_low = (~is_high) & (conf <= t) & (t < hit)
    broken_high = is_high & (hit <= t)
    idx = np.nonzero((unbroken_low | broken_high) & (price < ct))[0]
    if idx.size == 0:
        return []
    order = np.argsort(-price[idx])
    p = price[idx][order]
    flipped = is_high[idx][order]
    first = pos[idx][order]
    gap = ZONE_LINK_ATR * a
    zones = []
    hi, lo, n, nf, fp = p[0], p[0], 1, int(flipped[0]), int(first[0])
    for k in range(1, len(p)):
        if lo - p[k] <= gap:                       # close enough to the lowest level so far: linked into the zone
            lo = p[k]
            n += 1
            nf += int(flipped[k])
            fp = min(fp, int(first[k]))
        else:
            zones.append((lo, hi, n, nf, fp))
            if first_only:
                return zones
            hi, lo, n, nf, fp = p[k], p[k], 1, int(flipped[k]), int(first[k])
    zones.append((lo, hi, n, nf, fp))
    return zones


def bounce_setups(h: np.ndarray, l: np.ndarray, c: np.ndarray, swings: pd.DataFrame) -> dict[str, np.ndarray]:
    """Arrays over bars for the bullish side, in the series' own price units (NaN where there is no setup)."""
    prep = prepare(h, l, c, swings)
    m = len(c)
    out = {k: np.full(m, np.nan) for k in ("entry", "stop_zone", "stop_atr", "zone_lo", "zone_hi", "n_swings", "n_flipped")}
    out["atr"] = prep["atr"]
    out["trail_level"] = active_level(swings, "low", h, l)     # the trailing rule follows each new confirmed swing low
    for t in range(m):
        z = support_zones(prep, t, first_only=True)
        if not z:
            continue
        lo, hi, n, nf, _ = z[0]
        a = prep["atr"][t]
        if not hi < c[t] or c[t] - hi > ATR_CAP * a:
            continue
        stop = lo - ZONE_STOP_BUFFER_ATR * a
        if hi - stop < MIN_RISK_ATR * a:
            continue
        out["entry"][t], out["stop_zone"][t], out["zone_lo"][t], out["zone_hi"][t] = hi, stop, lo, hi
        out["stop_atr"][t] = hi - ATR_STOP_MULT * a
        out["n_swings"][t], out["n_flipped"][t] = n, nf
    return out


def stock_zone_setups(df: pd.DataFrame, n: int = SWING_N) -> dict:
    """{'long': arrays, 'short': arrays (flipped prices: entry/stop/zone numbers are negated real prices)}."""
    o, h, l, c = _prices(df)
    sw = find_swings(df, n)
    flipped = pd.DataFrame({"high": -l, "low": -h, "close": -c}, index=df.index)
    sw_flip = find_swings(flipped, n)
    return {"long": bounce_setups(h, l, c, sw), "short": bounce_setups(-l, -h, -c, sw_flip),
            "prices_long": (o, h, l, c), "prices_short": (-o, -l, -h, -c)}


def zones_asof(df: pd.DataFrame, t: int, n: int = SWING_N) -> dict:
    """All merged zones as of the close of bar t, in real prices: {'support': [...], 'resistance': [...]}, each item
    (low, high, swings, flipped, first bar), nearest to the price first. For checking by eye (scripts/zone_check.py)."""
    o, h, l, c = _prices(df)
    sw = find_swings(df, n)
    flipped = pd.DataFrame({"high": -l, "low": -h, "close": -c}, index=df.index)
    sw_flip = find_swings(flipped, n)
    sup = support_zones(prepare(h, l, c, sw), t)
    res = support_zones(prepare(-l, -h, -c, sw_flip), t)
    return {"support": sup, "resistance": [(-hi, -lo, k, nf, fp) for lo, hi, k, nf, fp in res]}


# ---- confirm-after-bounce (owner design 2026-12-15) -------------------------------------------------------------
CONFIRM_HORIZON = 5     # bars after the setup's decision bar within which the touch AND the confirmation must happen (provisional)


def confirm_bounce_setups(o: np.ndarray, h: np.ndarray, l: np.ndarray, c: np.ndarray, base: dict,
                          horizon: int = CONFIRM_HORIZON) -> dict[str, np.ndarray]:
    """Confirm-after-bounce, bullish side (the bearish side is the same code on flipped prices).

    Starts from a bounce setup decided at the close of bar s (the zone, its top = `entry`, the two stops). The signal bar
    t is the first bar at or after the first touch of the zone (low <= zone top) within `horizon` bars after s on which
    the bar CLOSES above the previous bar's high. The trade is a MARKET order at the open of bar t + 1 (stored as
    `entry`), with the setup's own stops (absolute prices: zone stop and 2 ATR below the zone top, both frozen at s).
    A stop rule is invalidated for that setup if a bar from the touch up to and including the confirming bar trades at or
    below that stop (it is checked per stop rule, so a rule set only sees the setups still alive under its own stop).
    No do-not-chase limit. Several setups confirming on the same bar: the earliest setup wins. The result is indexed by
    the signal bar t, with the same keys the stage reads (entry, stop_zone, stop_atr, atr, trail_level)."""
    m = len(c)
    out = {k: np.full(m, np.nan) for k in ("entry", "stop_zone", "stop_atr", "zone_lo", "zone_hi")}
    out["atr"], out["trail_level"] = base["atr"], base["trail_level"]
    a = base["atr"]
    for s in np.nonzero(np.isfinite(base["entry"]))[0]:
        top, sz, sa = base["entry"][s], base["stop_zone"][s], base["stop_atr"][s]
        alive_z = alive_a = True
        touched = False
        for t in range(s + 1, min(s + horizon, m - 2) + 1):          # t + 1 must exist
            if not touched and l[t] <= top:
                touched = True
            if not touched:
                continue
            alive_z = alive_z and not (l[t] <= sz)
            alive_a = alive_a and not (l[t] <= sa)
            if not (alive_z or alive_a):
                break
            if c[t] > h[t - 1]:
                if np.isfinite(out["entry"][t]):
                    break                                              # an earlier setup already confirms here
                px = o[t + 1]
                need = MIN_RISK_ATR * a[t] if np.isfinite(a[t]) else np.inf
                ok_z = alive_z and px - sz >= need
                ok_a = alive_a and px - sa >= need
                if ok_z or ok_a:
                    out["entry"][t] = px
                    out["stop_zone"][t] = sz if ok_z else np.nan
                    out["stop_atr"][t] = sa if ok_a else np.nan
                    out["zone_lo"][t], out["zone_hi"][t] = base["zone_lo"][s], top
                break
    return out


def stock_confirm_setups(df: pd.DataFrame, n: int = SWING_N) -> dict:
    """{'long': arrays, 'short': arrays (flipped prices)} like stock_zone_setups, but with the confirmed signal bars."""
    z = stock_zone_setups(df, n)
    res = {"prices_long": z["prices_long"], "prices_short": z["prices_short"]}
    for side in ("long", "short"):
        o, h, l, c = z["prices_" + side]
        res[side] = confirm_bounce_setups(o, h, l, c, z[side])
    return res
