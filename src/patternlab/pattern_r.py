"""Pattern-alone-in-R (owner-approved design, spec 2026-12-15).

Question: what does a passed (bullish) pattern earn when it is traded by itself, with a stop and an exit, measured in
R (profit divided by the planned risk) instead of a 5-day return? No signal, no zone, no confirmation: the pattern is
true on the close of day t, the trade is a MARKET order at the open of day t+1, long only, same cost constant as the
other market entries.

Rule sets (all with a 2 ATR stop, no time stop):
  atr_1.5R, atr_2R, atr_3R   target at that multiple of the stop distance
  atr_trail                  the stop trails 2 ATR below the highest close since the entry
  pattern_exit               exit 5 trading days after the first day (after the entry) on which the pattern is no
                             longer true, by a market order at the open of the following bar; the 2 ATR stop stays on

One position per stock per pattern at a time: occurrences while an earlier trade of that pattern in that stock is
still open are skipped (a pattern that turns true again after an exit is a new trade).

The R of a trade depends only on the stock's own bars after the entry, so the replay is done ONCE per stock-day and
rule set (`ticker_table`), whatever the patterns are; a pattern's result is then a lookup and a mean.

Baseline and test (random-entry control, owner decision 2026-12-15 night): every trade is compared with N_DRAWS random
entries of the same rule set drawn (1) on the same date in other stocks and (2) in the same stock on other days (at least
EXCLUDE_ROWS rows away). The excess R is tested against each control; a cell's mean_excess and z are the WEAKER of the
two. The pattern exit's controls are held for the same number of bars (same stop, same exit bar, same cost). The test is the two-way (date and stock) cluster test of the pattern stage.
Trades are labelled by the split of their signal date and every split is reported; the owner's rule is to read the
confirm period only. Decision rule (fixed before any real-data run): BEATS BASELINE needs a confirm z at or above the
family cutoff (4.5, owner 2026-12-15, set from one S&P 500 shuffle) and a positive mean excess; further shuffles may revise it
calibration.
"""
from __future__ import annotations

import time

import numpy as np
import pandas as pd

from patternlab.config import index_data_dir
from patternlab.random_control import date_blocks, draw_same_date
from patternlab.replay import simulate
from patternlab.signals import _prices, atr
from patternlab.stats import two_way_cluster_pvalue

STOP_ATR = 2.0
TRAIL_ATR = 2.0
EXIT_DELAY = 5            # trading days after the first false day
N_DRAWS = 20
MIN_TRADES = 30
EXCLUDE_ROWS = 10         # same-stock controls stay this many rows away from the trade's own row
BIG = 10 ** 6
MIN_RISK = 0.005      # planned risk under 0.5% of the entry is bad data (flat prices, ATR ~ 0): R would be astronomical
RULES = [("atr_1.5R", "target", 1.5), ("atr_2R", "target", 2.0), ("atr_3R", "target", 3.0),
         ("atr_trail", "trail", None), ("pattern_exit", "pattern", None)]
N_FIXED = 4               # the first four rule sets have a pattern-free exit
STOP_ONLY = 4             # row 4 of the table: the stop-only replay used by the pattern exit


