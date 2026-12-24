"""Signal stage: signals (structure break, or the support/resistance bounce) paired with passed patterns.

For each passed pattern (one side, set by the pattern's direction) and each of the seven rule sets:
  * every confirm-period day the pattern is true and a setup exists is a signal;
  * the signal's trade comes from the pattern-free replay (replay.simulate for breaks, replay.simulate_limit for
    bounces) and is kept only if the pattern
    stayed true on every close until the fill (otherwise the order is cancelled);
  * signals are thinned to a non-overlapping set per stock (the first signal, then the next only after its trade
    or signal has resolved);
  * the result is the average R per trade after cost, compared with the SAME signal and rule set with no pattern
    (the baseline) AMONG TRADES WITH THE SAME FILL DELAY (a pattern trade is only kept if the pattern lasts until the
    fill, so it holds quick fills only, and a plain baseline would compare unlike trades), by a date-clustered
    bootstrap of (R - the baseline's mean R at that delay);
  * cells with fewer than MIN_TRADES trades are reported as too few to judge and are not part of the correction;
    judged cells go through Benjamini-Hochberg at 5%, must have a positive effect and a positive average R, and
    must clear the signal stage's own z cutoff (config signal_z_cutoff), applied to the ADJUSTED z, which adds the
    matched baseline's own uncertainty to the cell's error.
"""
from __future__ import annotations

import json
import sqlite3
import time

import numpy as np
import pandas as pd
from scipy.stats import norm

from patternlab.config import index_data_dir
from patternlab.replay import BOUNCE_RULE_SETS, CAPPED, CLOSED, DATA_END, RULE_SETS, simulate, simulate_limit
from patternlab.signals import stock_setups
from patternlab.ma_fib import FIB_EXPIRE, FIB_RULE_SETS, MA_RULE_SETS, MA_TRAIL_ATR, stock_fib_setups, stock_ma_setups
from patternlab.zones import stock_confirm_setups, stock_zone_setups
from patternlab.stats import benjamini_hochberg, bh_qvalues, cluster_bootstrap_pvalue

MIN_TRADES = 300
VETO_Z = 1.0          # discovery: a cell goes on to confirm only with a positive effect and an adjusted z of at least this
WARN_Z = 2.0          # discovery: a cell with a negative effect and an adjusted z of -this or lower is carried as a WARNING candidate
GROUP_FLAG_Z = 1.0      # owner decision: a side and rule set group whose cells average this adjusted z or more is flagged
FAMILY = "structure_break"           # the default family
FAMILIES = {"structure_break": RULE_SETS, "bounce": BOUNCE_RULE_SETS, "confirm_bounce": BOUNCE_RULE_SETS,
            "ma_break": MA_RULE_SETS, "fib": FIB_RULE_SETS, "fib_wk": FIB_RULE_SETS}
FILLED = (CLOSED, CAPPED, DATA_END)
TICKER_STRIDE = 10 ** 7


def rule_sets_of(family: str) -> list:
    return FAMILIES[family]


def read_passed_patterns(conn: sqlite3.Connection) -> pd.DataFrame:
    """Passed patterns of the latest single-condition and two-condition runs (view 'all'), with direction."""
    runs = [r[0] for n in (1, 2) for r in conn.execute("SELECT MAX(run_id) FROM runs WHERE n_conditions = ?", (n,))
            if r[0] is not None]
    if not runs:
        return pd.DataFrame(columns=["pattern_id", "conditions", "direction", "description"])
    q = ("SELECT r.pattern_id, p.conditions_json, p.description, r.effect FROM pattern_results_pooled r "
         "JOIN patterns p ON p.pattern_id = r.pattern_id WHERE r.passed = 1 AND r.split = 'discovery' "
         "AND r.view = 'all' AND r.run_id IN (%s)" % ",".join("?" for _ in runs))
    df = pd.read_sql(q, conn, params=runs).drop_duplicates("pattern_id")
    df["conditions"] = [[(c["feature"], int(c["bucket"])) for c in json.loads(j)] for j in df["conditions_json"]]
    df["direction"] = np.where(df["effect"] >= 0, 1, -1)
    return df[["pattern_id", "conditions", "direction", "description"]]


