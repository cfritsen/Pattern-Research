import numpy as np
import pandas as pd

from patternlab.replay import BOUNCE_RULE_SETS, RULE_SETS
from patternlab.signal_stage import (DELAY_EDGES, FAMILIES, FILLED, compute_outcomes, delay_bin, pooled_test,
                                     rule_sets_of)


def walk(n=900, seed=3):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.015, n)))
    o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.004, n))
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.006, n)))
    l = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.006, n)))
    return pd.DataFrame({"open": o, "high": h, "low": l, "close": c}, index=pd.bdate_range("2019-01-02", periods=n))


def test_the_families_and_their_rule_sets():
    assert set(FAMILIES) == {"structure_break", "bounce", "confirm_bounce", "ma_break", "fib", "fib_wk"}
    assert rule_sets_of("structure_break") is RULE_SETS and rule_sets_of("bounce") is BOUNCE_RULE_SETS
    assert [r[0] for r in BOUNCE_RULE_SETS] == ["zone_1.5R", "zone_2R", "zone_3R", "atr_1.5R", "atr_2R", "atr_3R", "zone_trail"]


def test_bounce_outcomes_run_end_to_end_on_a_price_series(tmp_path):
    df = walk()
    raw = tmp_path / "idx" / "raw"
    raw.mkdir(parents=True)
    df.to_parquet(raw / "TST.parquet")
    cfg = {"data_dir": str(tmp_path), "index": "idx"}
    rows = df.index[400:]
    tick = np.array(["TST"] * len(rows), dtype=object)
    out = compute_outcomes(cfg, tick, rows.to_numpy(), cost=0.002, log=lambda *_: None, family="bounce")
    assert len(out) == 2 * len(BOUNCE_RULE_SETS)
    for (side, ri), o in out.items():
        has = o["status"] >= 0
        assert has.any(), (side, ri)                                   # setups exist on a long random series
        filled = np.isin(o["status"], FILLED)
        assert filled.any(), (side, ri)
        assert (o["fill_k"][filled] >= 1).all()
        assert np.isfinite(o["r"][filled]).all()
        assert np.isfinite(o["risk"][filled]).all() and (o["risk"][filled] > 0).all()
        assert (o["exit_k"][filled] >= o["fill_k"][filled]).all()
        assert np.isnan(o["r"][~filled]).all()


def test_the_breakout_family_still_runs_through_the_same_function(tmp_path):
    df = walk(seed=5)
    raw = tmp_path / "idx" / "raw"
    raw.mkdir(parents=True)
    df.to_parquet(raw / "TST.parquet")
    cfg = {"data_dir": str(tmp_path), "index": "idx"}
    rows = df.index[400:]
    out = compute_outcomes(cfg, np.array(["TST"] * len(rows), dtype=object), rows.to_numpy(), cost=0.002,
                           log=lambda *_: None)
    assert len(out) == 2 * len(RULE_SETS) and any(np.isin(o["status"], FILLED).any() for o in out.values())


def test_pooled_test_accepts_the_bounce_rule_names():
    d = pd.DataFrame(dict(pattern_id=[1, 1, 2], side=["long"] * 3, rule_set=["zone_2R", "zone_2R", "atr_2R"],
                          ticker=["A", "B", "A"], date=pd.to_datetime(["2020-01-02", "2020-01-03", "2020-01-02"]),
                          fill_k=[1, 2, 1], expected=[0.0] * 3, excess=[0.1, 0.3, -0.2]))
    n_bins = len(DELAY_EDGES) - 1
    reps = {("long", 1): np.zeros((5, n_bins)), ("long", 4): np.zeros((5, n_bins))}      # zone_2R and atr_2R curves
    t = pooled_test(d, reps, n_boot=50, rule_sets=BOUNCE_RULE_SETS)
    assert t["n_trades"] == 3 and np.isclose(t["effect"], (0.1 + 0.3 - 0.2) / 3)
