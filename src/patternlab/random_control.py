"""Random-entry control (owner-approved design, spec 2026-12-14).

Question: does an unconditional signal's R beat entries placed at random through the same replay, with the same
stops, targets and cost? The signal trades are the pattern-free, thinned baseline trades of the signal stage (one
signal family, one split). For every signal trade, N_DRAWS random entries are drawn in each of two controls:

  * SAME-DATE control: random other stocks on the signal's own date (removes market-wide timing, e.g. 2020);
  * SAME-STOCK control: random other days of the signal's own stock, at least EXCLUDE_ROWS rows away from the signal
    (removes stock drift and the survivorship tilt of today's index members).

MATCHED RISK: a random entry gets the signal trade's own planned risk in ATR (stop = entry - risk_atr * ATR on the
decision bar) and the signal's target multiple (or the trailing stop). Entry is a MARKET fill at the next open and
carries the same cost constant as the signal replay (owner decision: in simulation a market order fills like a limit
order; spread and slippage are not tested here). Every random entry is its own trade (no thinning).

Effect = signal R minus the mean R of that trade's own valid draws, averaged over the signal trades, with a
date-clustered bootstrap interval on the signal's dates. Decision rule (fixed before any result): a signal beats random
only if the lower end of the 95% interval is above 0 against BOTH controls in BOTH periods, for the same side and rule
set.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from patternlab.config import index_data_dir
from patternlab.replay import simulate
from patternlab.ma_fib import MA_TRAIL_ATR, stock_ma_setups, weekly_state_daily
from patternlab.signal_stage import judge, rule_sets_of
from patternlab.signals import stock_setups

N_DRAWS = 20
EXCLUDE_ROWS = 10
CONTROLS = ("date", "stock")


def date_blocks(dates: np.ndarray):
    """Rows ordered by date, with the first position and count of every distinct date."""
    order = np.argsort(dates, kind="stable")
    ud, first, cnt = np.unique(dates[order], return_index=True, return_counts=True)
    return order, ud, first, cnt


def draw_same_date(rows: np.ndarray, dates: np.ndarray, tick_id: np.ndarray, blocks, rng, n: int) -> np.ndarray:
    """(len(rows), n) random panel rows on each signal row's date; -1 where the draw landed on the signal's own stock."""
    order, ud, first, cnt = blocks
    di = np.searchsorted(ud, dates[rows])
    u = np.floor(rng.random((len(rows), n)) * cnt[di][:, None]).astype(np.int64)
    picked = order[first[di][:, None] + u]
    return np.where(tick_id[picked] == tick_id[rows][:, None], -1, picked)


def draw_same_stock(rows: np.ndarray, starts: np.ndarray, lens: np.ndarray, tick_id: np.ndarray, rng, n: int,
                    exclude: int = EXCLUDE_ROWS) -> np.ndarray:
    """(len(rows), n) random rows of each signal row's own stock; -1 where the draw is within `exclude` rows of the
    signal's row (including the row itself)."""
    tid = tick_id[rows]
    u = np.floor(rng.random((len(rows), n)) * lens[tid][:, None]).astype(np.int64)
    picked = starts[tid][:, None] + u
    return np.where(np.abs(picked - rows[:, None]) <= exclude, -1, picked)


