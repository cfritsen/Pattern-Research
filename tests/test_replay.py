import numpy as np

from patternlab.replay import simulate, CLOSED, MISSED, INVALIDATED, EXPIRED, CAPPED, DATA_END


def bars(rows):
    """rows of (open, high, low, close)"""
    a = np.array(rows, float)
    return a[:, 0], a[:, 1], a[:, 2], a[:, 3]


def run(rows, entry=100.0, upper=102.0, stop=95.0, mult=2.0, cost=0.0, cap=252, trail=None, trail_atr=None):
    o, h, l, c = bars(rows)
    return simulate(o, h, l, c, [0], [entry], [upper], [stop], mult, trail, trail_atr, cost=cost, cap=cap)


SETUP = (98, 99, 97, 98)       # bar 0: the setup bar


def test_fill_at_level_then_target():
    r = run([SETUP, (98, 101, 97.5, 100.5), (100.5, 111, 100, 110)])     # fills at 100, target 110 on bar 2
    assert r["status"][0] == CLOSED and r["entry_px"][0] == 100 and r["exit_px"][0] == 110
    assert np.isclose(r["r"][0], 2.0) and r["fill_k"][0] == 1 and r["exit_k"][0] == 2


def test_gap_through_entry_fills_at_the_open_and_risk_is_actual():
    r = run([SETUP, (101, 103, 100.5, 102), (102, 120, 101, 118)])
    assert r["entry_px"][0] == 101
    risk = (101 - 95) / 101
    assert np.isclose(r["r"][0], ((110 - 101) / 101) / risk)              # target 110 hit on bar 2


def test_gap_above_the_do_not_chase_limit_is_missed():
    r = run([SETUP, (103, 105, 102, 104), (104, 120, 103, 118)])
    assert r["status"][0] == MISSED and np.isnan(r["r"][0])


def test_stop_touched_before_entry_invalidates():
    r = run([SETUP, (97, 99, 94, 96), (96, 103, 95, 102)])
    assert r["status"][0] == INVALIDATED and np.isnan(r["r"][0])


def test_gap_down_through_stop_before_entry_invalidates():
    r = run([SETUP, (94, 99, 93, 96)])
    assert r["status"][0] == INVALIDATED


def test_same_bar_fill_and_stop_counts_as_a_loss():
    r = run([SETUP, (99, 101, 94, 96)])                                   # reaches both the entry and the stop
    assert r["status"][0] == CLOSED and r["exit_px"][0] == 95 and np.isclose(r["r"][0], -1.0)


def test_stop_and_target_in_one_bar_stop_first():
    r = run([SETUP, (98, 101, 97.5, 100.5), (100.5, 112, 94, 100)])
    assert r["exit_px"][0] == 95 and np.isclose(r["r"][0], -1.0)


def test_gap_through_stop_after_fill_exits_at_the_open_worse_than_one_r():
    r = run([SETUP, (98, 101, 97.5, 100.5), (92, 93, 90, 91)])
    assert r["exit_px"][0] == 92 and r["r"][0] < -1.0


def test_gap_over_target_exits_at_the_open():
    r = run([SETUP, (98, 101, 97.5, 100.5), (115, 118, 114, 116)])
    assert r["exit_px"][0] == 115


def test_cost_is_taken_out_in_r():
    r = run([SETUP, (98, 101, 97.5, 100.5), (100.5, 111, 100, 110)], cost=0.001)
    risk = 5 / 100
    assert np.isclose(r["r"][0], (0.10 - 0.001) / risk)


def test_unfilled_setup_expires_at_the_cap():
    rows = [SETUP] + [(98, 99, 96, 97)] * 10
    r = run(rows, cap=5)
    assert r["status"][0] == EXPIRED


def test_open_trade_is_closed_at_the_cap_and_flagged():
    rows = [SETUP, (98, 101, 97.5, 100.5)] + [(100.5, 102, 99, 101)] * 10
    r = run(rows, cap=4)
    assert r["status"][0] == CAPPED and r["exit_px"][0] == 101 and r["exit_k"][0] == 4


def test_data_ending_closes_the_trade_at_the_last_close():
    r = run([SETUP, (98, 101, 97.5, 100.5), (100.5, 102, 99, 101)], cap=50)
    assert r["status"][0] == DATA_END and r["exit_px"][0] == 101


def test_trailing_stop_follows_new_swing_lows_and_never_moves_down():
    rows = [SETUP, (98, 101, 97.5, 101), (101, 106, 100, 105), (105, 112, 104, 111), (111, 113, 106, 107),
            (107, 108, 100, 101)]
    n = len(rows)
    trail = np.full(n, np.nan)
    atr = np.full(n, 2.0)
    trail[2] = 100.0           # a swing low at 100 confirmed at the close of bar 2
    trail[3] = 104.0           # a higher one by bar 3
    trail[4] = 96.0            # (a lower candidate must not pull the stop down)
    trail[5] = 96.0
    r = run(rows, mult=None, trail=trail, trail_atr=atr)
    # stop path: 95 -> 99.8 after bar 2 -> 103.8 after bar 3; bar 5 low 100 < 103.8 -> exits at 103.8
    assert r["status"][0] == CLOSED and np.isclose(r["exit_px"][0], 103.8)


def test_many_setups_at_once_match_one_at_a_time():
    o, h, l, c = bars([SETUP, (98, 101, 97.5, 100.5), (100.5, 111, 100, 110), SETUP, (98, 99, 97, 98),
                       (98, 104, 97, 103)])
    both = simulate(o, h, l, c, [0, 3], [100.0, 100.0], [102.0, 102.0], [95.0, 95.0], 2.0)
    first = simulate(o, h, l, c, [0], [100.0], [102.0], [95.0], 2.0)
    assert both["status"][0] == first["status"][0] and np.isclose(both["r"][0], first["r"][0])


def test_short_side_runs_on_negated_prices_and_reports_the_right_r():
    # real prices: a sell-stop-limit at 100 (limit 98), stop 105, target 90 (2R)
    real = [(102, 103, 101, 102), (102, 102.5, 99.5, 99.8), (99, 99.5, 89, 90)]
    o, h, l, c = bars(real)
    r = simulate(-o, -l, -h, -c, [0], [-100.0], [-98.0], [-105.0], 2.0, cost=0.0)
    assert r["status"][0] == CLOSED and r["entry_px"][0] == -100 and r["exit_px"][0] == -90
    assert np.isclose(r["r"][0], 2.0)
    r2 = simulate(-o, -l, -h, -c, [0], [-100.0], [-98.0], [-105.0], 2.0, cost=0.001)
    assert np.isclose(r2["r"][0], (0.10 - 0.001) / 0.05)


def test_end_k_marks_when_each_setup_resolved():
    rows = [SETUP, (97, 99, 94, 96), (96, 103, 95, 102)]               # invalidated on bar 1
    assert run(rows)["end_k"][0] == 1
    rows = [SETUP, (98, 101, 97.5, 100.5), (100.5, 111, 100, 110)]      # trade closes on bar 2
    assert run(rows)["end_k"][0] == 2
    rows = [SETUP] + [(98, 99, 96, 97)] * 10                            # never fills: resolves at the cap
    assert run(rows, cap=5)["end_k"][0] == 5
