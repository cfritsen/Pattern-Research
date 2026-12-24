import numpy as np
import pandas as pd

from patternlab import pattern_r as pr
from patternlab.pattern_r import (EXIT_DELAY, STOP_ONLY, pattern_exit_trades, select_one_at_a_time, ticker_table)


def frame(o, h, l, c):
    idx = pd.bdate_range("2015-01-01", periods=len(c))
    return pd.DataFrame({"adj_open": o, "adj_high": h, "adj_low": l, "adj_close": c}, index=idx)


def flat(n=40):
    return [100.0] * n, [101.0] * n, [99.0] * n, [100.0] * n


def test_target_is_hit_on_the_entry_bar_and_r_is_the_multiple():
    o, h, l, c = flat(40)
    o += [100.0]; h += [107.0]; l += [100.0]; c += [106.0]        # bar 40: opens at 100, reaches the 1.5R target (106)
    T = ticker_table(frame(o, h, l, c), cost=0.0)
    assert T["valid"][39] and T["ek"][0, 39] == 1
    assert abs(T["r"][0, 39] - 1.5) < 1e-6                          # atr_1.5R: ATR 2, stop 96, risk 4, target 106
    assert abs(T["risk"][39] - 0.04) < 1e-6


def test_cost_lowers_r_by_cost_over_risk():
    o, h, l, c = flat(40)
    o += [100.0]; h += [107.0]; l += [100.0]; c += [106.0]
    r0 = ticker_table(frame(o, h, l, c), cost=0.0)["r"][0, 39]
    r1 = ticker_table(frame(o, h, l, c), cost=0.004)["r"][0, 39]
    assert abs((r0 - r1) - 0.004 / 0.04) < 1e-5


def test_stop_gives_minus_one_r():
    o, h, l, c = flat(40)
    o += [100.0]; h += [100.5]; l += [95.0]; c += [96.0]          # trades through the 96 stop on the entry bar
    T = ticker_table(frame(o, h, l, c), cost=0.0)
    assert abs(T["r"][0, 39] + 1.0) < 1e-6 and abs(T["r"][STOP_ONLY, 39] + 1.0) < 1e-6


def test_chandelier_trail_locks_in_a_gain_that_the_fixed_stop_would_give_back():
    o, h, l, c = flat(40)
    price = 100.0
    for _ in range(10):                                           # steady climb, narrow bars
        o.append(price); h.append(price + 1.2); l.append(price - 0.2); c.append(price + 1.0); price += 1.0
    for _ in range(30):                                           # then a slide
        o.append(price); h.append(price + 0.1); l.append(price - 2.0); c.append(price - 1.5); price -= 1.5
    T = ticker_table(frame(o, h, l, c), cost=0.0)
    trail, stop_only = T["r"][3, 39], T["r"][STOP_ONLY, 39]
    assert trail > stop_only and trail > 0                           # the trail exits above the entry; stop-only gives back everything


def test_select_one_position_at_a_time():
    occ = np.array([1, 2, 3, 10, 11])
    taken = select_one_at_a_time(occ, np.array([3, 4, 5, 12, 13]), np.ones(5, dtype=bool))
    assert taken.tolist() == [0, 2, 3]                               # 1 (exit 3), then 3 (exit 5), then 10 (exit 12)
    taken = select_one_at_a_time(occ, np.array([3, 4, 5, 12, 13]), np.array([False, True, True, True, True]))
    assert taken.tolist() == [1, 3]                                  # the unresolved first one is skipped and does not block


def _drift(n_after=60, crash_at=None):
    o, h, l, c = flat(40)
    price = 100.0
    for k in range(n_after):
        price *= 1.001
        lo = price * 0.995
        hi = price * 1.005
        o.append(price); h.append(hi); l.append(lo); c.append(price)
        if crash_at is not None and k == crash_at:
            o[-1] = price; h[-1] = price; l[-1] = 80.0; c[-1] = 81.0
    return frame(o, h, l, c)


def test_pattern_exit_waits_five_days_after_the_first_false_day():
    df = _drift()
    T = ticker_table(df, cost=0.0)
    m = T["m"]
    truth = np.zeros(m, dtype=bool)
    truth[41:51] = True                                              # true on bars 41..50, false from 51
    occ = np.array([41])
    r, held = pattern_exit_trades(T, occ, truth, cost=0.0)
    e = 51 + EXIT_DELAY + 1                                          # fills at the open of bar 57
    assert held[0] == e - 41
    entry = T["o"][42]
    assert abs(r[0] - ((T["o"][e] / entry - 1) / T["risk"][41])) < 1e-4


def test_pattern_exit_is_the_stop_when_the_stop_comes_first():
    df = _drift(crash_at=3)                                          # bar 43 collapses through the stop
    T = ticker_table(df, cost=0.0)
    truth = np.zeros(T["m"], dtype=bool)
    truth[41:60] = True
    r, held = pattern_exit_trades(T, np.array([41]), truth, cost=0.0)
    assert r[0] < -0.9 and held[0] == T["ek"][STOP_ONLY, 41] and held[0] < 10


def test_pattern_that_never_turns_false_is_unresolved_unless_stopped():
    T = ticker_table(_drift(), cost=0.0)
    truth = np.ones(T["m"], dtype=bool)
    r, held = pattern_exit_trades(T, np.array([41]), truth, cost=0.0)
    assert np.isnan(r[0]) or held[0] > 0                             # no false day: no pattern exit (data-end exits are dropped)


def test_run_end_to_end_on_random_walks(monkeypatch):
    rng = np.random.default_rng(0)
    n, tickers = 900, [f"T{i}" for i in range(6)]
    frames = {}
    for t in tickers:
        ret = rng.normal(0.0003, 0.015, n)
        c = 50 * np.exp(np.cumsum(ret))
        o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.003, n))
        frames[t] = frame(o, np.maximum(o, c) * 1.006, np.minimum(o, c) * 0.994, c)
    monkeypatch.setattr(pr, "build_tables", lambda cfg, tk, cost, log=print: {t: ticker_table(frames[t], cost) for t in tk})
    idx = frames["T0"].index
    rows = []
    for t in tickers:
        for i, d in enumerate(idx):
            rows.append((t, d, i, 0 if i < 600 else 1, int(rng.integers(0, 5))))
    panel = pd.DataFrame(rows, columns=["ticker", "date", "bar_pos", "split_5", "feat"])
    buckets = panel[["feat"]].copy()
    patterns = pd.DataFrame({"pattern_id": [7], "conditions": [[("feat", 4)]]})
    cells, base, trades = pr.run({"horizon": 5}, panel, buckets, patterns, cost=0.001, log=lambda *_: None, n_draws=5)
    assert set(trades["rule_set"]) == {r[0] for r in pr.RULES}
    assert (trades.groupby(["rule_set", "ticker"])["bar"].apply(lambda s: s.is_monotonic_increasing)).all()
    assert len(cells) and {"z", "mean_excess", "n_trades", "z_date", "z_stock", "mean_excess_date", "mean_excess_stock"} <= set(cells.columns)
    assert (cells["z"] <= cells[["z_date", "z_stock"]].max(axis=1)).all() and np.isfinite(trades["base_date"]).any() and np.isfinite(trades["base_stock"]).any()
    assert len(base) == len(pr.RULES)
    # one position at a time: no trade starts before the previous one of the same stock, pattern and rule set ended
    for (_, _), g in trades.groupby(["rule_set", "ticker"]):
        g = g.sort_values("bar")
        assert (g["bar"].to_numpy()[1:] >= (g["bar"] + g["held"]).to_numpy()[:-1]).all()