def ticker_table(df: pd.DataFrame, cost: float) -> dict:
    """The pattern-free replay of a market entry decided at the close of EVERY bar t (entry at the open of t+1, stop
    STOP_ATR x ATR(t) below it). Arrays of length m (bars): r[rule, t] (NaN where no trade or the data ended before
    the exit), ek[rule, t] (exit bar offset after t), valid[t], risk[t] (planned risk as a fraction of the entry),
    plus the opens. Row STOP_ONLY holds the stop-only replay (no target, no trail)."""
    o, h, l, c = _prices(df)
    a = atr(h, l, c)
    m = len(c)
    r = np.full((N_FIXED + 1, m), np.nan, dtype=np.float32)
    ek = np.zeros((N_FIXED + 1, m), dtype=np.int16)
    valid = np.zeros(m, dtype=bool)
    risk = np.full(m, np.nan, dtype=np.float32)
    if m >= 3:
        sig = np.nonzero(np.isfinite(a[:-1]))[0]
        entry = o[sig + 1]
        stop0 = entry - STOP_ATR * a[sig]
        ok = np.isfinite(entry) & (entry > 0) & np.isfinite(stop0) & (stop0 > 0) & (stop0 < entry)
        ok &= (entry - stop0) >= MIN_RISK * entry
        sig, entry, stop0 = sig[ok], entry[ok], stop0[ok]
        if len(sig):
            upper = np.full(len(sig), np.inf)
            for i, (_, kind, mult) in enumerate(RULES[:N_FIXED]):
                if kind == "target":
                    res = simulate(o, h, l, c, sig, entry, upper, stop0, mult, cost=cost)
                else:
                    res = simulate(o, h, l, c, sig, entry, upper, stop0, None, None, a, cost=cost, chandelier=TRAIL_ATR)
                good = res["status"] != 5                       # DATA_END: the exit is not a real exit
                r[i, sig[good]] = res["r"][good]
                ek[i, sig] = res["exit_k"]
            res = simulate(o, h, l, c, sig, entry, upper, stop0, np.inf, cost=cost)
            good = res["status"] != 5
            r[STOP_ONLY, sig[good]] = res["r"][good]
            ek[STOP_ONLY, sig] = res["exit_k"]
            valid[sig] = True
            risk[sig] = res["risk"]
    return dict(o=o, r=r, ek=ek, valid=valid, risk=risk, m=m, dates=df.index.to_numpy())


def pattern_exit_trades(T: dict, occ: np.ndarray, truth: np.ndarray, cost: float):
    """For occurrences (signal bars) `occ` of a pattern with the bar-level truth series `truth` (False where unknown):
    the R of the pattern exit and the number of bars held after the signal bar. NaN R where unresolved (the data
    ends before the exit)."""
    m = T["m"]
    false_idx = np.nonzero(~truth)[0]
    if len(false_idx):
        k = np.searchsorted(false_idx, occ + 1)
        has = k < len(false_idx)
        u = false_idx[np.minimum(k, len(false_idx) - 1)]
    else:
        has = np.zeros(len(occ), dtype=bool)
        u = np.zeros(len(occ), dtype=np.int64)
    e = u + EXIT_DELAY + 1                                # the exit fills at this bar's open
    L = np.where(has, e - occ, BIG).astype(np.int64)       # no false day ever: only the stop or the cap can end it
    ek_s = T["ek"][STOP_ONLY, occ].astype(np.int64)
    r_stop = T["r"][STOP_ONLY, occ].astype(float)
    stopped = np.isfinite(r_stop) & (ek_s < L)           # the stop (or the 252-bar cap) came first
    in_data = has & (e < m)
    entry = T["o"][np.minimum(occ + 1, m - 1)]
    risk = T["risk"][occ].astype(float)
    px = T["o"][np.minimum(e, m - 1)]
    with np.errstate(divide="ignore", invalid="ignore"):
        r_exit = ((px / entry - 1.0) - cost) / risk
    r = np.where(stopped, r_stop, np.where(in_data, r_exit, np.nan))
    held = np.where(stopped, ek_s, np.where(has, L, 0))
    return r, held.astype(np.int64)


def select_one_at_a_time(occ: np.ndarray, exit_bar: np.ndarray, resolved: np.ndarray) -> np.ndarray:
    """Indices (into occ) of the trades taken when only one position per stock and pattern may be open: after a
    trade, the next one needs a signal bar at or after the exit bar. Unresolved occurrences are skipped and do not
    block."""
    taken = []
    i, n = 0, len(occ)
    while i < n:
        if not resolved[i]:
            i += 1
            continue
        taken.append(i)
        nxt = int(np.searchsorted(occ, exit_bar[i], side="left"))
        i = max(nxt, i + 1)
    return np.asarray(taken, dtype=np.int64)