def greedy_nonoverlap(gpos: np.ndarray, occupancy: np.ndarray) -> np.ndarray:
    """Indices (into sorted gpos) kept by: take the first, then the next whose position is later than the
    kept one's position plus its occupancy. gpos must be ascending (ticker blocks, then time)."""
    n = len(gpos)
    keep = []
    ends = gpos + occupancy
    i = 0
    while i < n:
        keep.append(i)
        i = int(np.searchsorted(gpos, ends[i], side="right"))
    return np.asarray(keep, dtype=np.int64)


def run_after_true(truth: np.ndarray, same_next: np.ndarray) -> np.ndarray:
    """For each row: how many consecutive following rows (same stock, next bar) have the pattern true."""
    n = len(truth)
    ok = np.zeros(n, dtype=bool)
    ok[:-1] = same_next[:-1] & truth[1:]
    idx = np.arange(n)
    nxt_break = np.minimum.accumulate(np.where(~ok, idx, n)[::-1])[::-1]
    return nxt_break - idx


DELAY_EDGES = np.array([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 15, 20, 30, 45, 60, 90, 135, 10 ** 6])
MIN_BIN_TRADES = 50


def delay_bin(fill_k: np.ndarray) -> np.ndarray:
    """Bin index of each fill delay (in bars after the signal day)."""
    return np.clip(np.searchsorted(DELAY_EDGES, fill_k, side="right") - 1, 0, len(DELAY_EDGES) - 2)


def delay_curve(fill_k: np.ndarray, r: np.ndarray) -> np.ndarray:
    """Mean R of the baseline's trades by fill delay. Bins with fewer than MIN_BIN_TRADES trades are merged
    into the neighbour below (the last ones into the one above), so every bin has a stable mean."""
    nb = len(DELAY_EDGES) - 1
    b = delay_bin(fill_k)
    cnt = np.bincount(b, minlength=nb).astype(float)
    tot = np.bincount(b, weights=r, minlength=nb)
    group = np.arange(nb)
    # merge sparse bins downward (into the lower neighbour), from the top
    for i in range(nb - 1, 0, -1):
        if cnt[i] < MIN_BIN_TRADES:
            cnt[i - 1] += cnt[i]
            tot[i - 1] += tot[i]
            cnt[i] = tot[i] = 0
            group[group == i] = i - 1
    curve = np.full(nb, np.nan)
    for i in range(nb):
        g = group[i]
        if cnt[g] > 0:
            curve[i] = tot[g] / cnt[g]
    # a sparse first bin keeps its own mean only if it has trades, otherwise take the next filled one
    for i in range(nb - 2, -1, -1):
        if np.isnan(curve[i]):
            curve[i] = curve[i + 1]
    return curve


def expected_r(curve: np.ndarray, fill_k: np.ndarray) -> np.ndarray:
    """The baseline's mean R for trades with the same fill delay."""
    return curve[delay_bin(fill_k)]


N_BASE_REPS = 200


def curve_replicates(fill_k: np.ndarray, r: np.ndarray, dates: np.ndarray, n_rep: int = N_BASE_REPS,
                     seed: int = 11) -> np.ndarray:
    """Date-clustered bootstrap replicates of the baseline's delay curve, shape (n_rep, bins). Each replicate
    resamples whole calendar dates, so a replicate is what the baseline would have been on a different draw."""
    nb = len(DELAY_EDGES) - 1
    ud, di = np.unique(dates, return_inverse=True)
    b = delay_bin(fill_k)
    tot = np.zeros((len(ud), nb))
    cnt = np.zeros((len(ud), nb))
    np.add.at(tot, (di, b), r)
    np.add.at(cnt, (di, b), 1.0)
    overall = float(np.mean(r))
    rng = np.random.default_rng(seed)
    reps = np.empty((n_rep, nb))
    for i in range(n_rep):
        pick = rng.integers(0, len(ud), len(ud))
        t, c = tot[pick].sum(0), cnt[pick].sum(0)
        with np.errstate(divide="ignore", invalid="ignore"):
            cur = np.where(c >= 10, t / c, np.nan)
        # sparse bins borrow the next filled bin below, as in delay_curve
        for j in range(nb - 1, -1, -1):
            if np.isnan(cur[j]):
                cur[j] = cur[j - 1] if j > 0 and not np.isnan(cur[j - 1]) else overall
        reps[i] = cur
    return reps


