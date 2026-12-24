import json
from datetime import datetime, timedelta, timezone
import pytest
from patternlab import scheduler as sch

TZ = timezone(timedelta(hours=-8))


def dt(y, mo, d, h=0, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=TZ)


# 2026-12-21 is a Monday
def test_parse_time_and_settings():
    assert sch.parse_time("14:00") == (14, 0) and sch.parse_time("9:05") == (9, 5)
    for bad in ("25:00", "14", "14:60", "", "ab"):
        with pytest.raises(ValueError):
            sch.parse_time(bad)
    s = sch.settings({})
    assert s == {"enabled": True, "hour": 14, "minute": 0, "indices": ["sp500", "sp400", "sp600"]}
    assert sch.settings({"auto_update_sp400": False, "auto_update_time": "15:30"})["indices"] == ["sp500", "sp600"]


def test_latest_and_next_slot_skip_weekends():
    assert sch.latest_slot(dt(2026, 12, 22, 14, 0), 14, 0) == dt(2026, 12, 22, 14, 0)
    assert sch.latest_slot(dt(2026, 12, 22, 13, 59), 14, 0) == dt(2026, 12, 21, 14, 0)
    assert sch.latest_slot(dt(2026, 12, 21, 9, 0), 14, 0) == dt(2026, 12, 18, 14, 0)      # Monday morning -> Friday
    assert sch.latest_slot(dt(2026, 12, 20, 20, 0), 14, 0) == dt(2026, 12, 18, 14, 0)     # Sunday
    assert sch.next_slot(dt(2026, 12, 18, 14, 0), 14, 0) == dt(2026, 12, 21, 14, 0)       # Friday -> Monday
    assert sch.next_slot(dt(2026, 12, 21, 9, 0), 14, 0) == dt(2026, 12, 21, 14, 0)


class Fake:
    """A fake job queue: start_job records the call; finish() adds results like the real runner."""
    def __init__(self, tmp_path, cfg=None, last=None):
        self.cfg = cfg or {}
        self.calls, self.results, self.active = [], [], False
        self.last = last or {}
        self.s = sch.Scheduler(tmp_path / "state.json", lambda: self.cfg, self.start, self.status,
                               lambda i: self.last.get(i), tmp_path / "log.txt")

    def start(self, job, indices):
        self.calls.append((job, list(indices)))
        self.active = True
        return True, "started"

    def status(self):
        return {"active": self.active, "results": self.results}

    def finish(self, now, ok=True, only=None):
        for idx in self.calls[-1][1]:
            good = ok if only is None else (idx in only)
            self.results.append({"job_name": "update_data", "index": idx, "status": "done" if good else "error",
                                 "error": None, "finished_at": now.astimezone(timezone.utc).isoformat()})
        self.active = False


def test_runs_once_at_the_time_all_indices_in_order(tmp_path):
    f = Fake(tmp_path)
    assert f.s.tick(dt(2026, 12, 22, 13, 59)) == "queued"        # the Monday slot (missed) is due at once: catch-up
    f2 = Fake(tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path)
    f2.s.tick(dt(2026, 12, 22, 14, 0))
    assert f2.calls == [("update_data", ["sp500", "sp400", "sp600"])]
    f2.finish(dt(2026, 12, 22, 14, 20))
    assert f2.s.tick(dt(2026, 12, 22, 14, 21)) == "done"
    assert f2.s.tick(dt(2026, 12, 22, 18, 0)) == "done" and len(f2.calls) == 1        # not again the same day
    assert f2.s.tick(dt(2026, 12, 23, 14, 1)) == "queued" and len(f2.calls) == 2      # next day: a new slot


def test_nothing_before_the_first_slot_exists_and_weekend_has_no_new_run(tmp_path):
    f = Fake(tmp_path)
    f.s.tick(dt(2026, 12, 18, 14, 5))                     # Friday
    f.finish(dt(2026, 12, 18, 14, 30))
    assert f.s.tick(dt(2026, 12, 18, 14, 31)) == "done"
    assert f.s.tick(dt(2026, 12, 20, 14, 5)) == "done" and len(f.calls) == 1          # Sunday: same Friday slot, done
    assert f.s.tick(dt(2026, 12, 21, 13, 0)) == "done" and len(f.calls) == 1          # Monday before 14:00
    assert f.s.tick(dt(2026, 12, 21, 14, 0)) == "queued" and len(f.calls) == 2


def test_catch_up_runs_once_after_many_missed_days(tmp_path):
    f = Fake(tmp_path)
    f.s.tick(dt(2026, 12, 18, 14, 5))
    f.finish(dt(2026, 12, 18, 14, 30))
    f.s.tick(dt(2026, 12, 18, 14, 31))
    # the PC is off Monday to Wednesday; it wakes Wednesday 16:00: ONE catch-up run, not three
    assert f.s.tick(dt(2026, 12, 23, 16, 0)) == "queued" and len(f.calls) == 2
    f.finish(dt(2026, 12, 23, 16, 30))
    assert f.s.tick(dt(2026, 12, 23, 16, 31)) == "done" and len(f.calls) == 2