def random_entry_control(G: dict, rows: np.ndarray, rule: int, L: np.ndarray | None, cost: float, rng,
                         mode: str, n_draws: int = N_DRAWS) -> np.ndarray:
    """Mean R of random entries matched to each trade (global stock-day index in `rows`), entered and exited the same
    way. mode 'date': other stocks on the same date. mode 'stock': the same stock on other days (at least EXCLUDE_ROWS
    rows away). rule < N_FIXED: the fixed rule's own R; rule == pattern: held L bars after the entry bar with the 2 ATR
    stop still on. NaN where no draw is usable."""
    n = len(rows)
    if mode == "date":
        order, ud, first, cnt = G["blocks"]
        d = G["dates"][rows]
        di = np.minimum(np.searchsorted(ud, d), len(ud) - 1)
        same = ud[di] == d
        u = np.floor(rng.random((n, n_draws)) * cnt[di][:, None]).astype(np.int64)
        picked = order[first[di][:, None] + u]
        ok = same[:, None] & (G["tick_U"][picked] != G["tick"][rows][:, None])
        j = np.where(ok, G["U"][picked], 0)
    else:
        ln = G["len_row"][rows]
        u = np.floor(rng.random((n, n_draws)) * ln[:, None]).astype(np.int64)
        j = G["off_row"][rows][:, None] + u
        ok = (np.abs(j - rows[:, None]) > EXCLUDE_ROWS) & G["valid_all"][j]
        j = np.where(ok, j, 0)
    if rule < N_FIXED:
        r = np.where(ok, G["r_fixed"][rule][j], np.nan).astype(float)
    else:
        Lb = np.broadcast_to(L[:, None], j.shape)
        last = len(G["o"]) - 1
        ek = G["ek"][j].astype(np.int64)
        r_stop = G["r_stop"][j].astype(float)
        entry = G["o"][np.minimum(j + 1, last)]
        risk = G["risk"][j].astype(float)
        xj = j + Lb
        reach = ok & (xj < G["end"][j])
        px = G["o"][np.minimum(xj, last)]
        with np.errstate(divide="ignore", invalid="ignore"):
            r_exit = ((px / entry - 1.0) - cost) / risk
        stopped = np.isfinite(r_stop) & (ek < Lb)
        r = np.where(ok & stopped, r_stop, np.where(reach & np.isfinite(r_exit), r_exit, np.nan))
    with np.errstate(all="ignore"):
        return np.nanmean(r, axis=1)


def control_in_chunks(G, rows, rule, L, cost, rng, mode, n_draws, chunk=200_000):
    out = np.empty(len(rows))
    for a in range(0, len(rows), chunk):
        sl = slice(a, a + chunk)
        out[sl] = random_entry_control(G, rows[sl], rule, None if L is None else L[sl], cost, rng, mode, n_draws)
    return out


def build_tables(cfg: dict, tickers, cost: float, log=print) -> dict:
    """ticker -> table, from the raw price files of the index's data folder."""
    raw_dir = index_data_dir(cfg, "raw")
    out, t0 = {}, time.time()
    for n, t in enumerate(tickers, 1):
        path = raw_dir / f"{t}.parquet"
        if not path.exists():
            continue
        out[t] = ticker_table(pd.read_parquet(path), cost)
        if n % 100 == 0:
            log(f"  tables: {n}/{len(tickers)} stocks, {time.time() - t0:.0f}s")
    return out


