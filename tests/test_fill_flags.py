import pandas as pd
import pytest
from datetime import datetime, timezone
from patternlab import trade_log as tl

BUF = 0.10


def cfg(tmp_path):
    return {"data_dir": str(tmp_path)}


def bars(tmp_path, rows, ticker="AAA"):
    d = tmp_path / "sp500" / "raw"
    d.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([{"high": h, "low": l} for _, h, l in rows], index=pd.to_datetime([r[0] for r in rows]))\
        .to_parquet(d / f"{ticker}.parquet")


def trade(**kw):
    t = {"status": "open", "side": "long", "ticker": "AAA", "index_name": "sp500", "entry_date": "2026-12-21",
         "stop": 95.0, "target": 110.0, "pending_price": None,
         "created_at": datetime(2026, 12, 21, 18, 0, tzinfo=timezone.utc).isoformat()}
    t.update(kw)
    return t


def kinds(f):
    return [(x["kind"], x["date"]) for x in f]


def test_no_flag_when_range_stays_clear_of_stop_and_target(tmp_path):
    bars(tmp_path, [("2026-12-21", 101, 99), ("2026-12-22", 103, 98)])
    assert tl.fill_flags(cfg(tmp_path), trade(), BUF) == []


def test_stop_touched_and_near_miss_within_buffer(tmp_path):
    bars(tmp_path, [("2026-12-21", 101, 99), ("2026-12-22", 100, 94.5)])
    assert kinds(tl.fill_flags(cfg(tmp_path), trade(), BUF)) == [("stop", "2026-12-22")]
    bars(tmp_path, [("2026-12-21", 101, 99), ("2026-12-22", 100, 95.09)])      # 9 cents above the stop
    assert kinds(tl.fill_flags(cfg(tmp_path), trade(), BUF)) == [("stop", "2026-12-22")]
    bars(tmp_path, [("2026-12-21", 101, 99), ("2026-12-22", 100, 95.11)])      # 11 cents above: no flag
    assert tl.fill_flags(cfg(tmp_path), trade(), BUF) == []


def test_target_for_long_and_reversed_for_short(tmp_path):
    bars(tmp_path, [("2026-12-21", 101, 99), ("2026-12-23", 109.95, 104)])
    assert kinds(tl.fill_flags(cfg(tmp_path), trade(), BUF)) == [("target", "2026-12-23")]
    bars(tmp_path, [("2026-12-21", 101, 99), ("2026-12-22", 105.2, 100)])
    short = trade(side="short", stop=105.0, target=90.0)
    assert kinds(tl.fill_flags(cfg(tmp_path), short, BUF)) == [("stop", "2026-12-22")]
    bars(tmp_path, [("2026-12-21", 101, 99), ("2026-12-22", 100, 90.05)])
    assert kinds(tl.fill_flags(cfg(tmp_path), short, BUF)) == [("target", "2026-12-22")]


def test_only_first_day_reported_and_days_before_entry_ignored(tmp_path):
    bars(tmp_path, [("2026-12-18", 120, 80), ("2026-12-22", 100, 94), ("2026-12-23", 100, 90)])
    f = tl.fill_flags(cfg(tmp_path), trade(), BUF)
    assert kinds(f) == [("stop", "2026-12-22")]


def test_entry_day_itself_counts(tmp_path):
    bars(tmp_path, [("2026-12-21", 101, 94.9)])
    assert kinds(tl.fill_flags(cfg(tmp_path), trade(), BUF)) == [("stop", "2026-12-21")]


def test_missing_stop_or_target_or_data_gives_no_flag(tmp_path):
    assert tl.fill_flags(cfg(tmp_path), trade(), BUF) == []                       # no bars stored
    bars(tmp_path, [("2026-12-22", 200, 1)])
    assert tl.fill_flags(cfg(tmp_path), trade(stop=None, target=None), BUF) == []
    assert kinds(tl.fill_flags(cfg(tmp_path), trade(stop=None), BUF)) == [("target", "2026-12-22")]


def test_pending_entry_price_reached_after_logging_only(tmp_path):
    # logged 2026-12-21 18:00 UTC; the entry price 100 was in range on the 20th (before) and again on the 23rd
    bars(tmp_path, [("2026-12-18", 101, 99), ("2026-12-22", 104, 102), ("2026-12-23", 103, 100.05)])
    t = trade(status="planned", pending_price=100.0, entry_date=None, stop=None, target=None)
    assert kinds(tl.fill_flags(cfg(tmp_path), t, BUF)) == [("entry", "2026-12-23")]
    bars(tmp_path, [("2026-12-22", 104, 100.2)])                                  # 20 cents away: not near enough
    assert tl.fill_flags(cfg(tmp_path), t, BUF) == []


def test_pending_creation_day_uses_local_date(tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    import time
    time.tzset()
    # 2026-12-22 03:00 UTC = 2026-12-21 19:00 in Los Angeles: the local logging day is the 21st
    t = trade(status="planned", pending_price=100.0, entry_date=None, stop=None, target=None,
              created_at=datetime(2026, 12, 22, 3, 0, tzinfo=timezone.utc).isoformat())
    bars(tmp_path, [("2026-12-21", 101, 99.5)])
    assert kinds(tl.fill_flags(cfg(tmp_path), t, BUF)) == [("entry", "2026-12-21")]


def test_closed_and_cancelled_trades_have_no_flags(tmp_path):
    bars(tmp_path, [("2026-12-22", 200, 1)])
    assert tl.fill_flags(cfg(tmp_path), trade(status="closed"), BUF) == []
    assert tl.fill_flags(cfg(tmp_path), trade(status="cancelled"), BUF) == []


def test_text_says_check_the_broker(tmp_path):
    bars(tmp_path, [("2026-12-22", 100, 94)])
    assert "Check your broker" in tl.fill_flags(cfg(tmp_path), trade(), BUF)[0]["text"]


def test_setting_validation_and_api_field(tmp_path):
    from patternlab.config import validate_config, ConfigError, fill_buffer_for
    from test_config import GOOD
    validate_config({**GOOD, "fill_check_buffer": 0.1})
    validate_config({**GOOD, "fill_check_buffer": 0})
    for bad in (-1, 6, "x", True):
        with pytest.raises(ConfigError, match="fill_check_buffer"):
            validate_config({**GOOD, "fill_check_buffer": bad})
    assert fill_buffer_for({}) == 0.10
