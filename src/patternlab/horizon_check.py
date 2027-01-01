"""Cross-horizon check (spec 2026-12-28): does a pattern's edge keep growing after day 5, or stop?

The search measures every pattern over ONE horizon (5 bars). The outcome files already hold forward returns for 1, 5,
10 and 20 bars, so the patterns that passed at the search horizon can be re-measured at the others without a new
discovery. Read only: nothing here writes to a database or to the data folder.

For each passed bullish pattern, horizon and split (discovery, confirm) it repeats the search's own measurement:
  - occurrences of the pattern in that horizon's split (each horizon uses its own purged split_<h> labels),
  - thinned so no two kept occurrences of a stock are closer than that horizon,
  - excess = forward return minus (trailing beta x the market's average return over the same bars on the same day),
  - the two-way (date and stock) clustered test of the mean excess.
Limits (see the script's report text): the patterns were SELECTED for their 5-day behaviour, so this says what happens to
today's patterns later on, not whether a 20-day discovery would find better ones; the entry is the signal day's close
(as in the search), not the next open; patterns overlap heavily, so counts of patterns are not independent evidence.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

from patternlab.config import index_data_dir
from patternlab.stats import N_BOOTSTRAP, thin_non_overlapping, two_way_cluster_pvalue

HORIZONS = (1, 5, 10, 20)
MIN_THINNED = 50          # fewer kept occurrences than this: the cell is reported but not judged


def bullish_patterns(db_path: Path) -> pd.DataFrame:
    """Bullish All Data discovery passes of the latest single and pair runs. Opened read only."""
    c = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    try:
        last = pd.read_sql("SELECT MAX(run_id) r FROM runs GROUP BY n_conditions", c)["r"].tolist()
        d = pd.read_sql(
            f"SELECT p.pattern_id, p.conditions_json FROM pattern_results_pooled r JOIN patterns p USING(pattern_id) "
            f"WHERE r.run_id IN ({','.join(map(str, last))}) AND r.split='discovery' AND r.view='all' "
            f"AND r.passed=1 AND r.effect>0", c)
    finally:
        c.close()
    d["conditions"] = d["conditions_json"].map(lambda j: [(x["feature"], int(x["bucket"])) for x in json.loads(j)])
    return d[["pattern_id", "conditions"]].drop_duplicates("pattern_id").reset_index(drop=True)


def add_horizons(panel: pd.DataFrame, cfg: dict, horizons=HORIZONS) -> pd.DataFrame:
    """Adds fwd_ret_<h> and split_<h> for every horizon that the panel does not carry yet (read from the outcome files)."""
    need = [h for h in horizons if f"fwd_ret_{h}" not in panel.columns]
    if not need:
        return panel
    out_dir = index_data_dir(cfg, "outcomes")
    cols = [c for h in need for c in (f"fwd_ret_{h}", f"split_{h}")]
    frames = []
    for t in pd.unique(panel["ticker"]):
        o = pd.read_parquet(out_dir / f"{t}.parquet", columns=cols)
        o["ticker"] = t
        o["date"] = o.index
        frames.append(o)
    extra = pd.concat(frames, ignore_index=True)
    return panel.merge(extra, on=["ticker", "date"], how="left")


def market_by_split(panel: pd.DataFrame, h: int) -> dict[int, pd.DataFrame]:
    """The market's average forward return per date at horizon h, per split value (0 discovery, 1 confirm)."""
    out = {}
    for s in (0, 1):
        m = panel[panel[f"split_{h}"] == s]
        out[s] = m[[f"fwd_ret_{h}", "date"]].rename(columns={f"fwd_ret_{h}": "fwd_ret"}).groupby("date").mean()
    return out


