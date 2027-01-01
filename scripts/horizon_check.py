"""Cross-horizon check: do the passed bullish patterns keep earning after day 5? (spec 2026-12-28; read only)

  python scripts/horizon_check.py --index sp500
  python scripts/horizon_check.py --index sp500 --tickers 40        (quick trial on the first 40 stocks)

To read the INSTALLED app's data, point the program at its data folder first (PowerShell, from the project folder):
  $env:PATTERNLAB_HOME = "C:\\ProgramData\\PatternResearch"
  .venv\\Scripts\\python.exe scripts\\horizon_check.py --index sp500
Opens the results database read only and only reads the stored outcome files; the CSV files go to the PROJECT's reports
folder (reports/horizon_check_<index>*.csv), never into the data folder. Run it when no job is running.
"""
from __future__ import annotations
import argparse
import sys
import time
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from patternlab import horizon_check as hc                                    # noqa: E402
from patternlab.config import load_config                                     # noqa: E402
from patternlab.search import build_buckets, load_panel                       # noqa: E402
from patternlab.universe import load_snapshot                                 # noqa: E402

NOTES = """How to read this
- Excess = return over the market's return on the same days, scaled by each stock's beta (the search's own measure).
- 'confirm' rows are the honest ones; 'discovery' rows are the period the patterns were picked on at 5 days (flattering at 5).
- If the average excess at 10 and 20 days is about the same as at 5, the edge is front-loaded and holding longer adds
  risk, not return. If it keeps rising roughly in step with the days held, the edge persists.
- Longer horizons keep fewer cases (occurrences must be a horizon apart), so their numbers are noisier.
- Patterns were chosen for their 5-day behaviour: this does not say a 20-day discovery would find better ones.
- Entry is the signal day's close, as in the search (a real entry is the next open); costs are not subtracted."""


def check_consistent(cfg: dict, uni: pd.DataFrame, sample: int = 25) -> None:
    """Every outcome day must also be a feature day. Features may run PAST the outcomes (a price update rebuilds features,
    not outcomes; those newest days are ignored); outcomes with no matching feature day mean the folders come from
    different runs: say so instead of silently mixing them."""
    from patternlab.config import index_data_dir
    fdir, odir = index_data_dir(cfg, "features"), index_data_dir(cfg, "outcomes")
    bad = []
    for t in list(uni["data_ticker"])[:sample]:
        fp, op = fdir / f"{t}.parquet", odir / f"{t}.parquet"
        if fp.exists() and op.exists() and not pd.read_parquet(op, columns=["tradable"]).index.isin(
                pd.read_parquet(fp, columns=["tradable"]).index).all():
            bad.append(t)
    if bad:
        raise SystemExit(f"Outcome files have days that the feature files lack (for example {', '.join(bad[:3])}): "
                         "they come from different runs. Run Full Rediscovery for this index, then run this again.")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--index", default=None)
    ap.add_argument("--tickers", type=int, default=None, help="quick trial on the first N stocks")
    a = ap.parse_args()
    cfg = load_config()
    if a.index:
        cfg["index"] = a.index
    index = cfg["index"]
    data_dir = Path(cfg["data_dir"])
    snaps = sorted((data_dir / "universe").glob(f"{index}_*.csv"))
    if not snaps:
        raise SystemExit(f"No universe snapshot for {index} in {data_dir}. Run the pipeline for this index first.")
    uni = load_snapshot(snaps[-1])
    t0 = time.time()
    check_consistent(cfg, uni)
    panel, feature_cols = load_panel(cfg, uni)
    h0 = cfg["horizon"]
    buckets, _ = build_buckets(panel, feature_cols, panel[f"split_{h0}"] == 0)
    if a.tickers:
        keep = panel["ticker"].drop_duplicates().head(a.tickers)
        m = panel["ticker"].isin(set(keep)).to_numpy()
        panel, buckets = panel[m].reset_index(drop=True), buckets[m].reset_index(drop=True)
    panel = hc.add_horizons(panel, cfg)
    pats = hc.bullish_patterns(data_dir / f"results_{index}.db")
    print(f"Index {index}, data in {data_dir}\n{len(pats)} bullish passed patterns (search horizon {h0}), panel {len(panel):,} rows, "
          f"{panel['ticker'].nunique()} stocks, horizons {hc.HORIZONS} ({time.time() - t0:.0f}s to load)")
    cells = hc.run(panel, buckets, pats)
    if cells.empty:
        print("No cells.")
        return
    summ = hc.summarize(cells)
    inc = pd.concat([hc.increments(cells, split="confirm"), hc.increments(cells, split="discovery")])
    pd.options.display.float_format = lambda x: f"{x:.4f}"
    print("\nAverage excess per horizon, over the patterns measured at every horizon:")
    print(summ.to_string(index=False))
    print("\nChange in a pattern's excess from one horizon to the next:")
    print(inc.to_string(index=False))
    print("\n" + NOTES)
    out = ROOT / "reports" / f"horizon_check_{index}{'_t' + str(a.tickers) if a.tickers else ''}"
    out.parent.mkdir(exist_ok=True)
    cells.to_csv(f"{out}.csv", index=False)
    summ.to_csv(f"{out}_summary.csv", index=False)
    inc.to_csv(f"{out}_changes.csv", index=False)
    print(f"\nSaved {out}.csv, _summary.csv, _changes.csv  ({time.time() - t0:.0f}s)")


if __name__ == "__main__":
    main()
