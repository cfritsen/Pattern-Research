"""Signal-stage shuffle test: calibrates the z cutoff of the signal stage (m7_signals.py).

Takes the REAL index's passed patterns and tests them on SHUFFLED price data (the same shuffled data as the
pattern-stage shuffle test). The shuffled data has no real time structure, so a pattern has nothing to add to the
structure-break signal there. Whatever the stage still "finds" is false discovery from the stage's own machinery
(drift, beta, volatility and stock mix of the pattern subsets, thinning, the bootstrap).

  python scripts/signal_shuffle_test.py --index sp600
  python scripts/signal_shuffle_test.py --index sp600 --seed 20261213     (use an existing shuffle sandbox)
  python scripts/signal_shuffle_test.py --index sp500 --tickers 40        (quick trial, builds its own sandbox)
  python scripts/signal_shuffle_test.py --index sp500 --demean            (drift removed)
  python scripts/signal_shuffle_test.py --index sp500 --rotate            (rotation null, see below)

--rotate: each pattern's true/false days are also shifted in time per stock by a random offset (at least 252
bars). That keeps how often and how long the pattern is true for each stock and removes its link to the timing of
the setups. On the shuffled data it isolates the stage's own machinery.

If the sandbox for that index and seed already exists from the pattern-stage shuffle test, it is reused as it
is (features and outcomes are already there). Otherwise it is built and only M2-M3 are run. Nothing real is
written: the real results database is only read.

It reports, for a ladder of z cutoffs, how many cells would pass in the shuffled data (the null). A usable
cutoff is one with 0 passes in every shuffle you run. Choosing the cutoff is the owner's decision and is made
from these null counts only, never from the real run's results.
"""
from __future__ import annotations
import argparse
import os
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from patternlab.config import cost_for, load_config, read_raw_config          # noqa: E402
from patternlab.search import build_buckets, load_panel                       # noqa: E402
from patternlab.signal_stage import FAMILIES, FAMILY, read_passed_patterns, run_stage           # noqa: E402
from patternlab.universe_fetch import get_universe                            # noqa: E402
import shuffle_test as st                                                     # noqa: E402

LADDER = [3, 4, 5, 6, 7, 8]


