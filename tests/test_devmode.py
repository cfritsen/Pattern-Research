"""Development mode (patternlab.devmode): runs beside the installed app without sharing its ports, service or data."""
import sys

import pytest

sys.path.insert(0, "scripts")

from patternlab import devmode


def test_off_by_default_uses_the_installed_ports(monkeypatch):
    monkeypatch.delenv("PATTERNLAB_DEV", raising=False)
    assert not devmode.is_dev()
    assert (devmode.server_port(), devmode.lock_port()) == (5151, 5152)
    assert devmode.scheduler_allowed()


def test_on_uses_other_ports_and_no_scheduler(monkeypatch):
    monkeypatch.setenv("PATTERNLAB_DEV", "1")
    monkeypatch.delenv("PATTERNLAB_DEV_SCHEDULER", raising=False)
    assert devmode.is_dev()
    assert (devmode.server_port(), devmode.lock_port()) == (5160, 5161)
    assert not devmode.scheduler_allowed()
    monkeypatch.setenv("PATTERNLAB_DEV_SCHEDULER", "1")
    assert devmode.scheduler_allowed()


def test_the_installed_program_ignores_the_switch(monkeypatch):
    monkeypatch.setenv("PATTERNLAB_DEV", "1")
    monkeypatch.setattr("patternlab.paths.is_frozen", lambda: True)
    assert not devmode.is_dev()
    assert devmode.server_port() == 5151 and devmode.scheduler_allowed()


def test_dev_mode_never_touches_the_service(monkeypatch):
    import service_control
    monkeypatch.setenv("PATTERNLAB_DEV", "1")
    monkeypatch.setattr(sys, "platform", "win32")
    called = []
    run = lambda *a, **k: called.append(a) or None
    assert service_control._sc(["query", "x"], run) is None
    assert called == []
    assert service_control.installed(run) is False and service_control.start(run) is False
    assert service_control.stop(run) is False


def test_dev_mode_refuses_the_installed_data_folder(monkeypatch, tmp_path):
    inst = tmp_path / "PatternResearch"
    inst.mkdir()
    monkeypatch.setenv("PATTERNLAB_DEV", "1")
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path))
    monkeypatch.setenv("PATTERNLAB_HOME", str(inst))
    with pytest.raises(SystemExit) as e:
        devmode.refuse_installed_data()
    assert "installed app's data folder" in str(e.value)
    monkeypatch.setenv("PATTERNLAB_HOME", str(tmp_path / "other"))
    devmode.refuse_installed_data()                      # a different folder is fine


def test_dev_server_listens_on_this_pc_only_and_on_its_own_port(monkeypatch):
    monkeypatch.setenv("PATTERNLAB_DEV", "1")
    import importlib, serve
    importlib.reload(serve)
    try:
        assert serve.PORT == 5160 and serve.configured_host() == "127.0.0.1"
    finally:
        monkeypatch.delenv("PATTERNLAB_DEV")
        importlib.reload(serve)
        assert serve.PORT == 5151
