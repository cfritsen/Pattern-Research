"""Day-by-day replay of structure-break setups against daily highs and lows (signals work, slice two).

The simulation is written for the long side only; the short side runs on a price series multiplied by -1
(see signals.stock_setups). It is vectorised across all setups of one stock: every setup advances one bar per
loop step, so 252 steps handle thousands of setups at once.

Rules (spec, 2026-12-12/13):
  * A setup decided at the close of bar t places a buy-stop-limit for bar t+1 onward: trigger = entry level,
    do-not-chase limit = upper. 
  * Bar opens above the limit: the setup is missed (status MISSED). Bar opens at or below the stop before any
    fill: invalidated. Bar trades down to the stop without reaching the entry: invalidated.
  * Fill: at the open on a gap through the entry, otherwise at the entry level. If the same bar also reaches
    the stop, the trade is stopped out that bar (stop counts first when a bar touches both stop and target).
  * After the fill: a gap through the stop exits at the open; otherwise the stop fills at the stop price; a fixed
    target exits at the target (at the open if it gaps over it). The 'trail' exit has no target: the stop moves up
    to each new confirmed, unbroken swing low (minus the buffer) and never down.
  * Still open after CAP bars: exit at the close of that bar (flagged). Data ending first: exit at the last close.
  * Result in R multiples after the round-trip cost: R = ((exit - entry) / entry - cost) / ((entry - stop) / entry).
"""
from __future__ import annotations

import numpy as np

from patternlab.signals import STOP_BUFFER_ATR

CAP_BARS = 252

# status codes
MISSED, INVALIDATED, EXPIRED, CLOSED, CAPPED, DATA_END = 0, 1, 2, 3, 4, 5
STATUS_NAMES = {0: "missed", 1: "invalidated", 2: "expired", 3: "closed", 4: "capped", 5: "data_end"}

# the seven rule sets: (name, stop rule, exit)
RULE_SETS = [
    ("swing_1.5R", "swing", 1.5), ("swing_2R", "swing", 2.0), ("swing_3R", "swing", 3.0),
    ("atr_1.5R", "atr", 1.5), ("atr_2R", "atr", 2.0), ("atr_3R", "atr", 3.0),
    ("swing_trail", "swing", None),
]

# the bounce family's seven rule sets: the zone stop replaces the swing stop (limit entry, simulate_limit)
BOUNCE_RULE_SETS = [
    ("zone_1.5R", "zone", 1.5), ("zone_2R", "zone", 2.0), ("zone_3R", "zone", 3.0),
    ("atr_1.5R", "atr", 1.5), ("atr_2R", "atr", 2.0), ("atr_3R", "atr", 3.0),
    ("zone_trail", "zone", None),
]