def test_while_running_nothing_new_is_queued(tmp_path):
    f = Fake(tmp_path)
    f.s.tick(dt(2026, 12, 22, 14, 0))
    assert f.s.tick(dt(2026, 12, 22, 14, 1)) == "queued" and len(f.calls) == 1


def test_failure_retries_only_the_failed_indices_then_gives_up(tmp_path):
    f = Fake(tmp_path)
    t = dt(2026, 12, 22, 14, 0)
    f.s.tick(t)
    f.finish(t + timedelta(minutes=2), only={"sp500"})            # 400 and 600 fail (no network)
    assert f.s.tick(t + timedelta(minutes=3)) == "waiting_retry"
    assert f.s.tick(t + timedelta(minutes=10)) == "waiting_retry" and len(f.calls) == 1
    assert f.s.tick(t + timedelta(minutes=20)) == "queued"
    assert f.calls[-1] == ("update_data", ["sp400", "sp600"])
    for k in range(3):                                            # three more failures: attempts 2, 3, 4
        now = t + timedelta(minutes=21 + 20 * k)
        f.finish(now, ok=False)
        assert f.s.tick(now + timedelta(minutes=1)) == ("waiting_retry" if k < 2 else "gave_up")
        if k < 2:
            f.s.tick(now + timedelta(minutes=17))
    assert len(f.calls) == 4
    assert f.s.tick(t + timedelta(minutes=200)) == "done"          # gave up: no more attempts this slot


def test_retry_succeeds(tmp_path):
    f = Fake(tmp_path)
    t = dt(2026, 12, 22, 14, 0)
    f.s.tick(t)
    f.finish(t + timedelta(minutes=1), ok=False)
    f.s.tick(t + timedelta(minutes=2))
    assert f.s.tick(t + timedelta(minutes=17)) == "queued"
    f.finish(t + timedelta(minutes=20))
    assert f.s.tick(t + timedelta(minutes=21)) == "done"
    assert json.loads((tmp_path / "state.json").read_text())["done"] is True


def test_an_index_already_updated_since_the_slot_is_skipped(tmp_path):
    t = dt(2026, 12, 22, 14, 0)
    f = Fake(tmp_path, last={"sp500": t + timedelta(minutes=5)})
    f.s.tick(t + timedelta(minutes=10))
    assert f.calls == [("update_data", ["sp400", "sp600"])]
    f2 = Fake(tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path,
              last={i: t + timedelta(minutes=5) for i in sch.INDEX_ORDER})
    assert f2.s.tick(t + timedelta(minutes=10)) == "done" and f2.calls == []


def test_disabled_or_no_indices_does_nothing(tmp_path):
    f = Fake(tmp_path, cfg={"auto_update_enabled": False})
    assert f.s.tick(dt(2026, 12, 22, 15, 0)) == "disabled" and f.calls == []
    g = Fake(tmp_path / "y" if (tmp_path / "y").mkdir() is None else tmp_path,
             cfg={"auto_update_sp500": False, "auto_update_sp400": False, "auto_update_sp600": False})
    assert g.s.tick(dt(2026, 12, 22, 15, 0)) == "disabled"


def test_a_restart_during_a_run_is_retried_not_lost(tmp_path):
    f = Fake(tmp_path)
    t = dt(2026, 12, 22, 14, 0)
    f.s.tick(t)
    f.active = False                       # the program restarted: the in-memory queue and results are gone
    f.results = []
    assert f.s.tick(t + timedelta(minutes=30)) == "waiting_retry"
    assert f.s.tick(t + timedelta(minutes=50)) == "queued"


def test_status_and_log(tmp_path):
    f = Fake(tmp_path)
    f.s.tick(dt(2026, 12, 22, 14, 0))
    st = f.s.status(dt(2026, 12, 22, 14, 5))
    assert st["enabled"] and st["time"] == "14:00" and st["phase"] == "queued" and st["recent_log"]
    assert st["next_run"].startswith("2026-12-23T14:00")


def test_config_validation_and_route(tmp_path, monkeypatch):
    from patternlab.config import validate_config, ConfigError
    from test_config import GOOD
    validate_config({**GOOD, "auto_update_time": "14:00", "auto_update_enabled": True})
    for k, bad in (("auto_update_time", "25:00"), ("auto_update_time", 1400), ("auto_update_sp500", "yes")):
        with pytest.raises(ConfigError, match=k):
            validate_config({**GOOD, k: bad})
    import sys
    sys.path.insert(0, "scripts")
    import gui_server as g
    f = Fake(tmp_path)
    monkeypatch.setattr(sch, "_instance", f.s)
    j = g.app.test_client().get("/api/scheduler").get_json()
    assert j["enabled"] is True and j["time"] == "14:00"


def test_finished_updates_marker_changes_only_when_an_update_finishes():
    r = lambda i, t, s="done", j="update_data": {"job_name": j, "index": i, "status": s, "finished_at": t}
    a = sch._finished_updates({"results": []})
    b = sch._finished_updates({"results": [r("sp500", "t1")]})
    assert a != b
    assert sch._finished_updates({"results": [r("sp500", "t1"), r("sp400", "t2", "error"), r("sp500", "t3", j="full_rediscovery")]}) == b
    assert sch._finished_updates({"results": [r("sp500", "t1"), r("sp500", "t4")]}) != b
