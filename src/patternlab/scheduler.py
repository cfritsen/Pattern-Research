"""Daily price-update scheduler (runs inside the process that hosts the server).

Rules (owner, 2026-12-21/22):
  - one update time per day, set in Settings (default 14:00, the PC's local time), weekdays only;
  - every ticked index is queued, S&P 500 first, then 400, then 600 (the job queue runs them one at a time);
  - catch-up: if the PC was off or asleep at the scheduled time, the most recent missed slot runs once as soon as
    the program is running again (never more than one catch-up run, however many days were missed);
  - a failed run (for example no network right after boot) is retried every 15 minutes, up to 4 attempts per slot;
  - an index whose prices were already updated at or after the slot (for example by hand) is not updated again.
The update is the existing 'update_data' job (M1 incremental fetch + M2 features). The schedule state is kept in
data/scheduler_state.json and events in data/logs/scheduler.log."""
from __future__ import annotations
import json
import re
import threading
import time as _time
from datetime import datetime, timedelta, timezone
from pathlib import Path

INDEX_ORDER = ["sp500", "sp400", "sp600"]
DEFAULT_TIME = "14:00"
RETRY_MINUTES = 15
MAX_ATTEMPTS = 4
JOB = "update_data"
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def parse_time(value: str) -> tuple[int, int]:
    m = TIME_RE.match(str(value).strip())
    if not m:
        raise ValueError(f"auto_update_time={value!r} must be a time as HH:MM (24-hour), for example 14:00")
    return int(m.group(1)), int(m.group(2))


def settings(cfg: dict) -> dict:
    h, m = parse_time(cfg.get("auto_update_time", DEFAULT_TIME))
    return {"enabled": bool(cfg.get("auto_update_enabled", True)), "hour": h, "minute": m,
            "indices": [i for i in INDEX_ORDER if cfg.get(f"auto_update_{i}", True)]}


def _at(day: datetime, hour: int, minute: int) -> datetime:
    return day.replace(hour=hour, minute=minute, second=0, microsecond=0)


def latest_slot(now: datetime, hour: int, minute: int) -> datetime:
    """The most recent scheduled moment at or before `now` (a weekday at hour:minute)."""
    cand = _at(now, hour, minute)
    if cand > now:
        cand -= timedelta(days=1)
    while cand.weekday() >= 5:
        cand -= timedelta(days=1)
    return cand


def next_slot(now: datetime, hour: int, minute: int) -> datetime:
    """The next scheduled moment after `now`."""
    cand = _at(now, hour, minute)
    if cand <= now:
        cand += timedelta(days=1)
    while cand.weekday() >= 5:
        cand += timedelta(days=1)
    return cand


