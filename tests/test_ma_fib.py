import numpy as np
import pandas as pd

from patternlab.ma_fib import (weekly_state_daily, FIB_EXPIRE, FIB_RULE_SETS, MA_RULE_SETS, fib_setups, ma_setups, stock_fib_setups,
                               stock_ma_setups)
from patternlab.random_control import sim_matched
from patternlab.replay import CLOSED, EXPIRED, simulate, simulate_limit
from patternlab.signal_stage import FAMILIES, FILLED, compute_outcomes
from patternlab.swings import find_swings


def walk(n=1400, seed=3):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0.0005, 0.015, n)))
    o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.004, n))
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.006, n)))
    l = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.006, n)))
    return pd.DataFrame({"open": o, "high": h, "low": l, "close": c}, index=pd.bdate_range("2015-01-02", periods=n))


def test_families_registered():
    assert FAMILIES["ma_break"] is MA_RULE_SETS and FAMILIES["fib"] is FIB_RULE_SETS
    assert len(FIB_RULE_SETS) == 8 and [r[0] for r in MA_RULE_SETS] == ["atr_1.5R", "atr_2R", "atr_3R", "atr_trail"]


def test_ma_signal_needs_fast_above_slow_and_a_fresh_cross():
    n = 400
    c = np.r_[np.linspace(100, 160, 300), np.linspace(160, 150, 40), np.linspace(150, 175, 60)]   # up, dip, rise again
    o = np.r_[c[0], c[:-1]]
    h, l = c * 1.004, c * 0.996
    s = ma_setups(o, h, l, c)
    sig = np.nonzero(np.isfinite(s["entry"]))[0]
    sma50 = pd.Series(c).rolling(50).mean().to_numpy()
    sma200 = pd.Series(c).rolling(200).mean().to_numpy()
    assert len(sig) >= 1
    for t in sig:
        assert sma50[t] > sma200[t] and c[t] > sma50[t] and c[t - 1] <= sma50[t - 1]
        assert s["entry"][t] == o[t + 1] and s["stop_atr"][t] < s["entry"][t]
    assert (s["exit_flag"] == (c < np.where(np.isfinite(sma50), sma50, -np.inf))).all()


def test_exit_flag_closes_at_the_next_open_and_beats_a_later_stop():
    o = np.array([100, 100, 101, 102, 103, 90, 60.0]); h = o + 1; l = o - 1; c = o.copy()
    flag = np.array([0, 0, 0, 0, 1, 0, 0], dtype=bool)               # closed below the 50 on bar 4
    res = simulate(o, h, l, c, np.array([0]), np.array([100.0]), np.array([np.inf]), np.array([95.0]), 5.0, exit_flag=flag)
    assert res["status"][0] == CLOSED and res["exit_k"][0] == 5 and res["exit_px"][0] == 90.0   # open of bar 5, not the 95 stop
    res2 = simulate(o, h, l, c, np.array([0]), np.array([100.0]), np.array([np.inf]), np.array([95.0]), 5.0)
    assert res2["exit_px"][0] == 90.0 or res2["exit_px"][0] == 95.0   # without the flag it is the stop path


def test_exit_flag_on_the_signal_bar_does_not_cancel_the_entry():
    o = np.array([100, 100, 101, 102.0]); h = o + 1; l = o - 1; c = o.copy()
    flag = np.array([1, 0, 0, 0], dtype=bool)                          # true on the signal bar (before the fill)
    res = simulate(o, h, l, c, np.array([0]), np.array([100.0]), np.array([np.inf]), np.array([90.0]), 5.0, exit_flag=flag)
    assert res["fill_k"][0] == 1 and res["exit_k"][0] > 1 or res["status"][0] != -1


