import sys
import pytest
import yaml
from patternlab import paths, stage_runner
from patternlab.config import load_config, read_raw_config, save_config

GOOD = {
    "index": "sp500", "data_dir": "data", "report_dir": "reports", "start_date": "1996-01-01",
    "use_stooq_fallback": True, "jump_threshold": 0.25, "pause_seconds": 0.5, "horizon": 5, "move_atr": 1.0,
    "discovery_frac": 0.7, "cost": 0.001, "corr_prune_threshold": 0.7, "test_all_buckets": False,
    "multithreading": False, "disabled_features": [],
}


def _freeze(monkeypatch, bundle=None):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    if bundle is not None:
        monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)


def test_development_home_is_the_project_folder(monkeypatch):
    monkeypatch.delenv(paths.HOME_ENV, raising=False)
    assert (paths.app_home() / "src" / "patternlab").is_dir()
    assert paths.resource_dir() == paths.app_home()
    assert not paths.is_frozen()


def test_frozen_home_is_programdata(monkeypatch, tmp_path):
    monkeypatch.delenv(paths.HOME_ENV, raising=False)
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path))
    _freeze(monkeypatch, tmp_path / "bundle")
    assert paths.app_home() == tmp_path / "PatternResearch"
    assert paths.resource_dir() == tmp_path / "bundle"


def test_home_env_overrides_everything(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path / "x"))
    _freeze(monkeypatch)
    assert paths.app_home() == tmp_path / "x"


def test_relative_folders_resolve_inside_home_and_absolute_stay(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path))
    assert paths.resolve_dir("data") == tmp_path / "data"
    other = tmp_path / "elsewhere"
    assert paths.resolve_dir(str(other)) == other


def test_load_config_makes_folders_absolute_but_raw_and_saved_stay_relative(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path))
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(yaml.safe_dump(GOOD), encoding="utf-8")
    cfg = load_config()                                         # default location = the app home
    assert cfg["data_dir"] == str(tmp_path / "data") and cfg["report_dir"] == str(tmp_path / "reports")
    raw = read_raw_config()
    assert raw["data_dir"] == "data"
    save_config(raw)
    assert yaml.safe_load(cfg_file.read_text())["data_dir"] == "data"


def test_ensure_home_copies_default_config_once(monkeypatch, tmp_path):
    bundle, home = tmp_path / "bundle", tmp_path / "home"
    bundle.mkdir()
    (bundle / "config.yaml").write_text("index: sp500\n")
    monkeypatch.setenv(paths.HOME_ENV, str(home))
    _freeze(monkeypatch, bundle)
    paths.ensure_home()
    assert (home / "config.yaml").read_text() == "index: sp500\n"
    (home / "config.yaml").write_text("index: sp400\n")
    paths.ensure_home()                                         # never overwrites the user's settings
    assert (home / "config.yaml").read_text() == "index: sp400\n"


def test_stage_command_development_and_frozen(monkeypatch, tmp_path):
    stage = {"id": "m2", "script": "scripts/m2_features.py"}
    cmd = stage_runner.stage_command(stage, ["--x"])
    assert cmd[0] == sys.executable and cmd[1].endswith("m2_features.py") and cmd[2:] == ["--x"]
    _freeze(monkeypatch, tmp_path)
    assert stage_runner.stage_command(stage, ["--x"]) == [sys.executable, "--run-stage", "m2", "--x"]
    # the windowed viewer starts stages through the console program next to it
    viewer = tmp_path / "PatternResearchViewer.exe"
    (tmp_path / "PatternResearch.exe").write_text("x")
    monkeypatch.setattr(sys, "executable", str(viewer))
    assert stage_runner.stage_command(stage, [])[0] == str(tmp_path / "PatternResearch.exe")


def test_every_job_stage_has_a_runner_module():
    from patternlab import jobs
    for st in jobs.STAGES:
        assert stage_runner.STAGE_MODULES[st["id"]] + ".py" == st["script"].split("/")[-1]


def test_handle_stage_request_runs_the_script_with_its_arguments(monkeypatch, tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    out = tmp_path / "out.txt"
    (scripts / "m1_fetch.py").write_text(
        "import sys\nif __name__ == '__main__':\n    open(%r, 'w').write(' '.join(sys.argv))\n" % str(out))
    monkeypatch.setattr(stage_runner, "resource_dir", lambda: tmp_path)
    monkeypatch.setattr(sys, "argv", list(sys.argv))             # run_stage rewrites argv; restore afterwards
    assert stage_runner.handle_stage_request(["prog", "--run-stage", "m1", "--incremental"]) is True
    got = out.read_text().split(" ")
    assert got[0].endswith("m1_fetch.py") and got[1:] == ["--incremental"]
    assert stage_runner.handle_stage_request(["prog"]) is False
    assert stage_runner.handle_stage_request(["prog", "--other"]) is False
    with pytest.raises(SystemExit):
        stage_runner.run_stage("m9", [])