def sim_matched(st: dict, side: str, sig: np.ndarray, risk_atr: np.ndarray, mult, cost: float) -> np.ndarray:
    """R of market entries decided at the close of bars `sig` and filled at the next open, with the stop
    risk_atr * ATR(sig) beyond the entry and the given target multiple (None = the trailing stop). NaN where no trade
    is possible (no next bar, no ATR)."""
    o, h, l, c = st["prices_" + side]
    s = st[side]
    a = s["atr"]
    m = len(c)
    sig = np.asarray(sig, dtype=np.int64)
    risk_atr = np.asarray(risk_atr, dtype=float)
    per_trade = np.ndim(mult) > 0                      # one target multiple per entry (Fibonacci)
    r = np.full(len(sig), np.nan)
    ok = (sig >= 0) & (sig + 1 < m)
    idx = np.nonzero(ok)[0]
    if idx.size == 0:
        return r
    sg = sig[idx]
    a_s = a[sg]
    good = np.isfinite(a_s) & (risk_atr[idx] > 0)
    idx, sg, a_s = idx[good], sg[good], a_s[good]
    if per_trade:
        mult = np.asarray(mult, dtype=float)
    if idx.size == 0:
        return r
    entry = o[sg + 1]
    stop0 = entry - risk_atr[idx] * a_s
    mult_use = np.asarray(mult, dtype=float)[idx] if per_trade else mult
    chand = MA_TRAIL_ATR if (mult is None and s["trail_level"] is None) else None     # the moving-average family
    res = simulate(o, h, l, c, sg, entry, np.full(len(sg), np.inf), stop0, mult_use, s["trail_level"], a, cost=cost,
                   chandelier=chand, exit_flag=s.get("exit_flag"))
    r[idx] = res["r"]
    return r


def _accumulate(pl: dict, control: str, ti: np.ndarray, r: np.ndarray) -> None:
    ok = np.isfinite(r)
    n = len(pl["r"])
    pl["sum_" + control] += np.bincount(ti[ok], weights=r[ok], minlength=n)
    pl["cnt_" + control] += np.bincount(ti[ok], minlength=n)


def _simulate_picks(st, side, pl, control, ti, pr, dates, index, cost, regime=None) -> None:
    """regime = (weekly state per bar, wanted state): only random entries made in that weekly regime count (the weekly
    trend filter of the fib_wk family is matched in the controls)."""
    sig = index.get_indexer(pd.DatetimeIndex(dates[pr]))
    mult = pl["mult"][ti] if np.ndim(pl["mult"]) > 0 else pl["mult"]
    r = sim_matched(st, side, sig, pl["ra"][ti], mult, cost)
    if regime is not None:
        wst, want = regime
        r = np.where((sig >= 0) & (wst[np.clip(sig, 0, None)] == want), r, np.nan)
    _accumulate(pl, control, ti, r)