def compute_outcomes(cfg: dict, conf_ticker: np.ndarray, conf_date: np.ndarray, cost: float,
                     log=print, family: str = FAMILY) -> dict:
    """The pattern-free replay of every setup on every confirm-period row, for both sides and all rule sets.
    Returns {(side, rule_index): arrays of length n_rows} (status -1 where no setup exists)."""
    n = len(conf_ticker)
    rules = rule_sets_of(family)
    out = {}
    for side in ("long", "short"):
        for ri in range(len(rules)):
            out[(side, ri)] = dict(status=np.full(n, -1, dtype=np.int8), fill_k=np.zeros(n, dtype=np.int16),
                                   end_k=np.zeros(n, dtype=np.int16), exit_k=np.zeros(n, dtype=np.int16),
                                   r=np.full(n, np.nan, dtype=np.float32),
                                   risk=np.full(n, np.nan, dtype=np.float32),
                                   risk_atr=np.full(n, np.nan, dtype=np.float32),
                                   tmult=np.full(n, np.nan, dtype=np.float32))
    groups = pd.Series(np.arange(n)).groupby(conf_ticker).indices
    raw_dir = index_data_dir(cfg, "raw")
    t0 = time.time()
    for count, (tkr, local) in enumerate(groups.items(), 1):
        path = raw_dir / f"{tkr}.parquet"
        if not path.exists():
            continue
        df = pd.read_parquet(path)
        pos = df.index.get_indexer(pd.DatetimeIndex(conf_date[local]))
        good = pos >= 0
        local, pos = local[good], pos[good]
        if len(pos) == 0:
            continue
        st = (stock_setups(df) if family == "structure_break" else
              stock_confirm_setups(df) if family == "confirm_bounce" else
              stock_ma_setups(df) if family == "ma_break" else
              stock_fib_setups(df, weekly=(family == "fib_wk")) if family in ("fib", "fib_wk") else stock_zone_setups(df))
        for side in ("long", "short"):
            s = st[side]
            o, h, l, c = st["prices_" + side]
            for ri, (_, stop_rule, mult) in enumerate(rules):
                stop = s["stop_" + stop_rule]
                valid = np.isfinite(s["entry"][pos]) & np.isfinite(stop[pos])
                if not valid.any():
                    continue
                sig = pos[valid]
                if family == "structure_break":
                    res = simulate(o, h, l, c, sig, s["entry"][sig], s["upper"][sig], stop[sig], mult,
                                   s["trail_level"], s["atr"], cost=cost)
                elif family == "ma_break":                     # market order at the next open, exit on a close below the 50
                    res = simulate(o, h, l, c, sig, s["entry"][sig], np.full(len(sig), np.inf), stop[sig], mult,
                                   None, s["atr"], cost=cost, chandelier=MA_TRAIL_ATR if mult is None else None,
                                   exit_flag=s["exit_flag"])
                elif family in ("fib", "fib_wk"):              # limit at the 61.8 level; target multiple differs per setup
                    tm = (s["tgt_" + mult][sig] - s["entry"][sig]) / (s["entry"][sig] - stop[sig])
                    res = simulate_limit(o, h, l, c, sig, s["entry"][sig], stop[sig], tm, s["trail_level"], s["atr"],
                                         cost=cost, expire=FIB_EXPIRE)
                    out[(side, ri)]["tmult"][local[valid]] = tm
                elif family == "confirm_bounce":               # market order at the next open after the confirming close
                    res = simulate(o, h, l, c, sig, s["entry"][sig], np.full(len(sig), np.inf), stop[sig], mult,
                                   s["trail_level"], s["atr"], cost=cost)
                else:                                          # bounce: a limit order at the zone top
                    res = simulate_limit(o, h, l, c, sig, s["entry"][sig], stop[sig], mult,
                                         s["trail_level"], s["atr"], cost=cost)
                tgt = out[(side, ri)]
                rows = local[valid]
                tgt["status"][rows] = res["status"]
                tgt["fill_k"][rows] = res["fill_k"]
                tgt["end_k"][rows] = res["end_k"]
                tgt["exit_k"][rows] = res["exit_k"]
                tgt["r"][rows] = res["r"]
                tgt["risk"][rows] = res["risk"]
                tgt["risk_atr"][rows] = (s["entry"][sig] - stop[sig]) / s["atr"][sig]   # planned risk in ATR (random-entry control)
        if count % 100 == 0:
            log(f"  replay: {count}/{len(groups)} stocks, {time.time() - t0:.0f}s")
    return out


