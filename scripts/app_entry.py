"""The one entry point of the compiled program (and usable from source).

  <program>                       start the app (what run_app.py does)
  <program> --serve [--port N]    headless server + scheduler, no window (what the Windows service runs)
  <program> --run-stage m1 ...    run one pipeline stage in this process (the job runner starts the program
                                  this way, because a compiled program has no separate Python to run scripts with)
"""
import multiprocessing
import sys


def smoke() -> None:
    """Checks that a compiled build is complete without opening a window: the web page and default config are
    bundled, the server imports with every dependency, the stage modules import, the app home is writable."""
    from pathlib import Path
    from patternlab.paths import app_home, resource_dir, is_frozen
    from patternlab.stage_runner import STAGE_MODULES
    import importlib
    import gui_server
    problems = []
    if not (resource_dir() / "web" / "static" / "index.html").exists():
        problems.append("web/static/index.html is not bundled")
    if not (resource_dir() / "config.yaml").exists():
        problems.append("config.yaml (the default settings) is not bundled")
    for mod in STAGE_MODULES.values():
        try:
            importlib.import_module(mod)
        except Exception as e:
            problems.append(f"stage module {mod} does not import: {e!r}")
    if is_frozen():
        # the development layer and the research tools must not be in the installed program (packaging/build_excludes.txt)
        for name in ("patternlab.devmode", "patternlab.horizon_check", "patternlab.pattern_r", "patternlab.signal_stage"):
            try:
                importlib.import_module(name)
                problems.append(f"{name} is in the build but should be left out")
            except ImportError:
                pass
    client = gui_server.app.test_client()
    if client.get("/").status_code != 200:
        problems.append("the web page is not served")
    if client.get("/api/indices").status_code != 200:
        problems.append("the API does not answer")
    probe = Path(app_home()) / ".smoke_write_test"
    try:
        probe.write_text("ok")
        probe.unlink()
    except OSError as e:
        problems.append(f"the app home {app_home()} is not writable: {e}")
    print(f"frozen={is_frozen()} home={app_home()}")
    if problems:
        print("SMOKE FAILED:\n- " + "\n- ".join(problems))
        raise SystemExit(1)
    print("SMOKE OK")


def main() -> None:
    multiprocessing.freeze_support()          # must come first: lets the search's worker processes start in a compiled build
    import os
    for name in ("stdout", "stderr"):         # the windowed program has no console: give printing somewhere harmless to go
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w"))
    from patternlab.stage_runner import handle_stage_request
    if handle_stage_request(sys.argv):
        return
    from patternlab.paths import ensure_home
    viewer_only = "--smoke" not in sys.argv and "--serve" not in sys.argv
    if viewer_only:
        from serve import server_running
        if not server_running():
            ensure_home()                     # this window will host its own server, so it needs a home
        # else: only a viewer of the running server; it needs no data folder of its own
    else:
        ensure_home()
    if "--smoke" in sys.argv:
        smoke()
        return
    if "--serve" in sys.argv:
        import serve
        raise SystemExit(serve.main(sys.argv[1:]))
    import run_app
    run_app.main()


if __name__ == "__main__":
    main()