def run_control(cfg: dict, P: dict, cost: float, family: str, n_draws: int = N_DRAWS, seed: int = 20261214,
                log=print, match_regime: bool = False) -> pd.DataFrame:
    """The control for every side and rule set of one split. P: the result of signal_stage.prepare_split.
    match_regime (fib_wk only): count a random entry only if it is made in the same weekly regime as the signal; off by
    default (the owner's test: does the gate plus the entry beat random entries on any day)."""
    import time
    rules = rule_sets_of(family)
    tick, dates, tick_id, starts, lens = P["tick"], P["dates"], P["ticker_id"], P["starts"], P["lens"]
    blocks = date_blocks(dates)
    edges = np.r_[starts, len(tick)]
    names = tick[starts]
    raw_dir = index_data_dir(cfg, "raw")
    out = []
    t0 = time.time()
    for si, side in enumerate(("long", "short")):
        plans = []
        for ri, (name, _, mult) in enumerate(rules):
            bt = P["base_trades"][(side, ri)]
            if bt is None or len(bt["rows"]) == 0:
                continue
            rows = bt["rows"].astype(np.int64)
            ra = P["outcomes"][(side, ri)]["risk_atr"][rows].astype(float)
            r_sig = np.asarray(bt["r"], dtype=float)
            tmult = P["outcomes"][(side, ri)]["tmult"][rows].astype(float) if family in ("fib", "fib_wk") else None
            ok = np.isfinite(ra) & (ra > 0) & np.isfinite(r_sig) & (np.isfinite(tmult) if tmult is not None else True)
            rows, ra, r_sig = rows[ok], ra[ok], r_sig[ok]
            if tmult is not None:
                mult, tmult = tmult[ok], None
            if len(rows) == 0:
                continue
            rng = np.random.default_rng([seed, ri, si, 0])
            picked = draw_same_date(rows, dates, tick_id, blocks, rng, n_draws)
            fti = np.repeat(np.arange(len(rows)), n_draws)
            fpr = picked.ravel()
            keep = fpr >= 0
            fti, fpr = fti[keep].astype(np.int64), fpr[keep].astype(np.int64)
            srt = np.argsort(fpr, kind="stable")
            fti, fpr = fti[srt], fpr[srt]
            n = len(rows)
            plans.append(dict(ri=ri, name=name, mult=mult, rows=rows, ra=ra, r=r_sig, dates=dates[rows], ti=fti, pr=fpr,
                              bounds=np.searchsorted(fpr, edges), tb=np.searchsorted(rows, edges),
                              sum_date=np.zeros(n), cnt_date=np.zeros(n), sum_stock=np.zeros(n), cnt_stock=np.zeros(n)))
        for b in range(len(starts)):
            work = any(pl["bounds"][b + 1] > pl["bounds"][b] or pl["tb"][b + 1] > pl["tb"][b] for pl in plans)
            path = raw_dir / f"{names[b]}.parquet"
            if not work or not path.exists():
                continue
            df = pd.read_parquet(path)
            st = stock_ma_setups(df) if family == "ma_break" else stock_setups(df)
            wst = weekly_state_daily(df) if (family == "fib_wk" and match_regime) else None
            regime = (wst, 1 if side == "long" else -1) if wst is not None else None
            for pl in plans:
                lo, hi = pl["bounds"][b], pl["bounds"][b + 1]
                if hi > lo:
                    _simulate_picks(st, side, pl, "date", pl["ti"][lo:hi], pl["pr"][lo:hi], dates, df.index, cost, regime)
                t0_, t1_ = pl["tb"][b], pl["tb"][b + 1]
                if t1_ > t0_:
                    rng = np.random.default_rng([seed, pl["ri"], si, 1 + b])
                    picked = draw_same_stock(pl["rows"][t0_:t1_], starts, lens, tick_id, rng, n_draws)
                    ti = np.repeat(np.arange(t0_, t1_), n_draws)
                    pr = picked.ravel()
                    k = pr >= 0
                    _simulate_picks(st, side, pl, "stock", ti[k], pr[k], dates, df.index, cost, regime)
            if (b + 1) % 100 == 0:
                log(f"  control {side}: {b + 1}/{len(starts)} stocks, {time.time() - t0:.0f}s")
        for pl in plans:
            rec = dict(family=family, side=side, rule_set=pl["name"], n_signal_trades=len(pl["rows"]),
                       signal_r=float(np.mean(pl["r"])), mean_risk_atr=float(np.mean(pl["ra"])))
            for c in CONTROLS:
                cnt, sm = pl["cnt_" + c], pl["sum_" + c]
                v = cnt > 0
                if v.sum() < 2:
                    rec.update({f"{c}_n": int(v.sum())})
                    continue
                ctrl = sm[v] / cnt[v]
                diff = pl["r"][v] - ctrl
                _, lo, hi = judge(diff, pl["dates"][v])
                rec.update({f"{c}_n": int(v.sum()), f"{c}_draws": float(cnt[v].mean()),
                            f"{c}_signal_r": float(pl["r"][v].mean()), f"{c}_control_r": float(ctrl.mean()),
                            f"{c}_effect": float(diff.mean()), f"{c}_lo": float(lo), f"{c}_hi": float(hi)})
            out.append(rec)
    return pd.DataFrame(out)


def verdict(by_split: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """One row per side and rule set: BEATS RANDOM only if the lower end of the interval is above 0 in all four
    comparisons (both controls, both periods). by_split: {'discovery': frame, 'confirm': frame}."""
    parts = []
    for label, f in by_split.items():
        g = f.set_index(["side", "rule_set"])
        for c in CONTROLS:
            if f"{c}_lo" in g:
                parts.append(pd.DataFrame({f"{label}_{c}": g[f"{c}_effect"], f"{label}_{c}_lo": g[f"{c}_lo"]}))
    wide = pd.concat(parts, axis=1) if parts else pd.DataFrame()
    los = [c for c in wide.columns if c.endswith("_lo")]
    expected = len(by_split) * len(CONTROLS)
    wide["beats_random"] = (wide[los] > 0).all(axis=1) if len(los) == expected else False
    return wide.reset_index()