def _globals(tables: dict) -> dict:
    """Concatenate the per-stock tables so draws can be looked up by a global stock-day index."""
    names = list(tables)
    lens = np.array([tables[t]["m"] for t in names])
    off = np.r_[0, np.cumsum(lens)[:-1]]
    o = np.concatenate([tables[t]["o"] for t in names])
    r_stop = np.concatenate([tables[t]["r"][STOP_ONLY] for t in names])
    ek = np.concatenate([tables[t]["ek"][STOP_ONLY] for t in names])
    risk = np.concatenate([tables[t]["risk"] for t in names])
    valid = np.concatenate([tables[t]["valid"] for t in names])
    dates = np.concatenate([tables[t]["dates"] for t in names])
    end = np.repeat(off + lens, lens)
    off_row = np.repeat(off, lens)
    len_row = np.repeat(lens, lens)
    r_fixed = np.stack([np.concatenate([tables[t]["r"][i] for t in names]) for i in range(N_FIXED)]).astype(np.float32)
    tick = np.repeat(np.arange(len(names)), lens)
    valid_all = valid & np.isfinite(r_stop)
    U = np.nonzero(valid_all)[0]
    return dict(names=names, off=dict(zip(names, off)), o=o, r_stop=r_stop, ek=ek, risk=risk, end=end, U=U, off_row=off_row, len_row=len_row, r_fixed=r_fixed, valid_all=valid_all,
                dates=dates, tick=tick, dates_U=dates[U], tick_U=tick[U], blocks=date_blocks(dates[U]))