def simulate(o, h, l, c, sig, entry, upper, stop0, target_mult, trail_level=None, trail_atr=None,
             cost: float = 0.0, cap: int = CAP_BARS, chandelier: float | None = None,
             exit_flag: np.ndarray | None = None) -> dict[str, np.ndarray]:
    """Long-only simulation for setups decided at the close of bars `sig`.
    entry/upper/stop0: per-setup prices. target_mult: R multiple of the target (None = trailing stop).
    trail_level/trail_atr: per-bar arrays (as of that bar's close) used by the trailing stop.
    chandelier (pattern-alone test, 2026-12-15): with target_mult None and no trail_level, the stop trails at
    `chandelier` x ATR below the highest close since the entry (trail_atr = the per-bar ATR array); never moves down.
    exit_flag (moving-average test, 2026-12-15): per-bar bool; if it is True on the close of bar j and the trade was
    filled on bar j or earlier, the trade closes by a market order at the open of bar j + 1 (before that bar's stop or
    target can act). target_mult may be an array with one multiple per setup.
    Returns per-setup arrays: status, fill_k (bars after the setup bar, 0 if never filled), exit_k, entry_px,
    exit_px, r (NaN if no trade)."""
    m = len(c)
    sig = np.asarray(sig, dtype=np.int64)
    S = len(sig)
    entry = np.asarray(entry, float)
    upper = np.asarray(upper, float)
    stop = np.asarray(stop0, float).copy()
    stop_init = stop.copy()
    target = entry + (target_mult * (entry - stop_init) if target_mult is not None else 0.0)
    trailing = target_mult is None
    hi_close = np.full(S, -np.inf)                   # highest close since the entry (chandelier trail)

    status = np.full(S, -1, dtype=np.int8)           # -1 = still running
    filled = np.zeros(S, dtype=bool)
    fill_k = np.zeros(S, dtype=np.int32)
    exit_k = np.zeros(S, dtype=np.int32)
    end_k = np.zeros(S, dtype=np.int32)           # bar offset at which the setup resolved (any outcome)
    entry_px = np.full(S, np.nan)
    exit_px = np.full(S, np.nan)

    for k in range(1, cap + 1):
        alive = np.nonzero(status < 0)[0]
        if alive.size == 0:
            break
        j = sig[alive] + k
        off = j >= m                                     # data ended
        if off.any():
            a_off = alive[off]
            pend = ~filled[a_off]
            status[a_off[pend]] = EXPIRED
            end_k[a_off[pend]] = m - 1 - sig[a_off[pend]]
            op = a_off[~pend]
            status[op] = DATA_END
            exit_px[op] = c[m - 1]
            exit_k[op] = m - 1 - sig[op]
            alive, j = alive[~off], j[~off]
            if alive.size == 0:
                break
        oj, hj, lj, cj = o[j], h[j], l[j], c[j]
        f = filled[alive]

        # ---- pending setups -------------------------------------------------------------
        pi = np.nonzero(~f)[0]
        if pi.size:
            ids = alive[pi]
            o_, h_, l_, e_, u_, s_ = oj[pi], hj[pi], lj[pi], entry[ids], upper[ids], stop[ids]
            dead_gap = o_ <= s_
            missed = ~dead_gap & (o_ > u_)
            gap_fill = ~dead_gap & ~missed & (o_ >= e_)
            touch_fill = ~dead_gap & ~missed & (o_ < e_) & (h_ >= e_)
            dead_touch = ~dead_gap & ~missed & (o_ < e_) & (h_ < e_) & (l_ <= s_)
            status[ids[dead_gap | dead_touch]] = INVALIDATED
            status[ids[missed]] = MISSED
            end_k[ids[dead_gap | dead_touch | missed]] = k
            nf = gap_fill | touch_fill
            if nf.any():
                fid = ids[nf]
                filled[fid] = True
                fill_k[fid] = k
                entry_px[fid] = np.where(gap_fill[nf], o_[nf], e_[nf])
                # same-bar exits after the fill: the stop counts first
                same = np.nonzero(nf)[0]
                s_nf, l_nf, h_nf = s_[nf], l_[nf], h_[nf]
                stopped = l_nf <= s_nf
                status[fid[stopped]] = CLOSED
                exit_px[fid[stopped]] = s_nf[stopped]
                exit_k[fid[stopped]] = k
                if not trailing:
                    t_nf = target[fid]
                    hit = ~stopped & (h_nf >= t_nf)
                    status[fid[hit]] = CLOSED
                    exit_px[fid[hit]] = np.maximum(t_nf[hit], entry_px[fid[hit]])
                    exit_k[fid[hit]] = k
                else:
                    surv = fid[~stopped]
                    _raise_trail(stop, surv, j[pi][nf][~stopped], trail_level, trail_atr)
                    _raise_chandelier(stop, hi_close, surv, j[pi][nf][~stopped], c, trail_atr, chandelier, entry_px)
            if k == cap:                                    # never filled within the cap
                left = ids[(status[ids] < 0) & ~filled[ids]]
                status[left] = EXPIRED
                end_k[left] = k

        # ---- open trades (filled on an earlier bar) --------------------------------------
        oi = np.nonzero(f)[0]
        if oi.size:
            ids = alive[oi]
            o_, h_, l_ = oj[oi], hj[oi], lj[oi]
            s_ = stop[ids]
            if exit_flag is not None:                       # closed below the 50 on the previous bar: out at this open
                mx = exit_flag[j[oi] - 1]
                status[ids[mx]] = CLOSED
                exit_px[ids[mx]] = o_[mx]
                exit_k[ids[mx]] = k
            else:
                mx = np.zeros(len(oi), dtype=bool)
            gap = ~mx & (o_ <= s_)
            hit_stop = ~mx & ~gap & (l_ <= s_)
            done = gap | hit_stop
            status[ids[done]] = CLOSED
            exit_px[ids[done]] = np.where(gap[done], o_[done], s_[done])
            exit_k[ids[done]] = k
            if not trailing:
                t_ = target[ids]
                hit = ~mx & ~done & (h_ >= t_)
                status[ids[hit]] = CLOSED
                exit_px[ids[hit]] = np.maximum(t_[hit], o_[hit])
                exit_k[ids[hit]] = k
                done = done | hit
            else:
                keep = ~mx & ~done
                surv = ids[keep]
                _raise_trail(stop, surv, j[oi][keep], trail_level, trail_atr)
                _raise_chandelier(stop, hi_close, surv, j[oi][keep], c, trail_atr, chandelier, entry_px)

        if k == cap:                                        # still open at the cap: exit at this bar's close
            rem = np.nonzero((status[alive] < 0) & filled[alive])[0]
            ids = alive[rem]
            status[ids] = CAPPED
            exit_px[ids] = cj[rem]
            exit_k[ids] = k

    status[status < 0] = EXPIRED
    end_k = np.where(filled, exit_k, np.where(end_k == 0, cap, end_k))
    scale = np.abs(entry_px)                         # the short side runs on negated prices
    risk = (entry_px - stop_init) / scale
    gross = (exit_px - entry_px) / scale
    r = np.where(np.isfinite(exit_px) & (risk > 0), (gross - cost) / risk, np.nan)
    return dict(status=status, fill_k=fill_k, exit_k=exit_k, end_k=end_k, entry_px=entry_px, exit_px=exit_px, r=r,
                risk=risk)


