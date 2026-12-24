import sqlite3
import pandas as pd
import pytest
from patternlab import trade_log as tl
from patternlab import watchlist_recorder as wr


def make_cfg(tmp_path):
    return {"data_dir": str(tmp_path), "index": "sp500"}


def write_raw(tmp_path, ticker, date="2026-12-22", close=100.0):
    d = tmp_path / "sp500" / "raw"
    d.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"close": [close - 1, close], "adj_close": [close - 1, close]},
                 index=pd.to_datetime(["2026-12-21", date])).to_parquet(d / f"{ticker}.parquet")


class FakeResults:
    def __init__(self, run_id=7):
        self.run_id = run_id

    def execute(self, sql, *a):
        class C:
            def __init__(s, v): s.v = v
            def fetchone(s): return (s.v,)
        return C(self.run_id)


UNI = pd.DataFrame({"data_ticker": ["AAA", "BBB"]})
M = [{"ticker": "AAA", "pattern_id": 3, "view": "all", "direction": "bullish", "market_edge": 0.4,
      "historical_return": 0.5, "return_source": "stock"},
     {"ticker": "BBB", "pattern_id": 4, "view": "flagged", "direction": "bearish", "market_edge": -0.2,
      "historical_return": -0.1, "return_source": "market"}]


def test_new_database_gets_current_version_and_tables(tmp_path):
    conn = tl.connect_user(make_cfg(tmp_path))
    assert conn.execute("PRAGMA user_version").fetchone()[0] == tl.SCHEMA_VERSION
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"ledger", "trades", "trade_exits", "watchlist_snapshots", "watchlist_snapshot_runs"} <= names


def test_old_unversioned_database_is_adopted_with_data_intact_and_copied_first(tmp_path):
    p = tmp_path / tl.DB_NAME
    c = sqlite3.connect(p)
    c.executescript(tl.SCHEMA)
    c.execute("INSERT INTO ledger (date, kind, amount, note, created_at) VALUES ('2026-12-01','deposit',1000,'x','t')")
    c.commit(); c.close()
    conn = tl.connect_user(make_cfg(tmp_path))
    assert conn.execute("SELECT amount FROM ledger").fetchone()[0] == 1000
    assert conn.execute("PRAGMA user_version").fetchone()[0] == tl.SCHEMA_VERSION
    copy = tmp_path / "backups" / f"user_data_before_v{tl.SCHEMA_VERSION}.db"
    assert copy.exists() and sqlite3.connect(copy).execute("SELECT count(*) FROM ledger").fetchone()[0] == 1


def test_reopening_changes_nothing(tmp_path):
    cfg = make_cfg(tmp_path)
    tl.connect_user(cfg).close()
    conn = tl.connect_user(cfg)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == tl.SCHEMA_VERSION


def test_database_from_a_newer_app_is_refused_untouched(tmp_path):
    p = tmp_path / tl.DB_NAME
    c = sqlite3.connect(p)
    c.executescript(tl.SCHEMA)
    c.execute(f"PRAGMA user_version = {tl.SCHEMA_VERSION + 1}")
    c.commit(); c.close()
    before = p.read_bytes()
    with pytest.raises(tl.SchemaTooNew):
        tl.connect_user(make_cfg(tmp_path))
    assert p.read_bytes() == before


def test_record_writes_rows_with_reference_close_and_run_id(tmp_path):
    cfg = make_cfg(tmp_path)
    write_raw(tmp_path, "AAA", close=123.0)
    write_raw(tmp_path, "BBB", close=45.0)
    u = tl.connect_user(cfg)
    r = wr.record_index(cfg, UNI, FakeResults(7), u, matches=M)
    assert r == {"status": "recorded", "date": "2026-12-22", "rows": 2}
    rows = u.execute("SELECT ticker, reference_close, run_id, direction FROM watchlist_snapshots ORDER BY ticker").fetchall()
    assert [tuple(x) for x in rows] == [("AAA", 123.0, 7, "bullish"), ("BBB", 45.0, 7, "bearish")]
    assert u.execute("SELECT row_count FROM watchlist_snapshot_runs").fetchone()[0] == 2


def test_second_record_for_same_date_does_nothing(tmp_path):
    cfg = make_cfg(tmp_path)
    write_raw(tmp_path, "AAA"); write_raw(tmp_path, "BBB")
    u = tl.connect_user(cfg)
    wr.record_index(cfg, UNI, FakeResults(), u, matches=M)
    assert wr.record_index(cfg, UNI, FakeResults(), u, matches=M)["status"] == "exists"
    assert u.execute("SELECT count(*) FROM watchlist_snapshots").fetchone()[0] == 2


def test_empty_watchlist_is_recorded_as_zero_rows(tmp_path):
    cfg = make_cfg(tmp_path)
    write_raw(tmp_path, "AAA"); write_raw(tmp_path, "BBB")
    u = tl.connect_user(cfg)
    assert wr.record_index(cfg, UNI, FakeResults(), u, matches=[])["rows"] == 0
    assert wr.already_recorded(u, "sp500", "2026-12-22")


def test_no_price_data_records_nothing(tmp_path):
    cfg = make_cfg(tmp_path)
    u = tl.connect_user(cfg)
    assert wr.record_index(cfg, UNI, FakeResults(), u, matches=M)["status"] == "no_data"
    assert u.execute("SELECT count(*) FROM watchlist_snapshot_runs").fetchone()[0] == 0


def test_a_new_bar_date_is_a_new_snapshot_and_old_ones_stay(tmp_path):
    cfg = make_cfg(tmp_path)
    write_raw(tmp_path, "AAA", date="2026-12-22"); write_raw(tmp_path, "BBB", date="2026-12-22")
    u = tl.connect_user(cfg)
    wr.record_index(cfg, UNI, FakeResults(), u, matches=M)
    write_raw(tmp_path, "AAA", date="2026-12-23", close=130.0); write_raw(tmp_path, "BBB", date="2026-12-23")
    assert wr.record_index(cfg, UNI, FakeResults(), u, matches=M)["date"] == "2026-12-23"
    assert u.execute("SELECT count(*) FROM watchlist_snapshots").fetchone()[0] == 4
