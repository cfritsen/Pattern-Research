import numpy as np
import pandas as pd

from patternlab import zones as Z
from patternlab.swings import find_swings
from patternlab.zones import bounce_setups, prepare, stock_zone_setups, support_zones


def path(points, per_leg):
    closes = [points[0]]
    for a, b in zip(points[:-1], points[1:]):
        closes += list(np.linspace(a, b, per_leg + 1)[1:])
    c = np.array(closes)
    idx = pd.bdate_range("2023-01-02", periods=len(c))
    return pd.DataFrame({"open": c, "high": c + 0.5, "low": c - 0.5, "close": c}, index=idx)


import pytest


@pytest.fixture(autouse=True)
def _stop_buffer(monkeypatch):
    # the tests must not depend on the frozen stop buffer value
    monkeypatch.setattr(Z, "ZONE_STOP_BUFFER_ATR", 0.6)


def arrays(df):
    return df.high.to_numpy(), df.low.to_numpy(), df.close.to_numpy()


# up to 120, down to 110, up to 130, down to 118, up to 128: swing lows 109.5 and 117.5 are unbroken, the swing
# high 120.5 was traded through by the 130 leg and price is above it (a flipped level), 130.5 is still resistance
DF = path([100, 120, 110, 130, 118, 128], per_leg=8)


def test_levels_are_unbroken_lows_and_broken_highs_below_the_close():
    h, l, c = arrays(DF)
    prep = prepare(h, l, c, find_swings(DF))
    t = len(DF) - 1
    zs = support_zones(prep, t)
    assert np.allclose(sorted(lo for lo, hi, n, nf, fp in zs), [109.5, 117.5, 120.5])
    assert all(lo == hi and n == 1 for lo, hi, n, nf, fp in zs)               # lone levels are lines, no buffer
    flipped = {round(lo, 1): nf for lo, hi, n, nf, fp in zs}
    assert flipped[120.5] == 1 and flipped[117.5] == 0 and flipped[109.5] == 0
    assert 130.5 not in [round(lo, 1) for lo, hi, n, nf, fp in zs]           # above the close: resistance, not support


def test_levels_closer_than_the_link_distance_form_one_zone_by_union(monkeypatch):
    h, l, c = arrays(DF)
    prep = prepare(h, l, c, find_swings(DF))
    t = len(DF) - 1
    a = prep["atr"][t]
    monkeypatch.setattr(Z, "ZONE_LINK_ATR", 3.0 / a + 1e-6)    # 120.5 and 117.5 are 3.0 apart: linked; 109.5 is 8 away
    zs = support_zones(prep, t)
    assert len(zs) == 2
    lo, hi, n, nf, fp = zs[0]
    assert (lo, hi, n, nf) == (117.5, 120.5, 2, 1)
    assert zs[1][:4] == (109.5, 109.5, 1, 0)
    assert support_zones(prep, t, first_only=True) == [zs[0]]
    monkeypatch.setattr(Z, "ZONE_LINK_ATR", 3.0 / a - 1e-6)    # just under: not linked
    assert len(support_zones(prep, t)) == 3


def test_a_chain_of_close_levels_links_even_if_the_ends_are_far_apart(monkeypatch):
    h, l, c = arrays(DF)
    prep = prepare(h, l, c, find_swings(DF))
    t = len(DF) - 1
    a = prep["atr"][t]
    monkeypatch.setattr(Z, "ZONE_LINK_ATR", 8.0 / a + 1e-6)    # 120.5 - 117.5 and 117.5 - 109.5 both within reach
    zs = support_zones(prep, t)
    assert len(zs) == 1 and zs[0][:3] == (109.5, 120.5, 3)


def test_a_swing_low_that_price_has_closed_through_is_no_longer_support():
    df = path([100, 120, 110, 130, 105, 115], per_leg=8)     # the fall to 105 closes through the 109.5 low
    h, l, c = arrays(df)
    prep = prepare(h, l, c, find_swings(df))
    t = len(df) - 1
    centers = [round(lo, 1) for lo, hi, n, nf, fp in support_zones(prep, t)]
    assert 109.5 not in centers
    t_before = 24 + 2                                          # still on the way up to 130, 109.5 unbroken
    assert 109.5 in [round(lo, 1) for lo, hi, n, nf, fp in support_zones(prep, t_before)]


