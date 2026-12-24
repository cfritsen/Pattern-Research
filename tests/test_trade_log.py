import pandas as pd
import pytest
from datetime import date
from patternlab import trade_log as tl


@pytest.fixture
def conn(tmp_path):
    cfg = {"data_dir": str(tmp_path)}
    c = tl.connect_user(cfg)
    return c


def _fund(conn, amt=10000):
    tl.add_ledger(conn, "2026-12-01", "deposit", amt)


def _pending(conn, **kw):
    f = dict(ticker="aapl", side="long", planned_shares=10, pending_price=100, stop=95, target=110)
    f.update(kw)
    return tl.create_trade(conn, f)


def test_ledger_rules(conn):
    with pytest.raises(tl.TradeLogError, match="note"):
        tl.add_ledger(conn, "2026-12-01", "adjustment", 5)
    with pytest.raises(tl.TradeLogError):
        tl.add_ledger(conn, "2026-12-01", "deposit", -5)
    with pytest.raises(tl.TradeLogError, match="date"):
        tl.add_ledger(conn, "12/01/2026", "deposit", 5)
    tl.add_ledger(conn, "2026-12-01", "adjustment", -25, "fee correction")
    assert tl.account_summary(conn)["account_value"] == -25


def test_pending_reserves_cash_at_pending_price(conn):
    _fund(conn)
    _pending(conn)
    s = tl.account_summary(conn)
    assert s["account_value"] == 10000 and s["pending_reserved"] == 1000 and s["available_cash"] == 9000


def test_pending_needs_shares_and_price(conn):
    with pytest.raises(tl.TradeLogError, match="planned shares"):
        tl.create_trade(conn, {"ticker": "A", "side": "long", "pending_price": 5})
    with pytest.raises(tl.TradeLogError, match="Pending Price"):
        tl.create_trade(conn, {"ticker": "A", "side": "long", "planned_shares": 5})
    tid = tl.create_trade(conn, {"ticker": "A", "side": "long", "planned_shares": 5, "planned_entry": 20})
    assert tl.list_trades(conn)[0]["pending_price"] == 20 and tid


def test_fill_replaces_pending_price_with_real_entry(conn):
    _fund(conn)
    t = _pending(conn)
    tl.fill_trade(conn, t, "2026-12-02", 98.5)
    s = tl.account_summary(conn)
    assert s["pending_reserved"] == 0 and s["open_cost"] == pytest.approx(985) and s["available_cash"] == pytest.approx(9015)


def test_exit_closes_trade_and_books_pnl_and_fees(conn):
    _fund(conn)
    t = _pending(conn, fees=0)
    tl.fill_trade(conn, t, "2026-12-02", 100)
    tl.update_trade(conn, t, {"fees": 2})
    tl.add_exit(conn, t, "2026-12-05", 106)
    tr = tl.list_trades(conn)[0]
    assert tr["status"] == "closed" and tr["closed_at"] == "2026-12-05"
    assert tr["realized_pnl"] == pytest.approx(58) and tr["return_pct"] == pytest.approx(0.058)
    assert tl.account_summary(conn)["account_value"] == pytest.approx(10058)


def test_partial_exits(conn):
    _fund(conn)
    t = _pending(conn)
    tl.fill_trade(conn, t, "2026-12-02", 100)
    tl.add_exit(conn, t, "2026-12-03", 110, 4)
    tr = tl.list_trades(conn)[0]
    assert tr["status"] == "open" and tr["remaining_shares"] == 6
    s = tl.account_summary(conn)
    assert s["realized_pnl"] == pytest.approx(40) and s["open_cost"] == pytest.approx(600)
    with pytest.raises(tl.TradeLogError, match="remain"):
        tl.add_exit(conn, t, "2026-12-04", 110, 7)
    tl.add_exit(conn, t, "2026-12-04", 90)
    tr = tl.list_trades(conn)[0]
    assert tr["status"] == "closed" and tr["avg_exit_price"] == pytest.approx(98) and tr["realized_pnl"] == pytest.approx(-20)


def test_short_pnl_sign(conn):
    t = _pending(conn, side="short")
    tl.fill_trade(conn, t, "2026-12-02", 100)
    tl.add_exit(conn, t, "2026-12-03", 90)
    assert tl.list_trades(conn)[0]["realized_pnl"] == pytest.approx(100)


def test_cancel_releases_cash_and_only_pending(conn):
    _fund(conn)
    t = _pending(conn)
    tl.cancel_trade(conn, t)
    assert tl.account_summary(conn)["available_cash"] == 10000
    with pytest.raises(tl.TradeLogError):
        tl.cancel_trade(conn, t)
    with pytest.raises(tl.TradeLogError):
        tl.update_trade(conn, t, {"notes": "x"})
    t2 = _pending(conn)
    tl.fill_trade(conn, t2, "2026-12-02", 100)
    with pytest.raises(tl.TradeLogError, match="pending"):
        tl.cancel_trade(conn, t2)


