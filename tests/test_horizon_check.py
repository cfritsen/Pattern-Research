"""The cross-horizon check (patternlab.horizon_check): planted effects are found, flat and growing edges are told apart,
and nothing is written."""
import sqlite3
import json

import numpy as np
import pandas as pd

from patternlab import horizon_check as hc

H = (1, 5, 10, 20)


def make_panel(growth: float, n_stocks=40, n_days=700, seed=3):
    """Stocks with a pattern on every ~15th day. growth = per-bar excess drift after the signal for `days_active`."""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2018-01-01", periods=n_days)
    rows = []
    for s in range(n_stocks):
        pos = np.arange(n_days)
        sig = (pos % 15 == (s % 15))
        fwd = {h: rng.normal(0, 0.01 * np.sqrt(h), n_days) for h in H}
        for h in H:
            eff = min(h, 5) if growth == 0 else h          # growth 0: the edge stops after 5 bars; else keeps going
            fwd[h] = fwd[h] + np.where(sig, 0.002 * eff, 0.0)
        d = pd.DataFrame({"ticker": f"S{s}", "date": dates, "bar_pos": pos, "year": dates.year, "beta": 1.0, "sig": sig.astype(int)})
        for h in H:
            d[f"fwd_ret_{h}"] = fwd[h]
            d[f"split_{h}"] = np.where(pos < n_days // 2, 0, 1)
        rows.append(d)
    return pd.concat(rows, ignore_index=True)


def run_check(panel):
    buckets = pd.DataFrame({"sig": panel["sig"].to_numpy()})
    pats = pd.DataFrame({"pattern_id": [1], "conditions": [[("sig", 1)]]})
    return hc.run(panel, buckets, pats, H, n_boot=200, log=lambda *_: None)


def test_edge_that_stops_after_five_bars_is_flat_afterwards():
    cells = run_check(make_panel(growth=0))
    c = cells[(cells["split"] == "confirm") & (cells["status"] == "judged")].set_index("horizon")["mean_excess"]
    assert c[5] > 0.007 and c[20] > 0.007
    assert abs(c[20] - c[5]) < 0.004                      # no further gain
    inc = hc.increments(cells, H, "confirm").set_index("to_h")
    assert abs(inc.loc[20, "mean_change"]) < 0.004


def test_edge_that_keeps_growing_shows_growth():
    cells = run_check(make_panel(growth=1))
    c = cells[(cells["split"] == "confirm") & (cells["status"] == "judged")].set_index("horizon")["mean_excess"]
    assert c[20] > c[10] > c[5] > c[1] > 0
    assert c[20] > 3 * c[5]


def test_summary_only_compares_patterns_measured_at_every_horizon():
    cells = pd.DataFrame([
        dict(pattern_id=1, horizon=h, split="confirm", status="judged", mean_excess=0.01 * h, z=2.0, n_thinned=100)
        for h in H] + [
        dict(pattern_id=2, horizon=h, split="confirm", status="judged", mean_excess=0.5, z=9.0, n_thinned=100)
        for h in (1, 5)])                                    # pattern 2 is missing at 10 and 20: left out of the summary
    s = hc.summarize(cells, H)
    assert set(s["patterns"]) == {1}
    assert abs(s.set_index("horizon").loc[20, "excess_per_bar"] - 0.01) < 1e-9


def test_too_few_cases_are_reported_but_not_judged():
    p = make_panel(0, n_stocks=2, n_days=120)
    cells = run_check(p)
    assert (cells["status"] == "few").any() and not (cells["status"] == "judged").any()


def test_bullish_patterns_reads_read_only(tmp_path):
    db = tmp_path / "results_x.db"
    c = sqlite3.connect(db)
    c.executescript("""CREATE TABLE runs(run_id INTEGER PRIMARY KEY, n_conditions INT);
        CREATE TABLE patterns(pattern_id INTEGER PRIMARY KEY, conditions_json TEXT);
        CREATE TABLE pattern_results_pooled(run_id INT, pattern_id INT, split TEXT, view TEXT, passed INT, effect REAL);""")
    c.execute("INSERT INTO runs VALUES (1,1)")
    c.execute("INSERT INTO patterns VALUES (7, ?)", (json.dumps([{"feature": "rsi", "bucket": 0}]),))
    c.execute("INSERT INTO patterns VALUES (8, ?)", (json.dumps([{"feature": "rsi", "bucket": 4}]),))
    c.executemany("INSERT INTO pattern_results_pooled VALUES (1,?,'discovery','all',1,?)", [(7, 0.01), (8, -0.01)])
    c.commit(); c.close()
    before = db.stat().st_mtime_ns
    pats = hc.bullish_patterns(db)
    assert list(pats["pattern_id"]) == [7] and pats["conditions"][0] == [("rsi", 0)]
    assert db.stat().st_mtime_ns == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["results_x.db"]


def test_panel_loader_ignores_feature_days_that_have_no_outcomes_yet(tmp_path):
    """A price update extends the features but not the outcomes: load_panel must keep only days that have both."""
    from patternlab.search import load_panel
    base = tmp_path / "data" / "sp500"
    (base / "features").mkdir(parents=True)
    (base / "outcomes").mkdir(parents=True)
    dates = pd.bdate_range("2024-01-01", periods=30)
    f = pd.DataFrame({"x": np.arange(30.0), "tradable": True}, index=dates)
    o = pd.DataFrame({"fwd_ret_5": 0.01, "split_5": 0, "up_hit": 1.0, "down_hit": 0.0, "tradable": True}, index=dates[:25])
    f.to_parquet(base / "features" / "AAA.parquet")
    o.to_parquet(base / "outcomes" / "AAA.parquet")
    uni = pd.DataFrame({"data_ticker": ["AAA"], "date_added": [pd.NaT]})
    cfg = {"data_dir": str(tmp_path / "data"), "index": "sp500", "horizon": 5}
    panel, cols = load_panel(cfg, uni)
    assert len(panel) == 25 and panel["date"].max() == dates[24] and cols == ["x"]