def evaluate_cell(sub: pd.DataFrame, market: pd.DataFrame, h: int, n_boot: int = N_BOOTSTRAP) -> dict:
    """One pattern's occurrences (sub) at horizon h against that horizon's market series."""
    n_raw = len(sub)
    if n_raw == 0:
        return dict(n_raw=0, n_thinned=0, status="none")
    thin = sub[thin_non_overlapping(sub["bar_pos"], sub["ticker"], h)]
    fwd = thin[f"fwd_ret_{h}"].astype(float).to_numpy()
    market_ret = market.reindex(thin["date"])["fwd_ret"].to_numpy()
    beta = thin["beta"].to_numpy(dtype=float) if "beta" in thin.columns else np.ones(len(thin))
    excess = fwd - beta * market_ret
    ok = ~np.isnan(excess)
    excess = excess[ok]
    cell = dict(n_raw=int(n_raw), n_thinned=int(ok.sum()), status="few")
    if len(excess) < MIN_THINNED:
        return cell
    p, lo, hi = two_way_cluster_pvalue(excess, thin["date"].to_numpy()[ok], thin["ticker"].to_numpy()[ok],
                                       baseline=0.0, calendar=market.index, n_boot=n_boot)
    se = (hi - lo) / 3.92 if np.isfinite(hi) and np.isfinite(lo) else float("nan")
    mean = float(excess.mean())
    cell.update(status="judged", mean_excess=mean, hit_excess=float((excess > 0).mean()),
                z=(mean / se) if se and np.isfinite(se) and se > 0 else float("nan"),
                mean_return=float(np.nanmean(fwd[ok])))
    return cell


def run(panel: pd.DataFrame, buckets: pd.DataFrame, patterns: pd.DataFrame, horizons=HORIZONS,
        n_boot: int = N_BOOTSTRAP, log=print) -> pd.DataFrame:
    """Every pattern x horizon x split cell. panel needs fwd_ret_/split_ columns for every horizon (add_horizons)."""
    markets = {h: market_by_split(panel, h) for h in horizons}
    split_vals = {h: panel[f"split_{h}"].to_numpy() for h in horizons}
    rows = []
    for n_done, pat in enumerate(patterns.itertuples(index=False), 1):
        truth = np.ones(len(panel), dtype=bool)
        for feature, bucket in pat.conditions:
            truth &= (buckets[feature].to_numpy() == bucket)
        if truth.any():
            for h in horizons:
                for s, name in ((0, "discovery"), (1, "confirm")):
                    sub = panel[truth & (split_vals[h] == s)]
                    c = evaluate_cell(sub, markets[h][s], h, n_boot)
                    c.update(pattern_id=int(pat.pattern_id), horizon=h, split=name)
                    rows.append(c)
        if n_done % 25 == 0:
            log(f"  patterns: {n_done}/{len(patterns)}")
    return pd.DataFrame(rows)


def summarize(cells: pd.DataFrame, horizons=HORIZONS) -> pd.DataFrame:
    """One row per split and horizon over the patterns judged at EVERY horizon of that split (so the rows compare like
    with like): how many patterns, the average and median excess, the share that is positive, the average per bar, and
    the average z."""
    out = []
    for split, g in cells.groupby("split"):
        j = g[g["status"] == "judged"]
        counts = j.groupby("pattern_id")["horizon"].nunique()
        full = counts[counts == len(horizons)].index
        j = j[j["pattern_id"].isin(full)]
        for h in horizons:
            x = j[j["horizon"] == h]
            if x.empty:
                continue
            out.append(dict(split=split, horizon=h, patterns=len(x), mean_excess=x["mean_excess"].mean(),
                            median_excess=x["mean_excess"].median(), share_positive=(x["mean_excess"] > 0).mean(),
                            excess_per_bar=x["mean_excess"].mean() / h, mean_z=x["z"].mean(),
                            median_cases=x["n_thinned"].median()))
    return pd.DataFrame(out)


def increments(cells: pd.DataFrame, horizons=HORIZONS, split: str = "confirm") -> pd.DataFrame:
    """For each pair of neighbouring horizons, the pattern-level change in mean excess (later minus earlier) over the
    patterns judged at both, on the given split: the average change and the share of patterns whose excess grew.
    Patterns overlap, so treat the share as descriptive, not as a test."""
    j = cells[(cells["split"] == split) & (cells["status"] == "judged")]
    wide = j.pivot(index="pattern_id", columns="horizon", values="mean_excess")
    rows = []
    for a, b in zip(horizons[:-1], horizons[1:]):
        if a in wide and b in wide:
            d = (wide[b] - wide[a]).dropna()
            if len(d):
                rows.append(dict(split=split, from_h=a, to_h=b, patterns=len(d), mean_change=d.mean(),
                                 median_change=d.median(), share_grew=(d > 0).mean()))
    return pd.DataFrame(rows)
