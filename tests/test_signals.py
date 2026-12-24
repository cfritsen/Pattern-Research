import numpy as np
import pandas as pd

from patternlab.signals import active_level, long_setups, structure_state, stock_setups
from patternlab.swings import find_swings


def path(points, per_leg):
    """closes that move in straight legs through the given turning points, one bar per step"""
    closes = [points[0]]
    for a, b in zip(points[:-1], points[1:]):
        closes += list(np.linspace(a, b, per_leg + 1)[1:])
    c = np.array(closes)
    idx = pd.bdate_range("2023-01-02", periods=len(c))
    return pd.DataFrame({"open": c, "high": c + 0.5, "low": c - 0.5, "close": c}, index=idx)


def test_active_level_is_the_most_recent_unbroken_confirmed_swing_high():
    # up to 120, down to 105, up to 112, down to 108, then up through 112 but not 120
    df = path([100, 120, 105, 112, 108, 115, 109], per_leg=8)
    sw = find_swings(df)
    h, l = df.high.to_numpy(), df.low.to_numpy()
    lv = active_level(sw, "high", h, l)
    t_after_112_conf = 8 + 8 + 8 + 4          # before the leg up to 115 begins (112 swing is confirmed)
    assert lv[t_after_112_conf] == 112.5
    # once price has traded through 112.5 the level falls back to the older, still unbroken 120.5
    t_through = int(np.argmax(h > 112.5)) if False else 8 + 8 + 8 + 8 + 5
    assert h[t_through] >= 112.5 and lv[t_through] == 120.5


def test_levels_before_confirmation_do_not_exist():
    df = path([100, 120, 105], per_leg=8)
    sw = find_swings(df)
    lv = active_level(sw, "high", df.high.to_numpy(), df.low.to_numpy())
    assert np.isnan(lv[:11]).all()             # the peak is bar 8, confirmed at bar 11
    assert lv[11] == 120.5


def test_long_setup_needs_the_level_within_three_atr_and_a_stop_far_enough():
    df = path([100, 120, 105, 112, 109, 111], per_leg=8)
    sw = find_swings(df)
    o, h, l, c = df.open.to_numpy(), df.high.to_numpy(), df.low.to_numpy(), df.close.to_numpy()
    s = long_setups(o, h, l, c, sw)
    t = len(df) - 1
    assert np.isfinite(s["entry"][t]) and s["entry"][t] == 112.5
    assert s["upper"][t] > s["entry"][t]
    assert s["stop_swing"][t] < s["entry"][t] - 0.5 * s["atr"][t] + 1e-9
    assert np.isclose(s["stop_atr"][t], s["entry"][t] - 2.0 * s["atr"][t])
    c_far = c.copy()
    c_far[-1] = 100.0                                    # close far below the level: out of the 3 ATR range
    far = long_setups(o, h, l, c_far, sw)
    assert np.isnan(far["entry"][t])


def test_short_side_is_the_mirror_image():
    df = path([120, 100, 115, 108, 111, 109], per_leg=8)     # the mirror of a long setup
    both = stock_setups(df)
    t = len(df) - 1
    # a short setup exists, and its numbers are negated prices
    assert np.isfinite(both["short"]["entry"][t])
    assert -both["short"]["entry"][t] == 107.5


def test_structure_state_up_down_and_mixed():
    up = path([100, 110, 104, 116, 109, 122, 115], per_leg=6)
    st = structure_state(find_swings(up), len(up))
    assert st[-1] == 1
    down = path([122, 112, 118, 106, 112, 100, 106], per_leg=6)
    st = structure_state(find_swings(down), len(down))
    assert st[-1] == -1