def test_entered_trade_created_open_and_validation(conn):
    with pytest.raises(tl.TradeLogError, match="entry date"):
        tl.create_trade(conn, {"ticker": "x", "side": "long", "entry_price": 5, "shares": 2})
    t = tl.create_trade(conn, {"ticker": "brk.b", "side": "long", "entry_price": 5, "shares": 2, "entry_date": "2026-12-01"})
    tr = tl.list_trades(conn)[0]
    assert tr["status"] == "open" and tr["ticker"] == "BRK-B" and tr["id"] == t
    with pytest.raises(tl.TradeLogError, match="before the entry"):
        tl.add_exit(conn, t, "2026-11-30", 6)
    with pytest.raises(tl.TradeLogError, match="whole"):
        tl.create_trade(conn, {"ticker": "x", "side": "long", "planned_shares": 2.5, "pending_price": 5})


def test_edit_shares_cannot_drop_below_exited(conn):
    t = _pending(conn)
    tl.fill_trade(conn, t, "2026-12-02", 100)
    tl.add_exit(conn, t, "2026-12-03", 101, 6)
    with pytest.raises(tl.TradeLogError, match="already exited"):
        tl.update_trade(conn, t, {"shares": 5})
    tl.update_trade(conn, t, {"shares": 6})
    assert tl.list_trades(conn)[0]["status"] == "closed"


def test_latest_close_prefers_given_index_and_reports_date(tmp_path):
    for idx, px in (("sp500", 10.0), ("sp400", 20.0)):
        d = tmp_path / idx / "raw"
        d.mkdir(parents=True)
        pd.DataFrame({"close": [px - 1, px]}, index=pd.to_datetime(["2026-12-10", "2026-12-11"])).to_parquet(d / "ZZ.parquet")
    cfg = {"data_dir": str(tmp_path)}
    r = tl.latest_close(cfg, "zz", "sp400")
    assert r["close"] == 20.0 and r["date"] == "2026-12-11" and r["change"] == pytest.approx(20 / 19 - 1)
    assert tl.latest_close(cfg, "ZZ")["close"] == 10.0
    assert tl.latest_close(cfg, "NOPE") is None


def test_daily_backup_made_once_and_pruned(tmp_path):
    cfg = {"data_dir": str(tmp_path)}
    tl.connect_user(cfg).close()
    assert tl.backup_if_due(cfg, date(2026, 12, 1)) is not None
    assert tl.backup_if_due(cfg, date(2026, 12, 1)) is None
    for d in range(2, 25):
        tl.backup_if_due(cfg, date(2026, 12, d))
    assert len(list((tmp_path / "backups").glob("user_data_*.db"))) == tl.BACKUP_KEEP


def test_export_csv_and_xlsx(conn):
    _fund(conn)
    t = _pending(conn)
    cols, rows = tl.export_rows(conn, "current")
    assert len(rows) == 1 and "ticker" in cols
    assert tl.to_csv(cols, rows).startswith("id,ticker")
    assert tl.to_xlsx(cols, rows)[:2] == b"PK"
    assert tl.export_rows(conn, "history")[1] == []
    assert len(tl.export_rows(conn, "ledger")[1]) == 1
    with pytest.raises(tl.TradeLogError):
        tl.export_rows(conn, "bogus")


# ---------------------------------------------------------------------------
# limits: warn, then record anyway after confirmation (owner, 2026-12-16)
# ---------------------------------------------------------------------------
LIM = (1.0, 5.0)


def _t(conn, confirm=False, **kw):
    f = dict(ticker="aapl", side="long", planned_shares=10, pending_price=100, stop=99)
    f.update(kw)
    return tl.create_trade(conn, f, LIM, confirm)


def test_inside_limits_records_without_warning(conn):
    _fund(conn)                       # 1% of 10,000 = $100 per trade
    _t(conn)                          # risk $10
    assert len(tl.list_trades(conn)) == 1


def test_per_trade_limit_warns_and_saves_nothing_until_confirmed(conn):
    _fund(conn)
    with pytest.raises(tl.LimitsExceeded) as e:
        _t(conn, planned_shares=20, stop=94)          # risk $120 = 1.2%
    assert any("per-trade limit is 1%" in w for w in e.value.warnings)
    assert tl.list_trades(conn) == []
    _t(conn, confirm=True, planned_shares=20, stop=94)
    assert len(tl.list_trades(conn)) == 1


def test_total_open_risk_counts_pending_and_open(conn):
    _fund(conn)
    for _ in range(5):
        _t(conn, planned_shares=10, stop=90)          # $100 each, exactly 1% and 5% total
    with pytest.raises(tl.LimitsExceeded) as e:
        _t(conn, planned_shares=1, stop=99)           # +$1 -> 5.01%
    assert any("Total open risk" in w for w in e.value.warnings)


