import json
import pytest
from patternlab import jobs

BASE = {"index": "sp500", "data_dir": "data", "report_dir": "reports", "start_date": "1996-01-01", "use_stooq_fallback": True,
        "jump_threshold": 0.25, "pause_seconds": 0.5, "horizon": 5, "move_atr": 1, "discovery_frac": 0.7, "cost": 0.001,
        "corr_prune_threshold": 0.7, "test_all_buckets": True, "multithreading": True, "disabled_features": [],
        "start_overrides": {"JCI": "2007-07-02"}, "index_costs": {"sp500": 0.001, "sp400": 0.002, "sp600": 0.003},
        "risk_per_trade_pct": 1, "max_open_risk_pct": 5, "watchlist_stop_atr": 2, "target_r_multiple": 2,
        "fill_check_buffer": 0.1, "auto_update_enabled": True, "auto_update_time": "14:00", "network_access_enabled": True}


def h(**kw):
    return jobs._config_hash({**BASE, **kw})


@pytest.mark.parametrize("change", [
    {"data_dir": "elsewhere"}, {"report_dir": "r2"}, {"pause_seconds": 2.0}, {"multithreading": False},
    {"risk_per_trade_pct": 2}, {"max_open_risk_pct": 9}, {"watchlist_stop_atr": 3}, {"target_r_multiple": 3},
    {"fill_check_buffer": 0.5}, {"auto_update_enabled": False}, {"auto_update_time": "15:30"},
    {"network_access_enabled": False}, {"auto_update_sp400": False},
    {"index_costs": {"sp500": 0.001, "sp400": 0.009, "sp600": 0.009}},       # other indices' costs
    {"signal_z_cutoff": 9.0}, {"signal_pool_z_cutoff": 3.0},
])
def test_settings_that_cannot_change_a_discovery_do_not_trigger_the_notice(change):
    assert h(**change) == h()


@pytest.mark.parametrize("change", [
    {"start_date": "2000-01-01"}, {"use_stooq_fallback": False}, {"jump_threshold": 0.3}, {"horizon": 10},
    {"move_atr": 1.5}, {"discovery_frac": 0.6}, {"corr_prune_threshold": 0.8}, {"test_all_buckets": False},
    {"disabled_features": ["rsi14"]}, {"start_overrides": {"JCI": "2008-01-01"}}, {"z_cutoff": 5.0},
    {"index_costs": {"sp500": 0.002, "sp400": 0.002, "sp600": 0.003}},        # this index's own cost
])
def test_settings_that_can_change_a_discovery_trigger_the_notice(change):
    assert h(**change) != h()


def test_disabled_features_order_does_not_matter():
    assert h(disabled_features=["a", "b"]) == h(disabled_features=["b", "a"])


def test_raw_config_and_the_jobs_frozen_copy_agree():
    # the frozen copy may carry extra resolved keys (absolute folders) and defaults; the fingerprint ignores them
    frozen = {**BASE, "data_dir": "C:/x/data", "report_dir": "C:/x/reports"}
    assert jobs._config_hash(frozen) == jobs._config_hash(BASE)


def test_status_uses_the_narrow_hash_and_old_logs_fall_back(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr("patternlab.config.read_raw_config", lambda *a, **k: dict(BASE))
    jobs._record_discovery_completion(dict(BASE))
    assert jobs.discovery_status()["config_changed"] is False
    monkeypatch.setattr("patternlab.config.read_raw_config", lambda *a, **k: {**BASE, "risk_per_trade_pct": 3, "auto_update_time": "09:00"})
    assert jobs.discovery_status()["config_changed"] is False                  # non-discovery settings changed
    monkeypatch.setattr("patternlab.config.read_raw_config", lambda *a, **k: {**BASE, "horizon": 10})
    assert jobs.discovery_status()["config_changed"] is True
    # a log from before today (hash of everything, no version)
    log = jobs._discovery_log_path("sp500")
    log.write_text(json.dumps({"completed_at": "2026-12-01T00:00:00+00:00", "config_hash": jobs._legacy_config_hash(BASE)}))
    monkeypatch.setattr("patternlab.config.read_raw_config", lambda *a, **k: dict(BASE))
    assert jobs.discovery_status()["config_changed"] is False                  # nothing changed at all
    monkeypatch.setattr("patternlab.config.read_raw_config", lambda *a, **k: {**BASE, "risk_per_trade_pct": 3})
    assert jobs.discovery_status()["config_changed"] is True                   # cannot tell: safe side, until the next rediscovery
