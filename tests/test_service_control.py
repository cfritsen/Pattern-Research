import sys
import types
sys.path.insert(0, "scripts")
import service_control as sc


def proc(rc, out=""):
    return types.SimpleNamespace(returncode=rc, stdout=out)


def win(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")


RUNNING = "SERVICE_NAME: PatternResearchServer\n        TYPE               : 10  WIN32_OWN_PROCESS\n        STATE              : 4  RUNNING\n"
STOPPED = RUNNING.replace("4  RUNNING", "1  STOPPED")


def test_state_parsing_and_not_installed(monkeypatch):
    win(monkeypatch)
    assert sc.state(lambda *a, **k: proc(0, RUNNING)) == "RUNNING"
    assert sc.state(lambda *a, **k: proc(0, STOPPED)) == "STOPPED"
    assert sc.state(lambda *a, **k: proc(1060, "")) is None and sc.installed(lambda *a, **k: proc(1060)) is False


def test_everything_is_quiet_off_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert sc.state() is None and sc.start() is False and sc.stop() is False


def test_start_and_stop_accept_already_in_that_state(monkeypatch):
    win(monkeypatch)
    assert sc.start(lambda *a, **k: proc(0)) and sc.start(lambda *a, **k: proc(1056))
    assert sc.stop(lambda *a, **k: proc(0)) and sc.stop(lambda *a, **k: proc(1062))
    assert not sc.start(lambda *a, **k: proc(5)) and not sc.stop(lambda *a, **k: proc(5))       # access denied


def test_ensure_running_starts_a_stopped_service_and_waits_for_the_server(monkeypatch):
    win(monkeypatch)
    calls = []
    def run(cmd, **k):
        calls.append(cmd[1])
        return proc(0, STOPPED) if cmd[1] == "query" else proc(0)
    up = {"n": 0}
    def server_up():
        up["n"] += 1
        return up["n"] > 3
    t = [0.0]
    assert sc.ensure_running(server_up, run, wait=10, sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0]) is True
    assert "start" in calls


def test_ensure_running_does_nothing_when_up_or_not_installed_or_start_denied(monkeypatch):
    win(monkeypatch)
    assert sc.ensure_running(lambda: True, lambda *a, **k: (_ for _ in ()).throw(AssertionError("no call"))) is True
    assert sc.ensure_running(lambda: False, lambda *a, **k: proc(1060)) is False
    def run(cmd, **k):
        return proc(0, STOPPED) if cmd[1] == "query" else proc(5)
    assert sc.ensure_running(lambda: False, run) is False