def test_cost_over_cash_warns_and_confirmed_trade_makes_cash_negative(conn):
    _fund(conn, 1000)
    with pytest.raises(tl.LimitsExceeded) as e:
        _t(conn, planned_shares=20, pending_price=100, stop=99.9)     # cost 2,000 > 1,000
    assert any("more than Available Cash" in w for w in e.value.warnings)
    _t(conn, confirm=True, planned_shares=20, pending_price=100, stop=99.9)
    assert tl.account_summary(conn)["available_cash"] == pytest.approx(-1000)


def test_no_stop_and_wrong_side_stop_and_empty_account(conn):
    with pytest.raises(tl.LimitsExceeded) as e:
        _t(conn, stop=None)
    assert any("No stop" in w for w in e.value.warnings)
    _fund(conn)
    with pytest.raises(tl.LimitsExceeded) as e:
        _t(conn, stop=105)
    assert any("losing side" in w for w in e.value.warnings)


def test_zero_account_value_cannot_apply_percent_limits(conn):
    with pytest.raises(tl.LimitsExceeded) as e:
        _t(conn)
    assert any("Account Value is $0 or less" in w for w in e.value.warnings)


def test_fill_rechecks_with_real_entry_without_counting_itself_twice(conn):
    _fund(conn)
    t = _t(conn, planned_shares=10, stop=90)          # risk $100 (exactly 1%)
    tl.fill_trade(conn, t, "2026-12-02", 100, limits=LIM)      # same risk: no warning
    t2 = _t(conn, planned_shares=10, stop=90)
    with pytest.raises(tl.LimitsExceeded):
        tl.fill_trade(conn, t2, "2026-12-02", 105, limits=LIM)  # risk $150
    assert tl.list_trades(conn)[0]["status"] == "planned"
    tl.fill_trade(conn, t2, "2026-12-02", 105, limits=LIM, confirm=True)
    assert tl.account_summary(conn)["open_risk"] == pytest.approx(250)


def test_edit_warns_only_when_a_risk_field_changes(conn):
    _fund(conn)
    t = _t(conn, planned_shares=10, stop=90)
    tl.update_trade(conn, t, {"notes": "x"}, LIM)                  # no check
    with pytest.raises(tl.LimitsExceeded):
        tl.update_trade(conn, t, {"planned_shares": 30}, LIM)
    assert tl.list_trades(conn)[0]["planned_shares"] == 10
    tl.update_trade(conn, t, {"planned_shares": 30}, LIM, confirm=True)
    assert tl.list_trades(conn)[0]["planned_shares"] == 30
    with pytest.raises(tl.TradeLogError, match="Pending Price"):
        tl.update_trade(conn, t, {"pending_price": ""}, LIM, confirm=True)


def test_trailing_stop_past_entry_removes_risk_and_unstopped_trades_are_counted(conn):
    _fund(conn)
    t = _t(conn, planned_shares=10, stop=90)
    tl.fill_trade(conn, t, "2026-12-02", 100)
    assert tl.account_summary(conn)["open_risk"] == pytest.approx(100)
    tl.update_trade(conn, t, {"stop": 103})
    s = tl.account_summary(conn)
    assert s["open_risk"] == 0 and s["open_risk_pct"] == 0
    tl.create_trade(conn, {"ticker": "x", "side": "long", "planned_shares": 1, "pending_price": 5})
    assert tl.account_summary(conn)["unmeasured"] == 1


def test_short_risk_and_max_shares(conn):
    _fund(conn)
    t = _t(conn, side="short", planned_shares=10, stop=110)       # risk $100
    assert tl.account_summary(conn)["open_risk"] == pytest.approx(100)
    assert tl.max_shares(conn, LIM, 100, 95) == 20
    assert tl.max_shares(conn, LIM, 100, 105, "short") == 20
    assert tl.max_shares(conn, LIM, 100, 105) is None


def test_api_handshake_409_then_confirmed(tmp_path, monkeypatch):
    import sys
    sys.path.insert(0, "scripts")
    import gui_server as g
    cfg = {"data_dir": str(tmp_path)}
    monkeypatch.setattr(g, "load_config", lambda *a, **k: cfg)
    c = g.app.test_client()
    c.post("/api/trade-log/ledger", json={"date": "2026-12-01", "kind": "deposit", "amount": 10000})
    body = {"ticker": "AAPL", "side": "long", "planned_shares": 20, "pending_price": 100, "stop": 94}
    r = c.post("/api/trade-log/trades", json=body)
    assert r.status_code == 409 and r.get_json()["limit_warnings"]
    assert c.get("/api/trade-log").get_json()["trades"] == []
    r = c.post("/api/trade-log/trades", json={**body, "confirm_limits": True})
    assert r.status_code == 200 and len(r.get_json()["trades"]) == 1
    assert r.get_json()["limits"] == {"per_trade_pct": 1.0, "max_open_pct": 5.0}
    r = c.post("/api/trade-log/trades/1/fill", json={"entry_date": "2026-12-02", "entry_price": 100})
    assert r.status_code == 409
    assert c.post("/api/trade-log/trades", json={"ticker": "X", "side": "long"}).status_code == 400
