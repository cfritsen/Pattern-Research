"""Pattern-alone-in-R (spec 2026-12-15): what the passed bullish patterns earn when traded by themselves.

  python scripts/pattern_r.py --index sp500
  python scripts/pattern_r.py --sandbox data/_shuffle_test_sp500_s20261215 --tickers 30     (trial on SHUFFLED data)

Rule sets: atr_1.5R, atr_2R, atr_3R, atr_trail, pattern_exit (all with a 2 ATR stop, no time stop; see
patternlab/pattern_r.py for the design and the decision rule). The patterns are the bullish All Data passes of the
index's results database (read only; nothing is written to any database). With --sandbox the prices and features are the
shuffled ones, the patterns are still the real index's pattern definitions, and the result is a null: no cell should
show a real edge. Writes reports/pattern_r_<index>[_shuffled][_tN].csv (every cell) and ..._baseline.csv.
"""
from __future__ import annotations
import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from patternlab.config import cost_for, load_config                                 # noqa: E402
from patternlab.pattern_r import RULES, run                                        # noqa: E402
from patternlab.search import build_buckets, load_panel                            # noqa: E402
from patternlab.universe_fetch import get_universe                                  # noqa: E402

CELL_Z = 4.5          # this family's own cutoff (owner, 2026-12-15): the shuffle null reached 4.43 (discovery); the signal stage keeps 4


def bullish_patterns(db_path: Path) -> pd.DataFrame:
    """Bullish All Data passes (discovery) of the latest single and pair runs, read only."""
    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    last = pd.read_sql("SELECT MAX(run_id) r FROM runs GROUP BY n_conditions", c)["r"].tolist()
    d = pd.read_sql(
        f"SELECT p.pattern_id, p.conditions_json FROM pattern_results_pooled r JOIN patterns p USING(pattern_id) "
        f"WHERE r.run_id IN ({','.join(map(str, last))}) AND r.split='discovery' AND r.view='all' AND r.passed=1 AND r.effect>0", c)
    d["conditions"] = d["conditions_json"].map(lambda j: [(x["feature"], int(x["bucket"])) for x in json.loads(j)])
    return d[["pattern_id", "conditions"]].drop_duplicates("pattern_id").reset_index(drop=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--index", default=None)
    ap.add_argument("--tickers", type=int, default=None, help="quick trial on the first N stocks")
    ap.add_argument("--sandbox", default=None, help="a shuffle sandbox folder: run on its shuffled data")
    ap.add_argument("--draws", type=int, default=20)
    ap.add_argument("--seed", type=int, default=20261215)
    a = ap.parse_args()
    if a.sandbox:
        os.environ["PATTERNLAB_CONFIG"] = str(Path(a.sandbox) / "config_shuffle.yaml")
    cfg = load_config()
    if a.sandbox:
        cfg["data_dir"] = str(Path(a.sandbox).resolve())
        cfg["report_dir"] = str(Path(a.sandbox).resolve() / "reports")
    elif a.index:
        cfg["index"] = a.index
    index = cfg["index"]
    uni = get_universe(cfg)
    cost = cost_for(cfg)
    t0 = time.time()
    panel, feature_cols = load_panel(cfg, uni)
    h0 = cfg["horizon"]
    buckets, _ = build_buckets(panel, feature_cols, panel[f"split_{h0}"] == 0)
    if a.tickers:
        keep = panel["ticker"].drop_duplicates().head(a.tickers)
        m = panel["ticker"].isin(set(keep)).to_numpy()
        panel, buckets = panel[m].reset_index(drop=True), buckets[m].reset_index(drop=True)
    pats = bullish_patterns(ROOT / "data" / f"results_{index}.db")
    print(f"Index {index}, cost {cost:.2%}, {len(pats)} bullish passed patterns, panel {len(panel):,} rows "
          f"({panel['ticker'].nunique()} stocks), {a.draws} draws ({time.time() - t0:.0f}s). "
          f"{'SHUFFLED DATA: every cell should show nothing.' if a.sandbox else ''}")
    cells, base, trades = run(cfg, panel, buckets, pats, cost, seed=a.seed, n_draws=a.draws)
    print(f"\nBaseline of the pattern-free stock-days and trade lengths ({time.time() - t0:.0f}s in total):")
    print(base.round(3).to_string(index=False))
    if cells.empty:
        print("No cells.")
        return
    j = cells[cells["status"] == "judged"]
    print(f"\nCells: {len(cells)} ({len(j)} judged). Per rule set and split (judged cells):")
    summ = j.groupby(["rule_set", "split"]).agg(cells=("z", "size"), mean_excess=("mean_excess", "mean"),
                                                median_trades=("n_trades", "median"), median_bars=("median_bars_held", "median"),
                                                z_ge_cutoff=("z", lambda s: int((s >= CELL_Z).sum())),
                                                max_z=("z", "max"), sd_z=("z", "std"))
    print(summ.round(3).to_string())
    conf = j[j["split"] == 1]
    print(f"\nConfirm-period cells with z >= {CELL_Z} and positive excess "
          f"({'null expected: 0' if a.sandbox else 'cutoff 4.5 set from one S&P 500 shuffle'}): "
          f"{int(((conf['z'] >= CELL_Z) & (conf['mean_excess'] > 0)).sum())}")
    out = ROOT / "reports" / (f"pattern_r_{index}{'_shuffled' if a.sandbox else ''}"
                              f"{'_t' + str(a.tickers) if a.tickers else ''}")
    out.parent.mkdir(exist_ok=True)
    cells.to_csv(f"{out}.csv", index=False)
    base.to_csv(f"{out}_baseline.csv", index=False)
    print(f"\nSaved {out}.csv  ({time.time() - t0:.0f}s)")


if __name__ == "__main__":
    main()
