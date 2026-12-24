from __future__ import annotations
import math
import numpy as np
import pandas as pd

RNG_SEED = 12345
N_BOOTSTRAP = 2000


def thin_non_overlapping(bar_pos, ticker, horizon: int) -> np.ndarray:
    """Boolean mask keeping the first occurrence per ticker, then any later
    occurrence whose bar_pos is at least `horizon` actual trading bars after
    the last kept occurrence's bar_pos (not `horizon` OCCURRENCES later --
    that was a bug in the original version: it under-thinned occurrences that
    followed shortly, by occurrence count, after a separate burst elsewhere
    in the ticker's history, even when the two were far apart in real time)."""
    pos = np.asarray(bar_pos)
    tick = np.asarray(ticker)
    df = pd.DataFrame({"pos": pos, "ticker": tick})
    keep = np.zeros(len(tick), dtype=bool)
    for _, idx in df.groupby("ticker").groups.items():
        idx = np.asarray(idx)
        order = idx[np.argsort(pos[idx])]
        last_kept_pos = -10**9
        for i in order:
            if pos[i] - last_kept_pos >= horizon:
                keep[i] = True
                last_kept_pos = pos[i]
    return keep


def bh_qvalues(pvals: np.ndarray) -> np.ndarray:
    """Benjamini-Hochberg adjusted p-values (q-values), monotone by construction."""
    n = len(pvals)
    if n == 0:
        return np.array([])
    order = np.argsort(pvals)
    ranked = pvals[order]
    raw_q = ranked * n / np.arange(1, n + 1)
    q_sorted = np.minimum.accumulate(raw_q[::-1])[::-1]
    q_sorted = np.clip(q_sorted, 0, 1)
    out = np.empty(n)
    out[order] = q_sorted
    return out


def cluster_bootstrap_pvalue(values: np.ndarray, dates: np.ndarray, baseline: float,
                              n_boot: int = N_BOOTSTRAP, seed: int = RNG_SEED) -> tuple[float, float, float]:
    """Two-sided p-value for mean(values) != baseline, resampling by calendar
    date (not by row), since same-day observations across stocks are correlated
    (Section 7: 'stocks move together'). Returns (p_value, ci_low, ci_high) on
    the mean, via percentile bootstrap of date-cluster means."""
    df = pd.DataFrame({"v": values, "d": dates})
    day_means = df.groupby("d")["v"].mean()
    day_counts = df.groupby("d")["v"].size()
    days = day_means.index.to_numpy()
    means = day_means.to_numpy()
    weights = day_counts.to_numpy()
    if len(days) < 2:
        return 1.0, float("nan"), float("nan")

    rng = np.random.default_rng(seed)
    n = len(days)
    boot_means = np.empty(n_boot)
    for b in range(n_boot):
        pick = rng.integers(0, n, n)
        boot_means[b] = np.average(means[pick], weights=weights[pick])

    observed = np.average(means, weights=weights)
    centered = boot_means - boot_means.mean() + observed
    p = 2 * min((centered >= baseline).mean(), (centered <= baseline).mean())
    p = min(1.0, p)
    lo, hi = np.percentile(boot_means, [2.5, 97.5])
    return float(p), float(lo), float(hi)


BOOT_BLOCK = 21     # moving-block length in trading days (BF-12; spec: 10 to 21 calibrated best)


