"""How often does each structure state occur, for a few 'sideways' tolerances? (descriptive, DISCOVERY period only)

Used to fix SIDEWAYS_TOL_ATR (owner decision 2026-12-15: sideways channels count as established structure). No outcome
of any trade or return is used; the confirm period (2018 on) is never read.

  python scripts/structure_check.py                  30 random S&P 500 stocks (seed 1), discovery period only
  python scripts/structure_check.py --tickers 60 --seed 2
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

from patternlab.config import index_data_dir, read_raw_config      # noqa: E402
from patternlab.structure import structure_frame, UP, DOWN, SIDEWAYS, NONE   # noqa: E402

DISCOVERY_END = pd.Timestamp("2017-12-31")
TOLS = (0.25, 0.5, 1.0, 1.5, 2.0)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tickers", type=int, default=30)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    cfg = read_raw_config()
    files = sorted(index_data_dir(cfg, "raw").glob("*.parquet"))
    random.seed(a.seed)
    rows = {t: [] for t in TOLS}
    for f in random.sample(files, min(a.tickers, len(files))):
        df = pd.read_parquet(f)
        last = int(df.index.searchsorted(DISCOVERY_END, side="right"))
        if last < 400:
            continue
        for t in TOLS:
            s = structure_frame(df, tol=t).iloc[:last]
            rows[t].append(s)
    print(f"{min(a.tickers, len(files))} stocks, discovery period only. Share of bars by state, and share of bars within "
          f"10 bars of a break:")
    out = []
    for t, frames in rows.items():
        s = pd.concat(frames)
        st = s["state"]
        out.append(dict(tol_atr=t, up=(st == UP).mean(), down=(st == DOWN).mean(), sideways=(st == SIDEWAYS).mean(),
                        mixed=(st == NONE).mean(), bull_break_recent=s["bars_since_bull_break"].notna().mean(),
                        bear_break_recent=s["bars_since_bear_break"].notna().mean(),
                        either_recent=(s["bars_since_bull_break"].notna() | s["bars_since_bear_break"].notna()).mean()))
    print(pd.DataFrame(out).round(3).to_string(index=False))
    s = pd.concat(rows[TOLS[0]])
    print(f"\nDistance to nearest zone (ATR, tolerance-independent): support median {s['dist_support_atr'].median():.2f}, "
          f"missing {s['dist_support_atr'].isna().mean():.1%}; resistance median {s['dist_resistance_atr'].median():.2f}, "
          f"missing {s['dist_resistance_atr'].isna().mean():.1%}")


if __name__ == "__main__":
    main()
