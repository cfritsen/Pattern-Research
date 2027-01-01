from __future__ import annotations
from pathlib import Path
from patternlab.config import index_data_dir
import numpy as np
import pandas as pd
from patternlab.buckets import bucket_feature
from patternlab.universe import in_index_flag
from patternlab.stats import thin_non_overlapping, two_way_cluster_pvalue, breadth
from patternlab.beta import attach_beta

MIN_OCCURRENCES = 300
MIN_PER_STOCK = 30
COST = 0.001


def load_panel(cfg: dict, uni: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    h0 = cfg["horizon"]
    feat_dir = index_data_dir(cfg, "features")
    out_dir = index_data_dir(cfg, "outcomes")
    # A ticker with no feature/outcome file failed an earlier stage (M1 fetch,
    # M2 or M3 -- e.g. Yahoo has no data for it). Skip it here instead of
    # crashing the whole search; the earlier stage already logged the failure.
    available = [t for t in uni["data_ticker"]
                 if (feat_dir / f"{t}.parquet").exists() and (out_dir / f"{t}.parquet").exists()]
    skipped = [t for t in uni["data_ticker"] if t not in set(available)]
    if skipped:
        print(f"Skipping {len(skipped)} ticker(s) with no feature/outcome data: {', '.join(skipped)}")
    if not available:
        raise RuntimeError("No feature/outcome files found for any ticker in this index; "
                           "run Full Rediscovery from the start.")
    from patternlab.humanize import LEGACY_FEATURES
    # a feature file written before 2026-12-24 still has a 'month' column until M2 runs again; it is no longer a feature
    feature_cols = [c for c in pd.read_parquet(feat_dir / f"{available[0]}.parquet").columns
                    if c != "tradable" and c not in LEGACY_FEATURES]
    added_by_ticker = uni.set_index("data_ticker")["date_added"]
    frames = []
    for t in available:
        f = pd.read_parquet(feat_dir / f"{t}.parquet")
        o = pd.read_parquet(out_dir / f"{t}.parquet", columns=[f"fwd_ret_{h0}", f"split_{h0}",
                                                                "up_hit", "down_hit", "tradable"])
        # A price update (update_data = M1 + M2) extends the feature files to the newest bars but not the outcome files
        # (M3, which only a full rediscovery rebuilds), so the features can run past the outcomes. Those newest days have
        # no outcomes yet and are not part of any result: keep only days that have both. (Inner join: identical to the
        # old join whenever the two cover the same days, as they do right after a rediscovery.)
        df = f[feature_cols].join(o, how="inner")
        df["ticker"] = t
        # in_index is applied fresh here, per the active universe's own join
        # dates -- not stored in the shared feature/outcome files, so the
        # same files work correctly no matter which index is loaded.
        df["in_index"] = in_index_flag(df.index, added_by_ticker.get(t)).to_numpy()
        frames.append(df)
    panel = pd.concat(frames)
    panel["bar_pos"] = panel.groupby("ticker").cumcount()
    # Trailing beta per stock and day (prior data only); a diagnostic, not a feature or a pass rule.
    panel = attach_beta(panel)
    panel = panel[panel["tradable"]].copy()
    panel["date"] = panel.index
    panel["year"] = panel["date"].dt.year
    panel.reset_index(drop=True, inplace=True)
    return panel, feature_cols


def build_buckets(panel: pd.DataFrame, feature_cols: list[str], is_disc: pd.Series) -> tuple[pd.DataFrame, dict]:
    frames, edges = {}, {}
    for col in feature_cols:
        if col.startswith(("fwd_ret_", "split_")):
            continue
        b, e = bucket_feature(panel[col], is_disc)
        frames[col] = b
        edges[col] = e
    return pd.DataFrame(frames), edges


def evaluate_condition(sub: pd.DataFrame, market: pd.DataFrame, view: str, h0: int) -> dict | None:
    n = len(sub)
    if n < MIN_OCCURRENCES:
        return None
    keep = thin_non_overlapping(sub["bar_pos"], sub["ticker"], h0)
    thin = sub[keep]

    fwd = thin[f"fwd_ret_{h0}"].astype(float)
    dates_np = thin["date"].to_numpy()
    market_ret = market.reindex(thin["date"])["fwd_ret"].to_numpy()
    # Beta-adjusted expectation (BF-13 beta finding): what the stock would be expected to earn on that day
    # given its trailing beta (prior data only). Occurrences with no beta yet (first ~126 days of a stock's
    # history) are left out. Without a beta column (old callers, tests) beta is 1, the old date-matched Edge.
    beta = thin["beta"].to_numpy(dtype=float) if "beta" in thin.columns else np.ones(len(thin))
    stock_baseline = beta * market_ret
    excess = fwd.to_numpy() - stock_baseline
    valid = ~np.isnan(excess)
    excess, dates_np = excess[valid], dates_np[valid]
    if len(excess) < MIN_OCCURRENCES // 2:
        return None

    raw_baseline_mean = float(market["fwd_ret"].mean())
    # Two-way (date and stock) clustered test (owner approved 2026-12-15). Dates: moving-block bootstrap over
    # consecutive trading days (BF-12, neighbouring 5-day returns overlap). Stocks: cluster-robust variance by
    # ticker (a stock's occurrences share a persistent excess return; shuffled-data z spread 1.32 -> 1.12).
    p, lo, hi = two_way_cluster_pvalue(excess, dates_np, thin["ticker"].to_numpy()[valid], baseline=0.0,
                                       calendar=market.index)
    # Edge is the same quantity the p-value tests: the average beta-adjusted, date-matched excess (each
    # occurrence's return minus beta times the market's average return on that same day). Baseline is then
    # the average expected return on the pattern's own days (beta times the market), so Return = Edge +
    # Baseline still holds. (BF-13 finding vii: the Edge
    # used to be the occurrence mean minus the market's overall mean, which also carried date-timing luck.)
    edge = float(excess.mean())
    matched_baseline = float(np.mean(stock_baseline[valid]))
    matched_return = float(np.mean(fwd.to_numpy()[valid]))
    direction = 1 if edge >= 0 else -1     # bullish / bearish pattern
    # Breadth is measured on the same excess as the Edge, with zero as the baseline: a stock or year counts
    # when its average excess is on the pattern's side of zero. (It used raw returns against the market's
    # overall mean, so a strong market year counted for any pattern. BF-13.)
    s_frac, y_frac = breadth(excess, thin["ticker"].to_numpy()[valid], thin["year"].to_numpy()[valid],
                             0.0, direction)

    hit_col = "up_hit" if direction >= 0 else "down_hit"     # BF-10: hit rate in the pattern's own direction
    mh = thin[hit_col].notna()
    # Average trailing beta of the matched occurrences (diagnostic): a pattern far from 1.0 may be a beta
    # effect (high-beta stocks beating a rising market) rather than timing information.
    betas = beta[valid]
    avg_beta = float(np.nanmean(betas)) if betas.size and not np.isnan(betas).all() else float("nan")
    return dict(
        n_occurrences=int(n), n_thinned=int(len(thin)),
        mean_fwd_return=matched_return, baseline_mean=matched_baseline,
        hit_rate=float(thin.loc[mh, hit_col].mean()) if mh.any() else float("nan"),
        baseline_hit_rate=float("nan"),
        effect=edge,
        p_value=p, ci_low=lo, ci_high=hi,
        breadth_stocks=s_frac, breadth_years=y_frac, avg_beta=avg_beta,
    )