def _block_boot(values, dates, calendar, block: int, n_boot: int, seed: int):
    """Moving-block bootstrap means. Returns (boot_means, keep_mask, observed) or None when the
    calendar is too short or the pattern has fewer than 2 distinct days. keep_mask marks the
    input rows whose date is in the calendar (the others are dropped)."""
    cal = np.asarray(pd.DatetimeIndex(calendar).unique().sort_values())
    T = len(cal)
    d = np.asarray(dates, dtype="datetime64[ns]")
    pos = np.searchsorted(cal, d)
    ok = (pos < T) & (cal[np.minimum(pos, T - 1)] == d)
    pos, vals = pos[ok], np.asarray(values, dtype=float)[ok]
    if T < 2 * block or len(np.unique(pos)) < 2:
        return None
    S = np.bincount(pos, weights=vals, minlength=T)
    C = np.bincount(pos, minlength=T).astype(float)
    PS = np.concatenate([[0.0], np.cumsum(np.concatenate([S, S]))])
    PC = np.concatenate([[0.0], np.cumsum(np.concatenate([C, C]))])
    nb = int(np.ceil(T / block))
    rng = np.random.default_rng(seed)
    starts = rng.integers(0, T, (n_boot, nb))
    bs = (PS[starts + block] - PS[starts]).sum(axis=1)
    bc = (PC[starts + block] - PC[starts]).sum(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        boot_means = np.where(bc > 0, bs / bc, np.nan)
    boot_means = boot_means[np.isfinite(boot_means)]
    if len(boot_means) < n_boot // 2:
        return None
    return boot_means, ok, float(vals.sum() / len(vals))


def block_bootstrap_pvalue(values: np.ndarray, dates: np.ndarray, baseline: float, calendar,
                           block: int = BOOT_BLOCK, n_boot: int = N_BOOTSTRAP,
                           seed: int = RNG_SEED) -> tuple[float, float, float]:
    """Like cluster_bootstrap_pvalue, but resamples blocks of `block` CONSECUTIVE trading days
    from `calendar` (all trading dates of the split), so the overlap between neighbouring dates'
    5-day returns, and patterns that stay on for runs of days, are kept inside a block (BF-12).
    Days on which the pattern does not occur count as zero cases and still sit in the calendar.
    Statistic: total excess over total cases in the resampled blocks (the occurrence-weighted
    mean, the same quantity as the observed Edge). Circular blocks, via prefix sums."""
    res = _block_boot(values, dates, calendar, block, n_boot, seed)
    if res is None:
        return 1.0, float("nan"), float("nan")
    boot_means, _, observed = res
    centered = boot_means - boot_means.mean() + observed
    p = 2 * min((centered >= baseline).mean(), (centered <= baseline).mean())
    lo, hi = np.percentile(boot_means, [2.5, 97.5])
    return float(min(1.0, p)), float(lo), float(hi)


def stock_cluster_variance(values: np.ndarray, tickers: np.ndarray) -> tuple[float, float]:
    """Cluster-robust variance of the mean when rows of the same stock are correlated
    (linearised ratio estimator, with the G/(G-1) correction), and the plain row-level
    variance of the mean. Returns (stock_cluster_var, row_var)."""
    v = np.asarray(values, dtype=float)
    n = len(v)
    m = v.mean()
    _, inv = np.unique(np.asarray(tickers), return_inverse=True)
    G = inv.max() + 1
    dev = np.bincount(inv, weights=v - m, minlength=G)           # sum of deviations per stock
    var_stock = (G / max(G - 1, 1)) * float((dev ** 2).sum()) / n ** 2
    var_row = float(((v - m) ** 2).sum()) / n ** 2
    return var_stock, var_row


def two_way_cluster_pvalue(values: np.ndarray, dates: np.ndarray, tickers: np.ndarray, baseline: float,
                           calendar, block: int = BOOT_BLOCK, n_boot: int = N_BOOTSTRAP,
                           seed: int = RNG_SEED) -> tuple[float, float, float]:
    """Two-way (date and stock) clustered test of mean(values) != baseline (owner decision 2026-12-15).
    Date part: the moving-block bootstrap standard error (BF-12). Stock part: cluster-robust variance
    by ticker, because the same stock's occurrences share a persistent excess return that the date
    bootstrap cannot see. Variance = date + stock - row level, never below the larger of the two
    one-way variances. Returns (p, ci_low, ci_high): a normal-approximation interval, so p-values are
    no longer tied at 0 for strong patterns."""
    res = _block_boot(values, dates, calendar, block, n_boot, seed)
    if res is None:
        return 1.0, float("nan"), float("nan")
    boot_means, ok, observed = res
    var_date = float(boot_means.var())
    tick = np.asarray(tickers)[ok]
    vals = np.asarray(values, dtype=float)[ok]
    var_stock, var_row = stock_cluster_variance(vals, tick)
    var = max(var_date + var_stock - var_row, var_date, var_stock)
    se = float(np.sqrt(var))
    if not np.isfinite(se) or se <= 0:
        return 1.0, float("nan"), float("nan")
    z = (observed - baseline) / se
    p = float(math.erfc(abs(z) / math.sqrt(2)))
    return p, observed - 1.96 * se, observed + 1.96 * se


DEFAULT_Z_CUTOFF = 6.0


def calibrated_z(ci_low, ci_high) -> np.ndarray:
    """z-score of a pattern's mean excess: the centre of its bootstrap confidence interval
    over its standard error (interval width / 3.92). Used as the pass cutoff because shuffled-data
    runs showed the bootstrap p-values are over-confident (standard errors understated about 2x,
    BF-13): on shuffled data about 4% of tested patterns exceed 5 and about 0% exceed 6.
    A missing interval or zero width gives 0 (never passes)."""
    lo = np.asarray(ci_low, dtype=float)
    hi = np.asarray(ci_high, dtype=float)
    se = (hi - lo) / 3.92
    with np.errstate(divide="ignore", invalid="ignore"):
        z = ((lo + hi) / 2) / se
    return np.where(np.isfinite(z), z, 0.0)


def benjamini_hochberg(pvals: np.ndarray, q: float = 0.05) -> np.ndarray:
    """Returns a boolean pass/fail array at FDR level q."""
    n = len(pvals)
    if n == 0:
        return np.array([], dtype=bool)
    order = np.argsort(pvals)
    ranked = pvals[order]
    thresh = (np.arange(1, n + 1) / n) * q
    below = ranked <= thresh
    if not below.any():
        return np.zeros(n, dtype=bool)
    cutoff_rank = np.max(np.where(below)[0])
    pass_sorted = np.zeros(n, dtype=bool)
    pass_sorted[:cutoff_rank + 1] = True
    passed = np.zeros(n, dtype=bool)
    passed[order] = pass_sorted
    return passed


def breadth(values: np.ndarray, ticker: np.ndarray, year: np.ndarray, baseline: float,
            direction: int = 1) -> tuple[float, float]:
    """Fraction of stocks whose mean(values) is on the pattern's side of the baseline,
    and fraction of years likewise. direction=1 (bullish): mean above the baseline;
    direction=-1 (bearish): mean below it. A bearish pattern is below the baseline in
    most stocks and years, so counting "above" for it would always fail the breadth rule."""
    df = pd.DataFrame({"v": values, "t": ticker, "y": year})
    by_stock = df.groupby("t")["v"].mean()
    by_year = df.groupby("y")["v"].mean()
    side = (lambda s: s > baseline) if direction >= 0 else (lambda s: s < baseline)
    stock_frac = float(side(by_stock).mean()) if len(by_stock) else float("nan")
    year_frac = float(side(by_year).mean()) if len(by_year) else float("nan")
    return stock_frac, year_frac