"""Start and stop the Pattern Research background service from the viewer (a normal, non-admin program).

This works because install-service.ps1 grants interactive users the right to start and stop THIS service only
(an access-control entry on the service). Everything here talks to Windows through sc.exe and fails quietly (returns
False/None) on other systems, when the service is not installed, or when the right was not granted."""
from __future__ import annotations
import re
import subprocess
import sys
import time

SERVICE_NAME = "PatternResearchServer"


def _sc(args: list[str], run=subprocess.run):
    if sys.platform != "win32":
        return None
    from patternlab import runtime
    if runtime.is_dev():                 # development never touches the installed app's service
        return None
    try:
        return run(["sc.exe", *args], capture_output=True, text=True, timeout=15,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        return None


def state(run=subprocess.run) -> str | None:
    """'RUNNING', 'STOPPED', 'START_PENDING', 'STOP_PENDING', ... or None if the service is not installed / unknown."""
    r = _sc(["query", SERVICE_NAME], run)
    if r is None or r.returncode != 0:
        return None
    m = re.search(r"STATE\s*:\s*\d+\s+(\w+)", r.stdout or "")
    return m.group(1) if m else None


def installed(run=subprocess.run) -> bool:
    return state(run) is not None


def start(run=subprocess.run) -> bool:
    r = _sc(["start", SERVICE_NAME], run)
    return r is not None and r.returncode in (0, 1056)          # 1056: already running


def stop(run=subprocess.run) -> bool:
    r = _sc(["stop", SERVICE_NAME], run)
    return r is not None and r.returncode in (0, 1062)          # 1062: not started


def ensure_running(server_up, run=subprocess.run, wait: float = 45.0, sleep=time.sleep, clock=time.monotonic) -> bool:
    """If the service is installed and not running, start it and wait until `server_up()` is true (or `wait` seconds
    pass). Returns True if the server is up at the end."""
    if server_up():
        return True
    st = state(run)
    if st is None:
        return False
    if st not in ("RUNNING", "START_PENDING") and not start(run):
        return False
    end = clock() + wait
    while clock() < end:
        if server_up():
            return True
        sleep(0.5)
    return server_up()
