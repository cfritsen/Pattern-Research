import pandas as pd
import pytest
from patternlab import account_filter as af, trade_log as tl


def _setup(tmp_path, price=100.0, atr_pct=0.02, tickers=("AAA",)):
    cfg = {"data_dir": str(tmp_path), "index": "sp500"}
    (tmp_path / "sp500" / "raw").mkdir(parents=True)
    (tmp_path / "sp500" / "features").mkdir(parents=True)
    for t in tickers:
        pd.DataFrame({"close": [price - 1, price]}, index=pd.to_datetime(["2026-12-10", "2026-12-11"])
                     ).to_parquet(tmp_path / "sp500" / "raw" / f"{t}.parquet")
    pd.DataFrame({"atr_pct": [atr_pct] * len(tickers)}, index=list(tickers)).to_parquet(
        tmp_path / "sp500" / "features" / "_latest_snapshot.parquet")
    return cfg, tl.connect_user(cfg)


LIM = (1.0, 5.0)


def test_shares_from_risk_budget(tmp_path):
    cfg, conn = _setup(tmp_path)                       # risk/share = 2 ATR x 2% x 100 = 4
    tl.add_ledger(conn, "2026-12-01", "deposit", 10000)   # 1% = 100 -> 25 shares, cost 2,500
    r = af.assess(conn, cfg, ["AAA"], LIM, 2.0)["stocks"]["AAA"]
    assert r["fits"] and r["shares"] == 25 and r["risk"] == pytest.approx(100) and r["stop"] == pytest.approx(96)
    assert r["limited_by"] == "per-trade limit" and r["date"] == "2026-12-11"


def test_stop_multiple_changes_size(tmp_path):
    cfg, conn = _setup(tmp_path)
    tl.add_ledger(conn, "2026-12-01", "deposit", 10000)
    assert af.assess(conn, cfg, ["AAA"], LIM, 1.0)["stocks"]["AAA"]["shares"] == 50
    assert af.assess(conn, cfg, ["AAA"], LIM, 4.0)["stocks"]["AAA"]["shares"] == 12


def test_cash_can_limit_the_size(tmp_path):
    cfg, conn = _setup(tmp_path, atr_pct=0.002)         # tiny risk per share, so cash decides
    tl.add_ledger(conn, "2026-12-01", "deposit", 1000)
    r = af.assess(conn, cfg, ["AAA"], LIM, 2.0)["stocks"]["AAA"]
    assert r["shares"] == 10 and r["limited_by"] == "cash"


def test_open_risk_room_limits_and_can_hide(tmp_path):
    cfg, conn = _setup(tmp_path)
    tl.add_ledger(conn, "2026-12-01", "deposit", 10000)
    tl.create_trade(conn, {"ticker": "Z", "side": "long", "planned_shares": 50, "pending_price": 100, "stop": 90})   # risk 500 = 5%
    r = af.assess(conn, cfg, ["AAA"], LIM, 2.0)["stocks"]["AAA"]
    assert r["fits"] is False and "open risk" in r["reason"]


def test_one_share_too_risky_for_per_trade_limit(tmp_path):
    cfg, conn = _setup(tmp_path, price=1000, atr_pct=0.05)   # risk/share 100 on a $1,000 account
    tl.add_ledger(conn, "2026-12-01", "deposit", 1000)       # 1% = $10
    r = af.assess(conn, cfg, ["AAA"], LIM, 2.0)["stocks"]["AAA"]
    assert r["fits"] is False and "per-trade limit" in r["reason"]


def test_empty_account_and_missing_data(tmp_path):
    cfg, conn = _setup(tmp_path)
    out = af.assess(conn, cfg, ["AAA", "NOPE"], LIM, 2.0)["stocks"]
    assert out["AAA"]["fits"] is False and "$0" in out["AAA"]["reason"]
    assert out["NOPE"]["fits"] is None


def test_config_default_and_validation():
    from patternlab.config import watchlist_stop_atr_for, validate_config, ConfigError
    from test_config import GOOD
    assert watchlist_stop_atr_for({}) == 2.0 and watchlist_stop_atr_for({"watchlist_stop_atr": 1.5}) == 1.5
    for bad in (0, -1, 21, "2", True):
        with pytest.raises(ConfigError, match="watchlist_stop_atr"):
            validate_config({**GOOD, "watchlist_stop_atr": bad})


def test_api_route(tmp_path, monkeypatch):
    import sys
    sys.path.insert(0, "scripts")
    import gui_server as g
    cfg, conn = _setup(tmp_path)
    conn.close()
    cfg["index"] = "sp500"
    monkeypatch.setattr(g, "load_config", lambda *a, **k: dict(cfg))
    c = g.app.test_client()
    c.post("/api/trade-log/ledger", json={"date": "2026-12-01", "kind": "deposit", "amount": 10000})
    j = c.get("/api/watchlist-account?index=sp500&tickers=AAA").get_json()
    assert j["stop_atr"] == 2.0 and j["stocks"]["AAA"]["shares"] == 25
    assert c.get("/api/watchlist-account?index=nope&tickers=AAA").status_code == 400


def test_atr_dollars_looks_across_indices(tmp_path):
    cfg, conn = _setup(tmp_path, price=100, atr_pct=0.02)
    r = af.atr_dollars(cfg, "aaa", "sp400")                     # not in sp400: falls back to sp500
    assert r["atr"] == pytest.approx(2.0) and r["close"] == 100 and r["date"] == "2026-12-11"
    assert af.atr_dollars(cfg, "NOPE", "sp500") is None


def test_target_r_default_and_validation():
    from patternlab.config import target_r_for, validate_config, ConfigError
    from test_config import GOOD
    assert target_r_for({}) == 2.0 and target_r_for({"target_r_multiple": 3}) == 3.0
    for bad in (0, -1, 21, "2", True):
        with pytest.raises(ConfigError, match="target_r_multiple"):
            validate_config({**GOOD, "target_r_multiple": bad})


def test_trade_defaults_route_and_state(tmp_path, monkeypatch):
    import sys
    sys.path.insert(0, "scripts")
    import gui_server as g
    cfg, conn = _setup(tmp_path)
    conn.close()
    monkeypatch.setattr(g, "load_config", lambda *a, **k: dict(cfg))
    c = g.app.test_client()
    assert c.get("/api/trade-defaults?ticker=AAA&index=sp500").get_json()["atr"] == pytest.approx(2.0)
    assert c.get("/api/trade-defaults?ticker=ZZZ").get_json() == {"atr": None}
    assert c.get("/api/trade-defaults").status_code == 400
    assert c.get("/api/trade-log").get_json()["defaults"] == {"stop_atr": 2.0, "target_r": 2.0}
