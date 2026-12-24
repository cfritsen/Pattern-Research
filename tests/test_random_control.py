import numpy as np
import pandas as pd

from patternlab.random_control import (date_blocks, draw_same_date, draw_same_stock, sim_matched, verdict)


def _st(o, h, l, c, atr_val=1.0):
    o, h, l, c = (np.asarray(x, float) for x in (o, h, l, c))
    return {"prices_long": (o, h, l, c),
            "long": {"atr": np.full(len(c), atr_val), "trail_level": np.full(len(c), np.nan)}}


def test_matched_risk_target_is_hit_at_the_planned_r():
    # entry = next open 100, risk 2 ATR with ATR 1 -> stop 98, 2R target 104, reached on the second bar after entry
    o = [100] * 10
    h = [100, 101, 105, 105, 105, 105, 105, 105, 105, 105]
    l = [100, 99.5, 100, 100, 100, 100, 100, 100, 100, 100]
    c = [100] * 10
    r = sim_matched(_st(o, h, l, c), "long", np.array([0]), np.array([2.0]), 2.0, cost=0.0)
    assert abs(r[0] - 2.0) < 1e-9


def test_matched_risk_stop_is_minus_one_r_and_cost_is_charged():
    o = [100] * 6
    h = [100] * 6
    l = [100, 100, 97, 97, 97, 97]
    c = [100] * 6
    r = sim_matched(_st(o, h, l, c), "long", np.array([0]), np.array([2.0]), 2.0, cost=0.0)
    assert abs(r[0] + 1.0) < 1e-9
    r2 = sim_matched(_st(o, h, l, c), "long", np.array([0]), np.array([2.0]), 2.0, cost=0.002)
    assert abs(r2[0] - (-1.0 - 0.002 / 0.02)) < 1e-9          # cost 0.2% of a 2% risk is 0.1 R


def test_no_trade_without_a_next_bar_or_atr():
    st = _st([100] * 4, [100] * 4, [100] * 4, [100] * 4)
    r = sim_matched(st, "long", np.array([3, 0]), np.array([2.0, 2.0]), 2.0, cost=0.0)
    assert np.isnan(r[0])
    st["long"]["atr"][0] = np.nan
    assert np.isnan(sim_matched(st, "long", np.array([0]), np.array([2.0]), 2.0, cost=0.0)[0])


def test_same_date_draws_stay_on_the_date_and_leave_the_stock():
    dates = np.array(["2020-01-01"] * 3 + ["2020-01-02"] * 3, dtype="datetime64[ns]")
    tick_id = np.array([0, 1, 2, 0, 1, 2])
    rng = np.random.default_rng(1)
    got = draw_same_date(np.array([0, 4]), dates, tick_id, date_blocks(dates), rng, 200)
    ok0 = got[0][got[0] >= 0]
    ok1 = got[1][got[1] >= 0]
    assert set(ok0) <= {1, 2} and set(ok1) <= {3, 5}
    assert (got == -1).any()                                   # draws on the signal's own stock are dropped


def test_same_stock_draws_stay_in_the_stock_and_exclude_the_neighbourhood():
    starts = np.array([0, 50])
    lens = np.array([50, 50])
    tick_id = np.repeat([0, 1], 50)
    rng = np.random.default_rng(2)
    got = draw_same_stock(np.array([60]), starts, lens, tick_id, rng, 500, exclude=10)[0]
    ok = got[got >= 0]
    assert ok.min() >= 50 and ok.max() <= 99
    assert not np.any(np.abs(ok - 60) <= 10)


def test_verdict_needs_all_four_comparisons():
    def frame(lo_date, lo_stock):
        return pd.DataFrame(dict(side=["long"], rule_set=["atr_2R"], date_effect=[0.1], date_lo=[lo_date],
                                 stock_effect=[0.1], stock_lo=[lo_stock]))
    yes = verdict({"discovery": frame(0.01, 0.02), "confirm": frame(0.03, 0.04)})
    no = verdict({"discovery": frame(0.01, 0.02), "confirm": frame(0.03, -0.01)})
    assert bool(yes["beats_random"].iloc[0]) and not bool(no["beats_random"].iloc[0])