def pooled_null(cfg, panel, buckets, patterns, cost, rotations: int, t0: float, family: str = FAMILY) -> None:
    """The pooled tests on the shuffled world: the whole discovery-veto-then-confirm flow, then the pooled test of the
    survivors and of the warnings. One draw is the plain shuffled data, the others rotate each pattern's days in time.
    The replay is computed once per split and reused. Several worlds (shuffle seeds) are needed too: the baseline's
    shared offset differs between worlds and moves every pooled number with it."""
    from patternlab.signal_stage import compute_cells, discovery_carry, pooled_report
    quiet = lambda *_: None
    cache: dict = {}
    plan = [None] + list(range(rotations))
    rows = []
    for k, rot in enumerate(plan):
        rs_d = None if rot is None else 1000 + 2 * rot
        rs_c = None if rot is None else 1001 + 2 * rot
        dcells, _ = compute_cells(cfg, panel, buckets, patterns, cost, log=quiet if cache else print, split=0,
                                  rotate_seed=rs_d, cache=cache, family=family)
        dcells["carry"] = discovery_carry(dcells)
        keep = dcells[dcells["carry"].isin(["survivor", "warning"])]
        only = set(zip(keep["pattern_id"].astype(int), keep["rule_set"]))
        carry_map = {(int(p), r): c for p, r, c in zip(keep["pattern_id"], keep["rule_set"], keep["carry"])}
        detail: list = []
        extras: dict = {}
        compute_cells(cfg, panel, buckets, patterns, cost, log=quiet if 1 in cache else print, split=1,
                      only=only, rotate_seed=rs_c, detail_out=detail, extras=extras, cache=cache, family=family)
        pooled = pooled_report(pd.concat(detail, ignore_index=True) if detail else pd.DataFrame(), carry_map,
                               extras.get("base_reps", {}), FAMILIES[family])
        head = pooled[pooled["side"] == "all"].set_index("carry") if len(pooled) else pd.DataFrame()
        rec = dict(draw="plain shuffle" if rot is None else f"rotation {rot}",
                   survivors=int((keep["carry"] == "survivor").sum()), warnings=int((keep["carry"] == "warning").sum()))
        for c in ("survivor", "warning"):
            if c in head.index:
                rec[f"{c}_trades"] = int(head.loc[c, "n_trades"])
                rec[f"{c}_effect"] = float(head.loc[c, "effect"])
                rec[f"{c}_z"] = float(head.loc[c, "z_adj"])
        rows.append(rec)
        print(f"  draw {k + 1}/{len(plan)} done ({time.time() - t0:.0f}s): survivors z {rec.get('survivor_z', float('nan')):+.2f}, "
              f"warnings z {rec.get('warning_z', float('nan')):+.2f}", flush=True)
    res = pd.DataFrame(rows)
    print("\nPooled tests on shuffled data (adjusted z, trades counted once, date-clustered):")
    with pd.option_context("display.width", 200):
        print(res.round(3).to_string(index=False))
    for c, sign in (("survivor", 1), ("warning", -1)):
        z = res.get(f"{c}_z")
        if z is not None and z.notna().any():
            print(f"\n{c}s pooled z over {int(z.notna().sum())} draws: mean {z.mean():+.2f}, sd {z.std(ddof=0):.2f}, "
                  f"min {z.min():+.2f}, max {z.max():+.2f}")
    print("\nA pooled cutoff has to sit clearly above the largest survivor z (and below the most negative warning z) "
          "seen across worlds. One world is not enough, run the other shuffle seeds too.")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--index", default=None)
    ap.add_argument("--seed", type=int, default=20261213)
    ap.add_argument("--tickers", type=int, default=None)
    ap.add_argument("--demean", action="store_true")
    ap.add_argument("--rotate", action="store_true", help="rotation null: shift each pattern's days in time per stock")
    ap.add_argument("--rotate-seed", type=int, default=7)
    ap.add_argument("--pooled", action="store_true", help="pooled null: discovery-veto-then-confirm flow, pooled tests per draw")
    ap.add_argument("--rotations", type=int, default=5, help="with --pooled: number of rotated draws besides the plain one")
    ap.add_argument("--sandbox", default=None)
    ap.add_argument("--family", choices=sorted(FAMILIES), default=FAMILY, help="signal family to test on the shuffled data")
    a = ap.parse_args()

    real = read_raw_config(os.environ.get("PATTERNLAB_CONFIG") or str(ROOT / "config.yaml"))
    if a.index:
        real["index"] = a.index
    index = real["index"]
    real_dir = Path(real["data_dir"]) if Path(real["data_dir"]).is_absolute() else ROOT / real["data_dir"]
    real["data_dir"] = str(real_dir)
    tag = f"_shuffle_test_{index}_s{a.seed}" + ("_demean" if a.demean else "")
    if a.tickers:
        tag += f"_t{a.tickers}_signals"
    sandbox = Path(a.sandbox) if a.sandbox else real_dir / tag
    cfg_path = sandbox / "config_shuffle.yaml"
    t0 = time.time()

    if cfg_path.exists() and (sandbox / index / "features").exists() and (sandbox / index / "outcomes").exists():
        print(f"Reusing sandbox {sandbox}")
    else:
        st.build_sandbox(real, sandbox, a.seed, a.tickers, a.demean)
        print("Running M2-M3 on the shuffled data:")
        st.run_stages(cfg_path, stages=st.STAGES[:2])

    # patterns come from the REAL results database, read-only
    real_db = real_dir / f"results_{index}.db"
    conn = sqlite3.connect(f"file:{real_db}?mode=ro", uri=True)
    patterns = read_passed_patterns(conn)
    conn.close()
    print(f"Real passed patterns tested on shuffled data: {len(patterns)}")

    os.environ["PATTERNLAB_CONFIG"] = str(cfg_path)
    cfg = load_config()
    cfg["data_dir"] = str(sandbox.resolve())                     # the sandbox's own folders, whatever paths its config holds
    cfg["report_dir"] = str(sandbox.resolve() / "reports")
    uni = get_universe(cfg)
    h0 = cfg["horizon"]
    cost = cost_for(cfg)
    panel, feature_cols = load_panel(cfg, uni)
    is_disc = panel[f"split_{h0}"] == 0
    buckets, _ = build_buckets(panel, feature_cols, is_disc)
    print(f"Shuffled panel: {len(panel):,} rows ({time.time() - t0:.0f}s)")

    if a.pooled:
        print(f"\nPooled null: 1 plain draw and {a.rotations} rotations on {sandbox.name}")
        pooled_null(cfg, panel, buckets, patterns, cost, a.rotations, t0, a.family)
        return

    # z cutoff 0 here: 'passed' then means BH + effect > 0 + mean R > 0, and the ladder below applies the cutoffs
    cells, baseline = run_stage(cfg, panel, buckets, patterns, cost, z_cutoff=0.0,
                                rotate_seed=a.rotate_seed if a.rotate else None, family=a.family)
    judged = cells[cells["status"] == "judged"]
    if len(judged):
        from patternlab.stats import benjamini_hochberg as _bh
        raw_ok = _bh(judged["p_value"].to_numpy(float), q=0.05) & (judged["effect"].to_numpy() > 0) & (judged["mean_r"].to_numpy() > 0)
        cand = judged[raw_ok]
    else:
        cand = judged
    suffix = "" if a.family == FAMILY else f"_{a.family}"
    out_path = sandbox / (f"signal_null_cells_rotated{suffix}.csv" if a.rotate else f"signal_null_cells{suffix}.csv")
    cells.to_csv(out_path, index=False)

    print(f"\nShuffled data, {index}: {len(cells)} cells, {len(judged)} judged, {int((cells['status'] == 'too_few').sum())} too few")
    if len(judged):
        pos = judged["effect"] > 0
        print(f"Largest z among judged cells: {judged['z'].max():.2f}   (cells with effect > 0: {int(pos.sum())} of {len(judged)})")
        print(f"Centering of the null (a centered null has a mean z near 0 and about half the cells positive):")
        print(f"  mean z {judged['z'].mean():+.2f}, median z {judged['z'].median():+.2f}, "
              f"mean effect {judged['effect'].mean():+.3f} R, cells with effect > 0: {pos.mean():.1%}")
        if "mean_risk" in judged and judged["mean_risk"].notna().sum() > 10:
            rel = judged["mean_risk"] / judged["base_mean_risk"]
            tert = pd.qcut(rel, 3, labels=["tighter stops", "similar", "wider stops"], duplicates="drop")
            print(f"  effect by stop distance relative to the baseline's (is it cost in R?):")
            print(judged.groupby(tert, observed=True).agg(cells=("effect", "size"), mean_effect=("effect", "mean"),
                  mean_z=("z", "mean")).round(3).to_string())
            print(f"  correlation of effect with relative stop distance: {np.corrcoef(rel, judged['effect'])[0, 1]:+.2f}")
    if len(judged) and "z_adj" in judged:
        from scipy.stats import norm
        from patternlab.stats import benjamini_hochberg
        print("\nShared offset per side and rule set (the cells of one group are compared with the same baseline):")
        grp = judged.groupby(["side", "rule_set"]).agg(cells=("z", "size"), mean_effect=("effect", "mean"),
                                                       mean_z=("z", "mean"), sd_z=("z", "std"),
                                                       baseline_se=("base_se", "mean"), mean_z_adj=("z_adj", "mean"),
                                                       sd_z_adj=("z_adj", "std")).round(3)
        print(grp.to_string())
        za = judged["z_adj"].to_numpy(float)
        p_adj = 2 * (1 - norm.cdf(np.abs(za)))
        ok = benjamini_hochberg(p_adj, q=0.05) & (judged["effect"].to_numpy() > 0) & (judged["mean_r"].to_numpy() > 0)
        print(f"\nWith the baseline's own uncertainty added to each cell's error (z adjusted, comparison only):")
        print(f"  mean z {za.mean():+.2f}, largest z {za.max():.2f}")
        print(f"{'z cutoff':>9} {'null passes':>12}")
        for zc in LADDER:
            print(f"{zc:>9} {int((ok & (np.abs(za) >= zc)).sum()):>12}")
    print(f"\nCells that would pass at each z cutoff in the shuffled data (unadjusted z, BH 5%, effect > 0, mean R > 0):")
    print(f"{'z cutoff':>9} {'null passes':>12}")
    for z in LADDER:
        print(f"{z:>9} {int((cand['z'].abs() >= z).sum()) if len(cand) else 0:>12}")
    print(f"\nBH-only passes (no z cutoff): {len(cand)}")
    if len(cand):
        with pd.option_context("display.width", 200):
            print(cand.sort_values("z", ascending=False).head(10)[["pattern_id", "side", "rule_set", "n_trades", "mean_r",
                  "base_mean_r", "effect", "z"]].round(3).to_string(index=False))
    print(f"\nPer-cell results saved to {out_path}  ({time.time() - t0:.0f}s)")
    print("A usable cutoff has 0 null passes in every shuffle you run (try a second seed and --demean).")


if __name__ == "__main__":
    main()