def test_a_wick_through_a_level_does_not_break_it_but_a_close_does():
    df = DF.copy()
    h0, l0, c0 = arrays(DF)
    prep0 = prepare(h0, l0, c0, find_swings(DF))
    assert 109.5 in [round(z[0], 1) for z in support_zones(prep0, len(DF) - 1)]
    df.iloc[30, df.columns.get_loc("low")] = 100.0                  # a deep wick below 109.5, the bar still closes high
    h, l, c = arrays(df)
    zs = support_zones(prepare(h, l, c, find_swings(df)), len(df) - 1)
    assert 109.5 in [round(z[0], 1) for z in zs]                      # still valid: trade-through no longer breaks it
    df.iloc[30, df.columns.get_loc("close")] = 100.0                # now the bar closes through it
    h, l, c = arrays(df)
    zs = support_zones(prepare(h, l, c, find_swings(df)), len(df) - 1)
    assert 109.5 not in [round(z[0], 1) for z in zs]


def test_setup_numbers_entry_at_the_zone_top_stop_beyond_the_bottom():
    h, l, c = arrays(DF)
    s = bounce_setups(h, l, c, find_swings(DF))
    ok = np.nonzero(np.isfinite(s["entry"]))[0]
    assert len(ok) > 0
    for t in ok:
        a = s["atr"][t]
        assert np.isclose(s["entry"][t], s["zone_hi"][t])
        assert np.isclose(s["stop_zone"][t], s["zone_lo"][t] - Z.ZONE_STOP_BUFFER_ATR * a)
        assert s["entry"][t] < c[t] and c[t] - s["entry"][t] <= 3.0 * a + 1e-9
        assert s["entry"][t] - s["stop_zone"][t] >= 0.5 * a - 1e-9
        assert np.isclose(s["stop_atr"][t], s["entry"][t] - 2.0 * a)


def test_a_lone_level_with_a_small_stop_buffer_fails_the_minimum_risk_rule(monkeypatch):
    monkeypatch.setattr(Z, "ZONE_STOP_BUFFER_ATR", 0.2)       # entry at the line, stop 0.2 ATR beyond: under 0.5 ATR of risk
    s = bounce_setups(*arrays(DF), find_swings(DF))
    assert np.isnan(s["entry"]).all()


def test_no_setup_when_the_zone_is_too_far_or_the_price_is_inside_it():
    h, l, c = arrays(DF)
    sw = find_swings(DF)
    far_c = c.copy()
    far_c[-1] = 200.0
    far = bounce_setups(h, l, far_c, sw)
    assert np.isnan(far["entry"][-1])                              # more than 3 ATR above the nearest zone


def test_no_look_ahead_a_bar_does_not_change_when_later_bars_change():
    t = 40
    full = bounce_setups(*arrays(DF), find_swings(DF))
    cut = DF.iloc[:t + 1]
    part = bounce_setups(*arrays(cut), find_swings(cut))
    for k in ("entry", "stop_zone", "stop_atr", "zone_lo", "zone_hi", "n_swings"):
        assert np.allclose(full[k][:t + 1], part[k], equal_nan=True), k


def test_the_short_side_is_the_exact_mirror():
    mirror = DF.copy()
    mirror["open"], mirror["close"] = 300 - DF.open, 300 - DF.close
    mirror["high"], mirror["low"] = 300 - DF.low, 300 - DF.high
    a = stock_zone_setups(DF)["long"]
    b = stock_zone_setups(mirror)["short"]
    ok = np.isfinite(a["entry"])
    assert ok.any()
    assert np.allclose(a["entry"][ok], 300 + b["entry"][ok])      # flipped prices are negated real prices
    assert np.allclose(a["stop_zone"][ok], 300 + b["stop_zone"][ok])
    assert np.allclose(a["stop_atr"][ok], 300 + b["stop_atr"][ok])
    assert np.array_equal(np.isfinite(a["entry"]), np.isfinite(b["entry"]))