def _summary(r: np.ndarray, held: np.ndarray, status: np.ndarray, n_signals: int) -> dict:
    n_trades = int(len(r))
    return dict(
        n_signals=int(n_signals), n_trades=n_trades,
        fill_rate=float(n_trades / n_signals) if n_signals else float("nan"),
        mean_r=float(np.mean(r)) if n_trades else float("nan"),
        median_r=float(np.median(r)) if n_trades else float("nan"),
        win_rate=float(np.mean(r > 0)) if n_trades else float("nan"),
        mean_days_held=float(np.mean(held)) if n_trades else float("nan"),
        capped_share=float(np.mean(status == CAPPED)) if n_trades else float("nan"))


def baseline_cell(o: dict, ticker_id: np.ndarray, bar_pos: np.ndarray, dates: np.ndarray | None = None) -> dict:
    """The signal alone: every confirm-period row with a setup, no pattern."""
    idx = np.nonzero(o["status"] >= 0)[0]
    if len(idx) == 0:
        return _summary(np.array([]), np.array([]), np.array([]), 0)
    st = o["status"][idx]
    filled = np.isin(st, FILLED)
    occ = np.where(filled, o["exit_k"][idx], o["end_k"][idx]).astype(np.int64)
    gp = ticker_id[idx].astype(np.int64) * TICKER_STRIDE + bar_pos[idx]
    keep = greedy_nonoverlap(gp, occ)
    sel = idx[keep]
    f = np.isin(o["status"][sel], FILLED)
    r = o["r"][sel][f].astype(float)
    held = (o["exit_k"][sel] - o["fill_k"][sel])[f]
    out = _summary(r, held, o["status"][sel][f], len(sel))
    out["values"] = r
    out["fill_k"] = o["fill_k"][sel][f].astype(int)
    out["mean_risk"] = float(np.nanmean(o["risk"][sel][f])) if f.any() else float("nan")
    out["rows"] = sel[f]
    if dates is not None:
        out["dates"] = dates[sel][f]
    return out


def pattern_cell(o: dict, occ_rows: np.ndarray, run_after: np.ndarray, ticker_id: np.ndarray,
                 bar_pos: np.ndarray, dates: np.ndarray) -> dict:
    """One pattern on one rule set: its signals, with the cancel-if-pattern-turns-false rule."""
    st_all = o["status"][occ_rows]
    has = st_all >= 0
    idx = occ_rows[has]
    if len(idx) == 0:
        return dict(_summary(np.array([]), np.array([]), np.array([]), 0), values=np.array([]),
                    fill_k=np.array([], dtype=int), dates=np.array([]), rows=np.array([], dtype=int))
    ra = run_after[idx]
    st = o["status"][idx]
    fill_k = o["fill_k"][idx].astype(np.int64)
    filled = np.isin(st, FILLED) & (fill_k - 1 <= ra)
    occ = np.where(filled, o["exit_k"][idx], np.minimum(o["end_k"][idx], ra + 1)).astype(np.int64)
    gp = ticker_id[idx].astype(np.int64) * TICKER_STRIDE + bar_pos[idx]
    keep = greedy_nonoverlap(gp, occ)
    sel_local = keep
    f = filled[sel_local]
    sel = idx[sel_local]
    r = o["r"][sel][f].astype(float)
    held = (o["exit_k"][sel] - o["fill_k"][sel])[f]
    out = _summary(r, held, o["status"][sel][f], len(sel))
    out["values"] = r
    out["fill_k"] = o["fill_k"][sel][f].astype(int)
    out["mean_risk"] = float(np.nanmean(o["risk"][sel][f])) if f.any() else float("nan")
    out["rows"] = sel[f]
    out["dates"] = dates[sel][f]
    return out