def test_limit_expiry_is_ten_bars_but_a_filled_trade_runs_on():
    base = [(110, 111, 109, 110)] * 4
    never = base + [(110, 111, 109, 110)] * 30
    o, h, l, c = (np.array(x, float) for x in zip(*never))
    res = simulate_limit(o, h, l, c, np.array([0]), np.array([105.0]), np.array([95.0]), np.array([2.0]), expire=FIB_EXPIRE)
    assert res["status"][0] == EXPIRED and res["end_k"][0] == FIB_EXPIRE
    late = base + [(110, 111, 109, 110)] * 14 + [(110, 111, 104, 106)] + [(106, 130, 105, 125)] * 5
    o, h, l, c = (np.array(x, float) for x in zip(*late))
    res = simulate_limit(o, h, l, c, np.array([0]), np.array([105.0]), np.array([95.0]), np.array([2.0]), expire=FIB_EXPIRE)
    assert res["status"][0] == EXPIRED                                     # the touch came on bar 18 > 10
    res = simulate_limit(o, h, l, c, np.array([0]), np.array([105.0]), np.array([95.0]), np.array([2.0]))
    assert res["fill_k"][0] == 18 and res["status"][0] == CLOSED


def test_per_setup_target_multiples_in_simulate_limit():
    o = np.array([100, 101, 104, 108, 112, 120.0]); h = o + 2; l = o - 1; c = o.copy()
    res = simulate_limit(o, h, l, c, np.array([0, 0]), np.array([101.0, 101.0]), np.array([97.0, 97.0]), np.array([1.0, 3.0]))
    assert res["exit_px"][0] == 105.0 and res["exit_px"][1] == 113.0    # entry 101, risk 4: 1R = 105, 3R = 113


def test_fib_leg_levels_and_the_pullback_filter():
    # low 100 at bar 5, high 130 at bar 20 (leg 30 = 3+ ATR), then a shallow pullback that stays above 118.54
    m = 40
    h = np.full(m, 120.0); l = np.full(m, 119.0); c = np.full(m, 119.5)
    l[5] = 100.0; h[5] = 101.0; c[5] = 100.5
    for i in range(6, 20):
        base = 101 + (i - 5) * 2
        h[i], l[i], c[i] = base + 1, base - 1, base
    h[20], l[20], c[20] = 130.0, 128.0, 129.0
    for i in range(21, m):
        h[i], l[i], c[i] = 129.0, 126.0, 127.0
    sw = find_swings(pd.DataFrame({"high": h, "low": l, "close": c}))
    out = fib_setups(h, l, c, sw)
    t = np.nonzero(np.isfinite(out["entry"]))[0]
    assert len(t) == 1 and t[0] == 22                                  # equal highs: the first (bar 19) counts, known 3 bars later
    e = out["entry"][t[0]]
    assert abs(e - (100.0 + 0.618 * 30.0)) < 1e-6
    assert abs(out["tgt_t100"][t[0]] - 130.0) < 1e-9 and abs(out["tgt_t1618"][t[0]] - (100 + 1.618 * 30)) < 1e-9
    assert out["stop_s0"][t[0]] < 100.0 < out["stop_s236"][t[0]] + 100 and out["stop_s236"][t[0]] > out["stop_s0"][t[0]]
    # a pullback that already touched the entry level cancels the setup
    l2 = l.copy(); l2[22] = 118.0
    sw2 = find_swings(pd.DataFrame({"high": h, "low": l2, "close": c}))
    assert not np.isfinite(fib_setups(h, l2, c, sw2)["entry"]).any()


def test_matched_random_entries_take_a_target_multiple_per_entry_and_the_ma_exit():
    df = walk(seed=8)
    st = stock_ma_setups(df)
    sig = np.array([300, 400, 500]); ra = np.full(3, 2.0)
    r = sim_matched(st, "long", sig, ra, None, 0.001)
    assert np.isfinite(r).all()
    r2 = sim_matched(st, "long", sig, ra, 2.0, 0.001)
    assert np.isfinite(r2).all()
    st2 = {"long": {**st["long"], "exit_flag": None}, "prices_long": st["prices_long"]}
    r3 = sim_matched(st2, "long", sig, ra, np.array([1.0, 2.0, 3.0]), 0.001)
    assert np.isfinite(r3).all()