def run(cfg: dict, panel: pd.DataFrame, buckets: pd.DataFrame, patterns: pd.DataFrame, cost: float,
        log=print, seed: int = 20261215, n_draws: int = N_DRAWS) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Every pattern x rule set x split cell. panel/buckets: the loaded panel and its bucket labels (aligned rows).
    patterns: columns pattern_id and conditions (list of (feature, bucket)); all are treated as long.
    Returns (cells, baseline summary per rule set, trades)."""
    h0 = cfg["horizon"]
    tickers = pd.unique(panel["ticker"])
    t0 = time.time()
    tables = build_tables(cfg, tickers, cost, log)
    log(f"replay tables: {len(tables)} stocks in {time.time() - t0:.0f}s")
    G = _globals(tables)
    names = G["names"]
    rows_by_t = pd.Series(np.arange(len(panel))).groupby(panel["ticker"].to_numpy()).indices
    split_all = panel[f"split_{h0}"].to_numpy()
    date_all = panel["date"].to_numpy()
    pos_by_t, split_bar = {}, {}
    for t in names:
        ridx = rows_by_t.get(t)
        if ridx is None:
            continue
        pos = pd.Index(tables[t]["dates"]).get_indexer(pd.DatetimeIndex(date_all[ridx]))
        good = pos >= 0
        pos_by_t[t] = (ridx[good], pos[good])
        sb = np.full(tables[t]["m"], -1, dtype=np.int8)
        sb[pos[good]] = split_all[ridx[good]]
        split_bar[t] = sb

    base_rows = []
    for i, (name, _, _) in enumerate(RULES[:N_FIXED]):
        v = np.concatenate([tables[t]["r"][i][tables[t]["valid"]] for t in names]).astype(float)
        held = np.concatenate([tables[t]["ek"][i][tables[t]["valid"]] for t in names]).astype(float)
        ok = np.isfinite(v)
        base_rows.append(dict(rule_set=name, n_stock_days=int(ok.sum()), mean_r=float(v[ok].mean()),
                              median_bars_held=float(np.median(held[ok]))))
    trades = []
    rng = np.random.default_rng(seed)
    for n_done, pat in enumerate(patterns.itertuples(index=False), 1):
        truth_all = np.ones(len(panel), dtype=bool)
        for feature, bucket in pat.conditions:
            truth_all &= (buckets[feature].to_numpy() == bucket)
        if not truth_all.any():
            continue
        for t in names:
            if t not in pos_by_t:
                continue
            ridx, pos = pos_by_t[t]
            T = tables[t]
            truth = np.zeros(T["m"], dtype=bool)
            truth[pos[truth_all[ridx]]] = True
            occ = np.nonzero(truth & T["valid"])[0]
            if len(occ) == 0:
                continue
            gbase = G["off"][t]
            for i, (name, kind, _) in enumerate(RULES):
                if kind == "pattern":
                    r, held = pattern_exit_trades(T, occ, truth, cost)
                else:
                    r = T["r"][i][occ].astype(float)
                    held = T["ek"][i][occ].astype(np.int64)
                take = select_one_at_a_time(occ, occ + held, np.isfinite(r))
                if len(take) == 0:
                    continue
                oc = occ[take]
                trades.append(pd.DataFrame(dict(
                    pattern_id=int(pat.pattern_id), rule_set=name, ticker=t, bar=oc, gidx=gbase + oc,
                    date=T["dates"][oc], split=split_bar[t][oc], r=r[take], held=held[take])))
        if n_done % 10 == 0:
            log(f"  patterns: {n_done}/{len(patterns)}  ({time.time() - t0:.0f}s)")
    if not trades:
        return pd.DataFrame(), pd.DataFrame(base_rows), pd.DataFrame()
    tr = pd.concat(trades, ignore_index=True)

    # baselines of every trade: random entries on the same date (other stocks) and in the same stock (other days)
    tr["base_date"] = np.nan
    tr["base_stock"] = np.nan
    for i, (name, kind, _) in enumerate(RULES):
        m = (tr["rule_set"] == name).to_numpy()
        if not m.any():
            continue
        rows, L = tr.loc[m, "gidx"].to_numpy(), tr.loc[m, "held"].to_numpy()
        tr.loc[m, "base_date"] = control_in_chunks(G, rows, i, L, cost, rng, "date", n_draws)
        tr.loc[m, "base_stock"] = control_in_chunks(G, rows, i, L, cost, rng, "stock", n_draws)
        log(f"  controls: {name} ({time.time() - t0:.0f}s)")
    tr["excess_date"] = tr["r"] - tr["base_date"]
    tr["excess_stock"] = tr["r"] - tr["base_stock"]
    pe = tr[tr["rule_set"] == "pattern_exit"]
    if len(pe):
        base_rows.append(dict(rule_set="pattern_exit", n_stock_days=len(pe), mean_r=float(pe["r"].mean()),
                              median_bars_held=float(pe["held"].median())))

    # the test per cell
    cal = {}
    for s in (0, 1):
        cal[s] = np.unique(np.concatenate([tables[t]["dates"][split_bar[t] == s] for t in names if t in split_bar]))
    cells = []
    for (pid, rule, sp), g in tr[tr["split"].isin([0, 1])].groupby(["pattern_id", "rule_set", "split"]):
        g = g[np.isfinite(g["excess_date"]) & np.isfinite(g["excess_stock"])]
        row = dict(pattern_id=pid, rule_set=rule, split=int(sp), n_trades=len(g), n_stocks=g["ticker"].nunique(),
                   mean_r=float(g["r"].mean()) if len(g) else np.nan,
                   mean_base_date=float(g["base_date"].mean()) if len(g) else np.nan,
                   mean_base_stock=float(g["base_stock"].mean()) if len(g) else np.nan,
                   median_bars_held=float(g["held"].median()) if len(g) else np.nan)
        if len(g) >= MIN_TRADES and len(cal[int(sp)]) > 50:
            for c in ("date", "stock"):
                x = g[f"excess_{c}"].to_numpy(float)
                p, lo, hi = two_way_cluster_pvalue(x, g["date"].to_numpy(), g["ticker"].to_numpy(), 0.0, cal[int(sp)], n_boot=1000)
                se = (hi - lo) / 3.92 if np.isfinite(hi) and hi > lo else np.nan
                row.update({f"mean_excess_{c}": float(x.mean()), f"p_{c}": p, f"z_{c}": float(x.mean()) / se if se and np.isfinite(se) else 0.0})
            # the verdict uses the weaker of the two comparisons
            row.update(status="judged", mean_excess=min(row["mean_excess_date"], row["mean_excess_stock"]),
                       z=min(row["z_date"], row["z_stock"]))
        else:
            row.update(status="too_few", mean_excess=np.nan, z=np.nan)
        cells.append(row)
    return pd.DataFrame(cells), pd.DataFrame(base_rows), tr
