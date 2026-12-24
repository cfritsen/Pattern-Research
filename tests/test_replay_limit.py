import numpy as np

from patternlab.replay import CLOSED, DATA_END, EXPIRED, INVALIDATED, MISSED, simulate_limit


def run(bars, entry=100.0, stop=98.0, mult=2.0, cost=0.0, cap=252, sig=0, trail=None, atr=None):
    """bars: list of (open, high, low, close) after the setup bar (bar 0 is the setup bar, closing at 105)."""
    rows = [(105.0, 106.0, 104.0, 105.0)] + list(bars)
    o, h, l, c = (np.array(x, float) for x in zip(*rows))
    r = simulate_limit(o, h, l, c, [sig], [entry], [stop], mult, trail_level=trail, trail_atr=atr, cost=cost, cap=cap)
    return {k: v[0] for k, v in r.items()}


def test_touch_fill_at_the_limit_then_the_target():
    r = run([(102, 103, 99.5, 102), (102, 104.5, 101, 104)])          # fills at 100, then 104 = 2R
    assert r["fill_k"] == 1 and r["entry_px"] == 100.0 and r["status"] == CLOSED
    assert r["exit_px"] == 104.0 and r["exit_k"] == 2
    assert np.isclose(r["r"], 2.0) and np.isclose(r["risk"], 0.02)


def test_costs_come_off_in_r():
    r = run([(102, 103, 99.5, 102), (102, 104.5, 101, 104)], cost=0.002)
    assert np.isclose(r["r"], (4.0 - 0.002 * 100.0) / 2.0)


def test_a_gap_open_below_the_limit_fills_at_the_open_and_r_uses_the_planned_risk():
    r = run([(99, 100.5, 98.5, 100), (98.5, 99, 97, 97.5)])           # fills at the open 99, stopped at 98
    assert r["entry_px"] == 99.0 and r["fill_k"] == 1 and r["exit_px"] == 98.0
    assert np.isclose(r["r"], (98.0 - 99.0) / 2.0)                    # -0.5R: the better fill makes the loss smaller


def test_a_gap_fill_can_reach_the_target_on_the_same_bar():
    r = run([(99, 104.2, 98.5, 104)])
    assert r["status"] == CLOSED and r["exit_k"] == 1 and r["exit_px"] == 104.0
    assert np.isclose(r["r"], (104.0 - 99.0) / 2.0)


def test_fill_and_stop_on_the_same_bar_is_entry_and_exit_on_that_bar():
    r = run([(101, 101.5, 97.5, 98)])
    assert r["fill_k"] == 1 and r["exit_k"] == 1 and r["entry_px"] == 100.0 and r["exit_px"] == 98.0
    assert np.isclose(r["r"], -1.0)


def test_a_bar_that_reaches_stop_and_target_counts_as_the_stop():
    r = run([(101, 105.0, 97.5, 100)])                                # opens above the limit, touches everything
    assert r["exit_px"] == 98.0 and np.isclose(r["r"], -1.0)


def test_opening_at_or_below_the_stop_kills_the_setup_with_no_trade():
    r = run([(97.0, 98.0, 96.5, 97.0)])
    assert r["status"] == INVALIDATED and r["fill_k"] == 0 and np.isnan(r["r"])


def test_target_reached_before_the_entry_ends_the_signal():
    r = run([(101, 104.5, 100.5, 104)])                               # never came down to 100
    assert r["status"] == MISSED and r["fill_k"] == 0 and np.isnan(r["r"])


def test_a_bar_that_touches_the_entry_and_the_target_without_the_stop_is_not_taken():
    r = run([(101, 104.5, 99.5, 104)])                                # order of the day unknown: not a trade
    assert r["status"] == MISSED and r["fill_k"] == 0


def test_never_filled_within_the_cap_expires():
    r = run([(102, 103, 101, 102)] * 5, cap=3)
    assert r["status"] == EXPIRED and r["fill_k"] == 0 and np.isnan(r["r"])


def test_data_end_closes_an_open_trade_at_the_last_close():
    r = run([(101, 102, 99.5, 101.5), (101.5, 102.5, 100.5, 102.0)])
    assert r["status"] == DATA_END and r["exit_px"] == 102.0


def test_trailing_stop_moves_up_with_the_confirmed_swing_low_and_never_down():
    trail = np.array([np.nan, np.nan, 101.0, 99.0, 99.0, 99.0])       # per-bar level known at that bar's close
    atr = np.full(6, 1.0)
    bars = [(101, 102, 99.5, 101.5),                                   # bar 1: fills at 100
            (102, 104, 101.5, 103.5),                                  # bar 2: trail 101.0 - 0.1 = 100.9 raises the stop
            (103, 103.5, 100.5, 101),                                  # bar 3: trail 99 would be lower, stop stays 100.9; low 100.5 stops it
            ]
    r = run(bars, mult=None, trail=trail, atr=atr)
    assert r["status"] == CLOSED and r["exit_k"] == 3 and np.isclose(r["exit_px"], 100.9)
    assert np.isclose(r["r"], (100.9 - 100.0) / 2.0)