def simulate_limit(o, h, l, c, sig, entry, stop0, target_mult, trail_level=None, trail_atr=None,
                   cost: float = 0.0, cap: int = CAP_BARS, expire: int | None = None) -> dict[str, np.ndarray]:
    """Long-only simulation of a LIMIT entry (the bounce family) for setups decided at the close of bars `sig`.
    The buy limit rests at `entry` (below the market). Rules (owner approved 2026-12-14):
      * it fills on the first later bar whose low reaches the entry, at the entry; a bar that OPENS at or below the
        entry fills at the open (a better price);
      * a bar that opens at or below the stop kills the setup (INVALIDATED, no trade), as in the breakout replay;
      * a bar that opens above the entry and reaches the target without reaching the stop ends the signal (MISSED):
        the target came before the entry, or the order of the day is unknown and the trade is not taken;
      * a bar that fills the entry and also reaches the stop counts as the stop, entered and exited on the same bar;
        a bar that reaches both stop and target counts as the stop;
      * the signal expires after `expire` bars without a fill (default: `cap`); target_mult may be an array with one
        multiple per setup (Fibonacci test, 2026-12-15).
    R is the profit per share divided by the PLANNED risk per share (entry minus stop), so a better fill does not
    shrink the denominator. Returns the same arrays as simulate; risk is the planned risk as a fraction of the entry."""
    m = len(c)
    sig = np.asarray(sig, dtype=np.int64)
    S = len(sig)
    entry = np.asarray(entry, float)
    stop = np.asarray(stop0, float).copy()
    stop_init = stop.copy()
    trailing = target_mult is None
    target = entry + target_mult * (entry - stop_init) if not trailing else np.full(S, np.inf)

    status = np.full(S, -1, dtype=np.int8)
    filled = np.zeros(S, dtype=bool)
    fill_k = np.zeros(S, dtype=np.int32)
    exit_k = np.zeros(S, dtype=np.int32)
    end_k = np.zeros(S, dtype=np.int32)
    entry_px = np.full(S, np.nan)
    exit_px = np.full(S, np.nan)

    for k in range(1, cap + 1):
        alive = np.nonzero(status < 0)[0]
        if alive.size == 0:
            break
        j = sig[alive] + k
        off = j >= m
        if off.any():
            a_off = alive[off]
            pend = ~filled[a_off]
            status[a_off[pend]] = EXPIRED
            end_k[a_off[pend]] = m - 1 - sig[a_off[pend]]
            op = a_off[~pend]
            status[op] = DATA_END
            exit_px[op] = c[m - 1]
            exit_k[op] = m - 1 - sig[op]
            alive, j = alive[~off], j[~off]
            if alive.size == 0:
                break
        oj, hj, lj, cj = o[j], h[j], l[j], c[j]
        f = filled[alive]

        # ---- pending limit orders ----------------------------------------------------------
        pi = np.nonzero(~f)[0]
        if pi.size:
            ids = alive[pi]
            o_, h_, l_, e_, s_, t_ = oj[pi], hj[pi], lj[pi], entry[ids], stop[ids], target[ids]
            dead_gap = o_ <= s_
            above = ~dead_gap & (o_ > e_)
            ran = above & (h_ >= t_) & ~(l_ <= s_)
            gap_fill = ~dead_gap & (o_ <= e_)
            touch_fill = above & ~ran & (l_ <= e_)
            status[ids[dead_gap]] = INVALIDATED
            status[ids[ran]] = MISSED
            end_k[ids[dead_gap | ran]] = k
            nf = gap_fill | touch_fill
            if nf.any():
                fid = ids[nf]
                filled[fid] = True
                fill_k[fid] = k
                entry_px[fid] = np.where(gap_fill[nf], o_[nf], e_[nf])
                s_nf, l_nf, h_nf = s_[nf], l_[nf], h_[nf]
                stopped = l_nf <= s_nf
                status[fid[stopped]] = CLOSED
                exit_px[fid[stopped]] = s_nf[stopped]
                exit_k[fid[stopped]] = k
                if not trailing:
                    t_nf = t_[nf]
                    hit = ~stopped & (h_nf >= t_nf)            # only a gap-open fill can reach here with the target hit
                    status[fid[hit]] = CLOSED
                    exit_px[fid[hit]] = t_nf[hit]
                    exit_k[fid[hit]] = k
                else:
                    surv = fid[~stopped]
                    _raise_trail(stop, surv, j[pi][nf][~stopped], trail_level, trail_atr)
            if k == (cap if expire is None else min(expire, cap)):
                left = ids[(status[ids] < 0) & ~filled[ids]]
                status[left] = EXPIRED
                end_k[left] = k

        # ---- open trades (filled on an earlier bar) ------------------------------------------
        oi = np.nonzero(f)[0]
        if oi.size:
            ids = alive[oi]
            o_, h_, l_ = oj[oi], hj[oi], lj[oi]
            s_ = stop[ids]
            gap = o_ <= s_
            hit_stop = ~gap & (l_ <= s_)
            done = gap | hit_stop
            status[ids[done]] = CLOSED
            exit_px[ids[done]] = np.where(gap[done], o_[done], s_[done])
            exit_k[ids[done]] = k
            if not trailing:
                t_ = target[ids]
                hit = ~done & (h_ >= t_)
                status[ids[hit]] = CLOSED
                exit_px[ids[hit]] = np.maximum(t_[hit], o_[hit])
                exit_k[ids[hit]] = k
                done = done | hit
            else:
                surv = ids[~done]
                _raise_trail(stop, surv, j[oi][~done], trail_level, trail_atr)

        if k == cap:
            rem = np.nonzero((status[alive] < 0) & filled[alive])[0]
            ids = alive[rem]
            status[ids] = CAPPED
            exit_px[ids] = cj[rem]
            exit_k[ids] = k

    status[status < 0] = EXPIRED
    end_k = np.where(filled, exit_k, np.where(end_k == 0, cap, end_k))
    planned = entry - stop_init
    risk = planned / np.abs(entry)
    r = np.where(np.isfinite(exit_px) & (planned > 0),
                 ((exit_px - entry_px) - cost * np.abs(entry_px)) / planned, np.nan)
    return dict(status=status, fill_k=fill_k, exit_k=exit_k, end_k=end_k, entry_px=entry_px, exit_px=exit_px, r=r,
                risk=risk)


def _raise_chandelier(stop, hi_close, ids, j, c, atr, mult, entry_px):
    """Trail the stop to `mult` x ATR below the highest close since the entry, using what is known at the close
    of bar j. Never moves it down. Does nothing when mult is None."""
    if ids.size == 0 or mult is None:
        return
    hi_close[ids] = np.maximum(np.maximum(hi_close[ids], c[j]), entry_px[ids])
    cand = hi_close[ids] - mult * atr[j]
    good = np.isfinite(cand) & (cand > stop[ids])
    stop[ids[good]] = cand[good]


def _raise_trail(stop, ids, j, trail_level, trail_atr):
    """Move the trailing stop of open trades up to the latest confirmed, unbroken swing low (minus the buffer),
    using what is known at the close of bar j. Never moves it down."""
    if ids.size == 0 or trail_level is None:
        return
    cand = trail_level[j] - STOP_BUFFER_ATR * trail_atr[j]
    good = np.isfinite(cand) & (cand > stop[ids])
    stop[ids[good]] = cand[good]