def judge(diff: np.ndarray, dates: np.ndarray) -> tuple[float, float, float]:
    """p-value and confidence interval of the mean of (R minus the fill-delay-matched baseline R), by
    date-clustered bootstrap."""
    p, lo, hi = cluster_bootstrap_pvalue(diff, dates, baseline=0.0)
    return p, lo, hi


def rotate_truth(truth: np.ndarray, starts: np.ndarray, lens: np.ndarray, rng) -> np.ndarray:
    """Rotation null: each stock's true/false days are shifted in time by a random offset (at least 252 bars when the
    stock has the room). Keeps how often and for how long the pattern is true for each stock, removes the link to the
    timing of the setups."""
    out = np.empty_like(truth)
    for s0, ln in zip(starts, lens):
        lo = min(252, ln // 2)
        hi = max(ln - 252, lo)
        off = int(rng.integers(lo, hi + 1)) if hi >= lo else 0
        out[s0:s0 + ln] = np.roll(truth[s0:s0 + ln], off)
    return out


def prepare_split(cfg: dict, panel: pd.DataFrame, cost: float, split: int, log=print, family: str = FAMILY) -> dict:
    """Everything about one split that does not depend on the patterns: the rows, the pattern-free replay of every
    setup, and the baseline with its delay curves and bootstrap replicates. Expensive, so it can be cached and reused
    (for example by the rotation null, which only changes which days a pattern is true)."""
    h0 = cfg["horizon"]
    is_conf = (panel[f"split_{h0}"] == split).to_numpy()
    conf_idx = np.nonzero(is_conf)[0]
    tick = panel["ticker"].to_numpy()[conf_idx]
    dates = panel["date"].to_numpy()[conf_idx]
    bar_pos = panel["bar_pos"].to_numpy()[conf_idx]
    ticker_id = pd.factorize(tick)[0]
    same_next = np.zeros(len(conf_idx), dtype=bool)
    same_next[:-1] = (tick[:-1] == tick[1:]) & (bar_pos[1:] == bar_pos[:-1] + 1)
    log(f"{'discovery' if split == 0 else 'confirm'}-period rows: {len(conf_idx):,}")
    outcomes = compute_outcomes(cfg, tick, dates, cost, log, family)
    rules = rule_sets_of(family)
    starts = np.nonzero(np.r_[True, tick[1:] != tick[:-1]])[0]
    lens = np.diff(np.r_[starts, len(tick)])
    base_rows, base_curves, base_risk, base_reps = [], {}, {}, {}
    base_trades = {}
    for side in ("long", "short"):
        for ri, (name, _, _) in enumerate(rules):
            b = baseline_cell(outcomes[(side, ri)], ticker_id, bar_pos, dates)
            base_risk[(side, ri)] = b["mean_risk"]
            base_trades[(side, ri)] = dict(rows=b["rows"], r=b["values"], fill_k=b["fill_k"]) if "rows" in b else None
            base_reps[(side, ri)] = curve_replicates(b["fill_k"], b["values"], b["dates"]) if len(b["values"]) else None
            base_curves[(side, ri)] = delay_curve(b["fill_k"], b["values"]) if len(b["values"]) else None
            base_rows.append(dict(family=family, side=side, rule_set=name,
                                  **{k: v for k, v in b.items() if k not in ("values", "fill_k", "mean_risk", "dates", "rows")}))
    return dict(conf_idx=conf_idx, tick=tick, dates=dates, bar_pos=bar_pos, ticker_id=ticker_id, same_next=same_next,
                starts=starts, lens=lens, outcomes=outcomes, base_curves=base_curves, base_risk=base_risk,
                base_reps=base_reps, base_trades=base_trades, baseline=pd.DataFrame(base_rows))


def compute_cells(cfg: dict, panel: pd.DataFrame, buckets: pd.DataFrame, patterns: pd.DataFrame, cost: float,
                  log=print, rotate_seed: int | None = None, detail_out: list | None = None,
                  split: int = 1, only: set | None = None, cache: dict | None = None,
                  extras: dict | None = None, family: str = FAMILY) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The statistics of every pattern x rule set cell on one split of the data (1 = confirm, 0 = discovery), with no
    pass decision. panel/buckets: the loaded panel and its bucket labels. patterns: columns pattern_id, conditions
    (list of (feature, bucket)), direction (+1 or -1). only: restrict to these (pattern_id, rule_set) pairs.
    cache: dict that keeps prepare_split's result per split, so repeated calls reuse the replay. extras: dict that
    receives the baseline replicates (needed by the pooled tests). detail_out: receives every cell's trades.
    Returns (cells, baseline) frames."""
    if cache is not None and split in cache:
        P = cache[split]
    else:
        P = prepare_split(cfg, panel, cost, split, log, family)
        if cache is not None:
            cache[split] = P
    conf_idx, tick, dates, bar_pos = P["conf_idx"], P["tick"], P["dates"], P["bar_pos"]
    ticker_id, same_next, starts, lens = P["ticker_id"], P["same_next"], P["starts"], P["lens"]
    outcomes, base_curves, base_risk, base_reps, baseline = (P["outcomes"], P["base_curves"], P["base_risk"],
                                                             P["base_reps"], P["baseline"])
    if extras is not None:
        extras["base_reps"] = base_reps
    rng = np.random.default_rng(rotate_seed) if rotate_seed is not None else None
    rules = rule_sets_of(family)

    bk = buckets.iloc[conf_idx]
    cells = []
    only_pats = None if only is None else {p for p, _ in only}
    for n_done, pat in enumerate(patterns.itertuples(index=False), 1):
        if only_pats is not None and int(pat.pattern_id) not in only_pats:
            continue
        truth = np.ones(len(conf_idx), dtype=bool)
        for feature, bucket in pat.conditions:
            truth &= (bk[feature].to_numpy() == bucket)
        if rng is not None:
            truth = rotate_truth(truth, starts, lens, rng)
        occ_rows = np.nonzero(truth)[0]
        if len(occ_rows) == 0:
            continue
        ra = run_after_true(truth, same_next)
        side = "long" if pat.direction > 0 else "short"
        for ri, (name, _, _) in enumerate(rules):
            if only is not None and (int(pat.pattern_id), name) not in only:
                continue
            c = pattern_cell(outcomes[(side, ri)], occ_rows, ra, ticker_id, bar_pos, dates)
            curve = base_curves[(side, ri)]
            row = dict(pattern_id=int(pat.pattern_id), view="all", family=family, side=side, rule_set=name,
                       base_mean_risk=base_risk[(side, ri)],
                       **{k: v for k, v in c.items() if k not in ("values", "dates", "fill_k")})
            if curve is not None and c["n_trades"] > 0:
                expected = expected_r(curve, c["fill_k"])
                diff = c["values"] - expected
                if detail_out is not None:
                    detail_out.append(pd.DataFrame(dict(pattern_id=int(pat.pattern_id), side=side, rule_set=name,
                                                        ticker=tick[c["rows"]], date=c["dates"], r=c["values"],
                                                        fill_k=c["fill_k"], expected=expected, excess=diff)))
            if c["n_trades"] >= MIN_TRADES and curve is not None:
                p, lo, hi = judge(diff, c["dates"])
                w = np.bincount(delay_bin(c["fill_k"]), minlength=len(DELAY_EDGES) - 1) / len(c["fill_k"])
                base_se = float(np.std(base_reps[(side, ri)] @ w))
                row.update(status="judged", base_mean_r=float(np.mean(expected)), effect=float(np.mean(diff)),
                           ci_low=lo, ci_high=hi, p_value=p, base_se=base_se)
            else:
                row.update(status="too_few", base_se=np.nan, base_mean_r=np.nan, effect=np.nan, ci_low=np.nan, ci_high=np.nan,
                           p_value=np.nan)
            cells.append(row)
        if n_done % 25 == 0:
            log(f"  patterns: {n_done}/{len(patterns)}")
    cells = pd.DataFrame(cells)
    cells["q_value"] = np.nan
    cells["z"] = np.nan
    cells["z_adj"] = np.nan
    cells["group_mean_z"] = np.nan
    cells["group_flag"] = 0
    cells["passed"] = 0
    if len(cells) and (cells["status"] == "judged").any():
        j = cells["status"] == "judged"
        lo = cells.loc[j, "ci_low"].to_numpy(dtype=float)
        hi = cells.loc[j, "ci_high"].to_numpy(dtype=float)
        eff = cells.loc[j, "effect"].to_numpy(dtype=float)
        se_cell = (hi - lo) / 3.92
        base_se = cells.loc[j, "base_se"].to_numpy(float)
        with np.errstate(divide="ignore", invalid="ignore"):
            cells.loc[j, "z"] = np.where(hi > lo, eff / se_cell, 0.0)       # effect over its standard error
            # the ADJUSTED z adds the matched baseline's own uncertainty to the cell's error
            cells.loc[j, "z_adj"] = np.where(se_cell > 0, eff / np.sqrt(se_cell ** 2 + base_se ** 2), 0.0)
        group_guard(cells)
    return cells, baseline


def group_guard(cells: pd.DataFrame, extra: str | None = None) -> None:
    """Shared-offset guard (mark only): the average adjusted z of ALL judged cells of the same side and rule set
    (and of the same carry class when extra is given). A group at or above the threshold is flagged, its passes
    stay passes but are marked suspect."""
    j = cells["status"] == "judged"
    if not j.any():
        return
    keys = ["side", "rule_set"] + ([extra] if extra else [])
    gm = cells.loc[j].groupby(keys)["z_adj"].transform("mean")
    cells.loc[j, "group_mean_z"] = gm.to_numpy()
    cells.loc[j, "group_flag"] = (gm.to_numpy() >= GROUP_FLAG_Z).astype(int)


def apply_pass_rule(cells: pd.DataFrame, mask: np.ndarray | pd.Series, z_cutoff: float, tail: int = 1) -> None:
    """Pass decision over the judged cells in mask. BH at 5% over the adjusted p-values (normal approximation),
    effect of the right sign (tail +1: positive effect and positive mean R, tail -1: negative effect, used for the
    warnings), and |adjusted z| at least z_cutoff."""
    j = (cells["status"] == "judged").to_numpy() & np.asarray(mask, dtype=bool)
    if not j.any():
        return
    z_adj = cells.loc[j, "z_adj"].to_numpy(float)
    eff = cells.loc[j, "effect"].to_numpy(float)
    p_adj = 2 * (1 - norm.cdf(np.abs(z_adj)))
    bh_adj = benjamini_hochberg(p_adj, q=0.05)
    sign_ok = (eff > 0) & (cells.loc[j, "mean_r"].to_numpy(float) > 0) if tail > 0 else (eff < 0)
    ok = bh_adj & sign_ok & (np.abs(z_adj) >= z_cutoff)
    cells.loc[j, "q_value"] = bh_qvalues(p_adj)
    cells.loc[j, "passed"] = ok.astype(int)


def discovery_carry(cells: pd.DataFrame) -> pd.Series:
    """What happens to each discovery cell. survivor: judged, positive effect, adjusted z >= VETO_Z, goes on to
    confirm. warning: judged, negative effect, adjusted z <= -WARN_Z, goes on to confirm as a warning candidate.
    vetoed: judged and neither. too_few: not enough trades to judge, not carried."""
    carry = pd.Series("vetoed", index=cells.index)
    carry[cells["status"] != "judged"] = "too_few"
    j = cells["status"] == "judged"
    carry[j & (cells["effect"] > 0) & (cells["z_adj"] >= VETO_Z)] = "survivor"
    carry[j & (cells["effect"] < 0) & (cells["z_adj"] <= -WARN_Z)] = "warning"
    return carry


POOL_BOOT = 2000


def pooled_test(detail: pd.DataFrame, base_reps: dict, n_boot: int = POOL_BOOT, seed: int = 3,
                rule_sets: list = RULE_SETS) -> dict | None:
    """Pooled test: one number for a whole set of cells. detail holds the trades of those cells (columns pattern_id,
    side, rule_set, ticker, date, fill_k, expected, excess). A trade that sits in several cells (the same signal in
    overlapping patterns) is counted once, keyed by stock, signal date, side and rule set.
    Effect = mean of (R minus the matched baseline R) over the unique trades. Error = date-clustered bootstrap, so
    neighbouring trades of one market move move together. The matched baseline's own uncertainty is added on top
    (adjusted z): per side and rule set it is the spread of the baseline replicates at the trades' fill delays,
    and the groups are added in proportion to their trade share as if their errors moved together (conservative)."""
    if detail is None or len(detail) == 0:
        return None
    u = detail.drop_duplicates(["ticker", "date", "side", "rule_set"])
    n = len(u)
    excess = u["excess"].to_numpy(float)
    effect = float(excess.mean())
    _, di = np.unique(u["date"].to_numpy(), return_inverse=True)
    sums = np.bincount(di, weights=excess)
    cnt = np.bincount(di).astype(float)
    rng = np.random.default_rng(seed)
    m = len(sums)
    boots = np.empty(n_boot)
    for i in range(n_boot):
        k = rng.integers(0, m, m)
        boots[i] = sums[k].sum() / cnt[k].sum()
    se = float(boots.std())
    rule_index = {name: i for i, (name, _, _) in enumerate(rule_sets)}
    se_base = 0.0
    for (side, rs), g in u.groupby(["side", "rule_set"]):
        reps = base_reps.get((side, rule_index[rs]))
        if reps is None:
            continue
        w = np.bincount(delay_bin(g["fill_k"].to_numpy(int)), minlength=len(DELAY_EDGES) - 1) / len(g)
        se_base += (len(g) / n) * float(np.std(reps @ w))
    z_adj = effect / np.sqrt(se ** 2 + se_base ** 2) if (se > 0 or se_base > 0) else 0.0
    return dict(n_cells=int(detail[["pattern_id", "rule_set"]].drop_duplicates().shape[0]),
                n_patterns=int(detail["pattern_id"].nunique()), n_trades=int(n), n_dates=int(m),
                effect=effect, se=se, base_se=float(se_base), z_adj=float(z_adj))


def pooled_report(detail: pd.DataFrame, carry_of: dict, base_reps: dict, rule_sets: list = RULE_SETS) -> pd.DataFrame:
    """Rows for the pooled tests of one confirm run: all survivors, all warnings, and the same by side and rule set
    (descriptive). carry_of maps (pattern_id, rule_set) to survivor or warning."""
    if detail is None or len(detail) == 0:
        return pd.DataFrame()
    d = detail.assign(carry=[carry_of.get((int(p), r)) for p, r in zip(detail["pattern_id"], detail["rule_set"])])
    rows = []
    for carry in ("survivor", "warning"):
        sub = d[d["carry"] == carry]
        t = pooled_test(sub, base_reps, rule_sets=rule_sets)
        if t:
            rows.append(dict(pool=f"all_{carry}s", carry=carry, side="all", rule_set="all", **t))
        for (side, rs), g in sub.groupby(["side", "rule_set"]):
            t = pooled_test(g, base_reps, n_boot=500, rule_sets=rule_sets)
            if t:
                rows.append(dict(pool=f"{carry}:{side}:{rs}", carry=carry, side=side, rule_set=rs, **t))
    return pd.DataFrame(rows)


def run_stage(cfg: dict, panel: pd.DataFrame, buckets: pd.DataFrame, patterns: pd.DataFrame, cost: float,
              z_cutoff: float, log=print, rotate_seed: int | None = None,
              detail_out: list | None = None, family: str = FAMILY) -> tuple[pd.DataFrame, pd.DataFrame]:
    """One confirm-period pass over all passed patterns with the pass rule applied (used by the shuffle test)."""
    cells, baseline = compute_cells(cfg, panel, buckets, patterns, cost, log, rotate_seed, detail_out, family=family)
    apply_pass_rule(cells, np.ones(len(cells), dtype=bool), z_cutoff, 1)
    return cells, baseline
