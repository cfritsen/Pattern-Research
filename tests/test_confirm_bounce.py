import numpy as np

from patternlab.zones import CONFIRM_HORIZON, confirm_bounce_setups


def base_for(m, s, top=100.0, stop_zone=95.0, stop_atr=96.0, atr=2.0):
    nan = lambda: np.full(m, np.nan)
    b = {k: nan() for k in ("entry", "stop_zone", "stop_atr", "zone_lo", "zone_hi")}
    b["entry"][s], b["stop_zone"][s], b["stop_atr"][s], b["zone_lo"][s], b["zone_hi"][s] = top, stop_zone, stop_atr, 99.0, top
    b["atr"] = np.full(m, atr)
    b["trail_level"] = nan()
    return b


def bars(rows):
    """rows: (open, high, low, close) per bar."""
    a = np.array(rows, dtype=float)
    return a[:, 0], a[:, 1], a[:, 2], a[:, 3]


FLAT = (105.0, 106.0, 104.0, 105.0)


def test_touch_then_close_above_previous_high_confirms_at_next_open():
    rows = [FLAT, FLAT,                                  # 0 setup bar s=1
            (104, 105, 99.5, 101),                       # 2: touches the zone (low <= 100), close 101 <= prev high 106
            (101, 103, 100.5, 104),                      # 3: close 104 <= prev high 105
            (104, 107, 103, 106),                        # 4: close 106 > prev high 103: CONFIRM
            (107, 108, 106, 107)]                        # 5: entry at this open
    o, h, l, c = bars(rows)
    r = confirm_bounce_setups(o, h, l, c, base_for(len(rows), 1))
    assert np.isfinite(r["entry"]).sum() == 1 and r["entry"][4] == 107.0
    assert r["stop_zone"][4] == 95.0 and r["stop_atr"][4] == 96.0


def test_no_touch_no_signal():
    rows = [FLAT] * 3 + [(106, 108, 105, 108)] * 4
    o, h, l, c = bars(rows)
    r = confirm_bounce_setups(o, h, l, c, base_for(len(rows), 1))
    assert not np.isfinite(r["entry"]).any()


def test_confirmation_must_come_within_the_horizon():
    rows = [FLAT, FLAT, (104, 105, 99.5, 101)] + [(101, 102, 100.5, 101.5)] * (CONFIRM_HORIZON) + [(102, 108, 101, 107), (108, 109, 107, 108)]
    o, h, l, c = bars(rows)
    r = confirm_bounce_setups(o, h, l, c, base_for(len(rows), 1))
    assert not np.isfinite(r["entry"]).any()           # the confirming bar (index 8) is s + 7 > s + horizon


def test_stop_hit_before_confirmation_invalidates_only_that_stop():
    rows = [FLAT, FLAT,
            (104, 105, 95.5, 99),                        # 2: touches, trades through the 96 ATR stop but not the 95 zone stop
            (99, 101, 97, 100),                          # 3: nothing
            (100, 104, 99, 103),                         # 4: close 103 > prev high 101: CONFIRM
            (104, 105, 103, 104)]
    o, h, l, c = bars(rows)
    r = confirm_bounce_setups(o, h, l, c, base_for(len(rows), 1))
    assert np.isnan(r["stop_atr"][4]) and r["stop_zone"][4] == 95.0 and r["entry"][4] == 104.0


def test_both_stops_hit_means_no_signal():
    rows = [FLAT, FLAT, (104, 105, 94.0, 99), (99, 104, 98, 103), (104, 105, 103, 104)]
    o, h, l, c = bars(rows)
    r = confirm_bounce_setups(o, h, l, c, base_for(len(rows), 1))
    assert not np.isfinite(r["entry"]).any()


def test_the_touch_bar_itself_can_confirm():
    rows = [FLAT, FLAT, (103, 107, 99.0, 106.5), (107, 108, 106, 107)]    # low 99 touches; close 106.5 > prev high 106
    o, h, l, c = bars(rows)
    r = confirm_bounce_setups(o, h, l, c, base_for(len(rows), 1))
    assert r["entry"][2] == 107.0


def test_entry_too_close_to_the_stop_is_dropped():
    rows = [FLAT, FLAT, (103, 107, 99.0, 106.5), (96.5, 97, 95.5, 96)]    # next open 96.5: 0.5 above the 96 ATR stop, need 1.0
    o, h, l, c = bars(rows)
    r = confirm_bounce_setups(o, h, l, c, base_for(len(rows), 1))
    assert np.isnan(r["stop_atr"][2]) and r["stop_zone"][2] == 95.0
