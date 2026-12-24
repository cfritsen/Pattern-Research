"""How far do wicks go beyond a support level when the bar still closes at or above it? (descriptive, DISCOVERY period only)

Used to set the buffer of the zone stop (owner decision 2026-12-14: zone stop plus a 2 ATR stop, buffer from this
measurement, then frozen). Nothing here is an outcome of a trade; the confirm period (2018 on) is never read.

  python scripts/zone_wick_depth.py                  30 random S&P 500 stocks (seed 1), discovery period only
  python scripts/zone_wick_depth.py --tickers 60 --seed 2

For every confirmed swing low and every swing high that price has closed above (a flipped level), after it is known
and while no bar has closed through it: a bar whose low is below the level but whose close is at or above it is a
wick-only penetration. Consecutive such bars are one episode; the depth is the deepest wick of the episode in ATR
(ATR of the bar), measured from the level. Shorts mirror these exactly, so only the long side is measured.
"""
from __future__ import annotations
import argparse
import random
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from patternlab.config import index_data_dir, read_raw_config   # noqa: E402
from patternlab.signals import _prices                            # noqa: E402
from patternlab.swings import atr, find_swings                    # noqa: E402

DISCOVERY_END = pd.Timestamp("2017-12-31")                        # the confirm period starts 2018-01-02


def measure(df: pd.DataFrame) -> list[tuple[str, float]]:
    o, h, l, c = _prices(df)
    a = atr(h, l, c)
    sw = find_swings(df)
    m = len(df)
    last = int(df.index.searchsorted(DISCOVERY_END, side="right"))      # bars before this index are discovery
    out = []
    for pos, conf, kind, price in zip(sw["pos"], sw["confirm_pos"], sw["kind"], sw["price"]):
        seg_close = c[pos + 1:]
        if kind == "low":
            start = conf
            thru = seg_close <= price
        else:
            thru_up = seg_close >= price                                  # becomes support once a bar closes above it
            if not thru_up.any():
                continue
            start = pos + 1 + int(np.argmax(thru_up)) + 1
            thru = None
        end = m
        if kind == "low":
            if thru.any():
                end = pos + 1 + int(np.argmax(thru))
        else:
            below = c[start:] < price
            if below.any():
                end = start + int(np.argmax(below))
        episode = None
        for i in range(start, min(end, last)):
            wick = l[i] < price and c[i] >= price
            if wick and np.isfinite(a[i]) and a[i] > 0:
                d = (price - l[i]) / a[i]
                episode = d if episode is None else max(episode, d)
            elif episode is not None:
                out.append(("swing low" if kind == "low" else "flipped high", episode))
                episode = None
        if episode is not None:
            out.append(("swing low" if kind == "low" else "flipped high", episode))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--index", default="sp500")
    ap.add_argument("--tickers", type=int, default=30)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    cfg = read_raw_config()
    cfg["index"] = a.index
    files = sorted(index_data_dir(cfg, "raw").glob("*.parquet"))
    random.seed(a.seed)
    rows = []
    n = 0
    for f in random.sample(files, min(a.tickers, len(files))):
        df = pd.read_parquet(f)
        if len(df) < 400:
            continue
        n += 1
        rows += measure(df)
    r = pd.DataFrame(rows, columns=["level", "depth_atr"])
    print(f"{n} stocks, discovery period (to 2017-12-31), wick-only penetrations by episode: {len(r)}")
    q = [0.25, 0.5, 0.75, 0.9, 0.95, 0.99]
    tab = r.groupby("level").depth_atr.quantile(q).unstack().round(2)
    tab.columns = [f"p{int(x * 100)}" for x in q]
    tab.insert(0, "episodes", r.groupby("level").size())
    allr = r.depth_atr.quantile(q).round(2)
    tab.loc["all"] = [len(r)] + allr.tolist()
    print("Depth below the level in ATR (percentiles):")
    print(tab.to_string())


if __name__ == "__main__":
    main()