class Scheduler:
    """`tick(now)` does everything; the background thread only calls it every 30 seconds. Everything outside
    the clock is injected so the rules can be tested with a fake clock and a fake job queue."""

    def __init__(self, state_path: Path, load_cfg, start_job, job_status, last_update, log_path: Path | None = None):
        self.state_path = Path(state_path)
        self.log_path = Path(log_path) if log_path else None
        self._cfg = load_cfg                 # () -> raw config dict
        self._start_job = start_job          # (job_name, [indices]) -> (ok, message)
        self._job_status = job_status        # () -> {"active": bool, "results": [...]}
        self._last_update = last_update      # (index) -> aware datetime of the last price update, or None
        self._lock = threading.Lock()

    # ---- state ------------------------------------------------------------------------------------------------
    def _load(self) -> dict:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, st: dict) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(st, indent=2), encoding="utf-8")

    def _log(self, now: datetime, text: str) -> None:
        if not self.log_path:
            return
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(f"{now.isoformat(timespec='seconds')}  {text}\n")

    # ---- the rules --------------------------------------------------------------------------------------------
    def tick(self, now: datetime) -> str:
        """One pass. Returns a short word for what happened (used by tests and the log)."""
        with self._lock:
            return self._tick(now)

    def _tick(self, now: datetime) -> str:
        s = settings(self._cfg())
        if not s["enabled"] or not s["indices"]:
            return "disabled"
        slot = latest_slot(now, s["hour"], s["minute"])
        st = self._load()
        if st.get("slot") != slot.isoformat():                       # a new slot has come due
            st = {"slot": slot.isoformat(), "attempts": 0, "phase": "idle", "pending": list(s["indices"]),
                  "failed": [], "done": False}
        if st.get("done"):
            return "done"
        if st["phase"] == "queued":
            return self._check_finished(now, st)
        if st["phase"] == "waiting_retry" and now < datetime.fromisoformat(st["retry_at"]):
            return "waiting_retry"
        return self._enqueue(now, st, slot)

    def _enqueue(self, now: datetime, st: dict, slot: datetime) -> str:
        # an index that was already updated at or after the slot (by hand, say) needs nothing
        todo = []
        for idx in st["pending"]:
            last = self._last_update(idx)
            if last is not None and last >= slot:
                self._log(now, f"{idx}: already updated at {last.isoformat(timespec='seconds')}, skipped")
            else:
                todo.append(idx)
        if not todo:
            st.update(done=True, phase="idle", pending=[])
            self._save(st)
            return "done"
        st["attempts"] += 1
        st["attempt_started"] = now.astimezone(timezone.utc).isoformat()
        st["queued"] = todo
        ok, msg = self._start_job(JOB, todo)
        self._log(now, f"attempt {st['attempts']} for the {slot:%Y-%m-%d %H:%M} slot: queued {', '.join(todo)} ({msg})")
        st["phase"] = "queued"
        self._save(st)
        return "queued"

    def _check_finished(self, now: datetime, st: dict) -> str:
        status = self._job_status()
        if status.get("active"):
            return "queued"
        started = datetime.fromisoformat(st["attempt_started"])
        ok_idx, failed = [], []
        for idx in st["queued"]:
            runs = [r for r in status.get("results", []) if r["job_name"] == JOB and r["index"] == idx
                    and r.get("finished_at") and datetime.fromisoformat(r["finished_at"]) >= started]
            (ok_idx if runs and runs[-1]["status"] == "done" else failed).append(idx)
        if not failed:
            st.update(done=True, phase="idle", failed=[], pending=[])
            self._log(now, f"slot done: {', '.join(ok_idx)} updated")
            self._save(st)
            return "done"
        st["pending"], st["failed"] = failed, failed
        if st["attempts"] >= MAX_ATTEMPTS:
            st.update(done=True, phase="idle")
            self._log(now, f"gave up after {st['attempts']} attempts: {', '.join(failed)} not updated")
            self._save(st)
            return "gave_up"
        st["phase"] = "waiting_retry"
        st["retry_at"] = (now + timedelta(minutes=RETRY_MINUTES)).isoformat()
        self._log(now, f"failed: {', '.join(failed)}; retry at {st['retry_at']}")
        self._save(st)
        return "waiting_retry"

    # ---- display ----------------------------------------------------------------------------------------------
    def status(self, now: datetime) -> dict:
        s = settings(self._cfg())
        st = self._load()
        nxt = next_slot(now, s["hour"], s["minute"]) if s["enabled"] else None
        return {"enabled": s["enabled"], "time": f"{s['hour']:02d}:{s['minute']:02d}", "indices": s["indices"],
                "next_run": nxt.isoformat() if nxt else None,
                "slot": st.get("slot"), "phase": st.get("phase"), "done": st.get("done"),
                "attempts": st.get("attempts"), "failed": st.get("failed", []),
                "recent_log": self._recent_log()}

    def _recent_log(self, n: int = 8) -> list[str]:
        try:
            return self.log_path.read_text(encoding="utf-8").splitlines()[-n:] if self.log_path else []
        except OSError:
            return []


def build_default() -> Scheduler:
    """The scheduler wired to the real settings and the real job queue."""
    from patternlab import jobs
    from patternlab.config import read_raw_config
    from patternlab.paths import app_home

    def last_update(index: str):
        p = jobs._price_update_log_path(index)
        try:
            return datetime.fromisoformat(json.loads(p.read_text())["completed_at"])
        except (OSError, ValueError, KeyError):
            return None

    home = app_home() / "data"
    return Scheduler(home / "scheduler_state.json", read_raw_config, jobs.start_job, jobs.get_status, last_update,
                     home / "logs" / "scheduler.log")


_instance: Scheduler | None = None
_thread: threading.Thread | None = None


def _finished_updates(status: dict) -> tuple:
    """Identifies the finished successful update jobs; it changes exactly when a new update finishes."""
    return tuple(sorted((r["index"], r["finished_at"]) for r in status.get("results", [])
                        if r.get("job_name") == JOB and r.get("status") == "done"))


def get() -> Scheduler:
    global _instance
    if _instance is None:
        _instance = build_default()
    return _instance


def start_background(interval: float = 30.0) -> None:
    """Start the one scheduler thread (does nothing if it is already running)."""
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    sched = get()

    def loop():
        seen = _finished_updates(sched._job_status())   # only updates that finish from now on trigger the recorder
        while True:
            try:
                sched.tick(datetime.now().astimezone())
            except Exception as e:                    # never let the thread die; the log says why
                sched._log(datetime.now().astimezone(), f"scheduler error: {e!r}")
            # Watchlist recorder: once after each price update finishes, whoever started it. Not at startup (owner,
            # 2026-12-23). Never while a job is running (M2 rewrites the data it reads).
            status = sched._job_status()
            finished = _finished_updates(status)
            if not status.get("active") and finished != seen:
                seen = finished
                try:
                    from patternlab.watchlist_recorder import record_all
                    for line in record_all():
                        sched._log(datetime.now().astimezone(), line)
                except Exception as e:
                    sched._log(datetime.now().astimezone(), f"recorder error: {e!r}")
            _time.sleep(interval)

    _thread = threading.Thread(target=loop, daemon=True, name="scheduler")
    _thread.start()