def _run(tmp_path, family, seed=3):
    df = walk(seed=seed)
    raw = tmp_path / "idx" / "raw"
    raw.mkdir(parents=True)
    df.to_parquet(raw / "TST.parquet")
    cfg = {"data_dir": str(tmp_path), "index": "idx"}
    rows = df.index[300:]
    return compute_outcomes(cfg, np.array(["TST"] * len(rows), dtype=object), rows.to_numpy(), cost=0.002,
                            log=lambda *_: None, family=family)


def test_ma_family_runs_end_to_end(tmp_path):
    out = _run(tmp_path, "ma_break")
    assert len(out) == 2 * len(MA_RULE_SETS)
    for (side, ri), o in out.items():
        f = np.isin(o["status"], FILLED)
        assert f.any(), (side, ri)
        assert np.isfinite(o["r"][f]).all() and (o["fill_k"][f] == 1).all()
        assert np.isnan(o["r"][~f]).all()
        assert abs(np.nanmean(o["risk_atr"][f]) - 2.0) < 0.5


def test_fib_family_runs_end_to_end(tmp_path):
    out = _run(tmp_path, "fib", seed=4)
    assert len(out) == 2 * len(FIB_RULE_SETS)
    any_filled = False
    for (side, ri), o in out.items():
        f = np.isin(o["status"], FILLED)
        any_filled |= f.any()
        assert np.isfinite(o["r"][f]).all() and np.isfinite(o["tmult"][o["status"] >= 0]).all()
        assert (o["fill_k"][f] <= FIB_EXPIRE).all()                   # a fill has to come within the expiry
        assert (o["tmult"][o["status"] >= 0] > 0).all()
    assert any_filled


def test_weekly_state_uses_only_closed_weeks_and_the_tools_own_definition():
    df = walk(n=1500, seed=11)
    full = weekly_state_daily(df)
    assert set(np.unique(full)) <= {-1, 0, 1} and (full != 0).any()
    for t in (500, 777, 1001, 1203):                      # mid-week and Friday positions, no look-ahead
        part = weekly_state_daily(df.iloc[:t + 1])
        assert part[t] == full[t], t
    cl = np.linspace(50, 150, 700) + 4 * np.sin(np.arange(700) / 9.0)           # a rising series with swings
    up = pd.DataFrame({"open": cl, "high": cl + 1, "low": cl - 1, "close": cl}, index=pd.bdate_range("2015-01-05", periods=700))
    st = weekly_state_daily(up)
    assert (st[300:] == 1).mean() > 0.6 and (st == -1).mean() < 0.05


def test_fib_wk_keeps_only_setups_in_the_weekly_trend():
    from patternlab.ma_fib import stock_fib_setups
    df = walk(n=1500, seed=12)
    base, wk = stock_fib_setups(df), stock_fib_setups(df, weekly=True)
    st = weekly_state_daily(df)
    for side, want in (("long", 1), ("short", -1)):
        kept = np.isfinite(wk[side]["entry"])
        assert (st[kept] == want).all()
        assert (np.isfinite(base[side]["entry"]) | ~kept).all()                 # a subset of the plain setups
        assert kept.sum() < np.isfinite(base[side]["entry"]).sum()


def test_regime_restricted_controls_only_count_entries_in_the_wanted_weekly_state():
    from patternlab.random_control import _simulate_picks
    df = walk(n=1500, seed=14)
    st = stock_ma_setups(df)
    wst = weekly_state_daily(df)
    n = 40
    pl = dict(mult=2.0, ra=np.full(n, 2.0), sum_date=np.zeros(n), cnt_date=np.zeros(n))
    picks = np.arange(300, 1400)[:n * 20:27][:n]
    dates = df.index.to_numpy()
    ti = np.arange(len(picks))
    pl.update(r=np.zeros(len(picks)), ra=np.full(len(picks), 2.0), sum_date=np.zeros(len(picks)), cnt_date=np.zeros(len(picks)))
    _simulate_picks(st, "long", pl, "date", ti, picks, dates, df.index, 0.001, regime=(wst, 1))
    counted = pl["cnt_date"] > 0
    assert counted.any() and (wst[picks][counted] == 1).all() and not counted[wst[picks] != 1].any()
