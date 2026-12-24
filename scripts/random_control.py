"""Random-entry control for the unconditional signals (spec 2026-12-14).

  python scripts/random_control.py --index sp500 --family structure_break
  python scripts/random_control.py --index sp500 --family bounce
  python scripts/random_control.py --sandbox data/_shuffle_test_sp600_s20261213_t30_signals --family bounce   (trial on shuffled data)

Compares the signal's own R (every setup, no pattern, thinned as in the signal stage) with matched-risk market entries
drawn on the same dates (other stocks) and in the same stocks (other days), in the discovery AND the confirm period.
Nothing is written to any database. No pattern is involved, so no period is spent. See patternlab/random_control.py
for the design and the decision rule.
"""
from __future__ import annotations
import argparse
import os
import sys
import time
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from patternlab.config import cost_for, load_config                                 # noqa: E402
from patternlab.random_control import N_DRAWS, run_control, verdict                 # noqa: E402
from patternlab.search import load_panel                                           # noqa: E402
from patternlab.signal_stage import FAMILIES, FAMILY, prepare_split                 # noqa: E402
from patternlab.universe_fetch import get_universe                                  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--index", default=None)
    ap.add_argument("--family", choices=sorted(FAMILIES), default=FAMILY)
    ap.add_argument("--draws", type=int, default=N_DRAWS, help="random entries per signal trade and control")
    ap.add_argument("--seed", type=int, default=20261214)
    ap.add_argument("--tickers", type=int, default=None, help="quick trial on the first N stocks")
    ap.add_argument("--match-regime", action="store_true",
                    help="fib_wk only: random entries must be made in the same weekly trend as the signal (default: any day)")
    ap.add_argument("--sandbox", default=None, help="a shuffle sandbox folder: run on its shuffled data")
    a = ap.parse_args()
    if a.sandbox:
        os.environ["PATTERNLAB_CONFIG"] = str(Path(a.sandbox) / "config_shuffle.yaml")
    cfg = load_config()
    if a.sandbox:
        cfg["data_dir"] = str(Path(a.sandbox).resolve())
        cfg["report_dir"] = str(Path(a.sandbox).resolve() / "reports")
    elif a.index:
        cfg["index"] = a.index
    uni = get_universe(cfg)
    cost = cost_for(cfg)
    t0 = time.time()
    panel, _ = load_panel(cfg, uni)
    if a.tickers:
        keep = panel["ticker"].drop_duplicates().head(a.tickers)
        panel = panel[panel["ticker"].isin(set(keep))].reset_index(drop=True)
    print(f"Family {a.family}, index {cfg['index']}, cost {cost:.2%}, {a.draws} draws per signal trade and control. "
          f"Panel {len(panel):,} rows ({time.time() - t0:.0f}s)")
    by_split = {}
    for label, split in (("discovery", 0), ("confirm", 1)):
        print(f"\n=== {label.upper()} period ===")
        P = prepare_split(cfg, panel, cost, split, family=a.family)
        res = run_control(cfg, P, cost, a.family, n_draws=a.draws, seed=a.seed, match_regime=a.match_regime)
        by_split[label] = res
        cols = ["side", "rule_set", "n_signal_trades", "signal_r", "mean_risk_atr"]
        for c in ("date", "stock"):
            cols += [f"{c}_control_r", f"{c}_effect", f"{c}_lo", f"{c}_hi"]
        with pd.option_context("display.width", 250, "display.max_columns", 30):
            print(res[[c for c in cols if c in res]].round(3).to_string(index=False))
        print(f"({time.time() - t0:.0f}s)")
    v = verdict(by_split)
    print("\n=== VERDICT (effect = signal R minus matched random-entry R; BEATS RANDOM needs the lower end of the "
          "95% interval above 0 in all four comparisons) ===")
    with pd.option_context("display.width", 250, "display.max_columns", 30):
        print(v.round(3).to_string(index=False))
    out = ROOT / "reports" / f"random_control_{cfg['index']}_{a.family}{'_regime' if a.match_regime else ''}{'_shuffled' if a.sandbox else ''}.csv"
    out.parent.mkdir(exist_ok=True)
    pd.concat([d.assign(period=k) for k, d in by_split.items()]).to_csv(out, index=False)
    print(f"\nSaved {out}  ({time.time() - t0:.0f}s)")


if __name__ == "__main__":
    main()
