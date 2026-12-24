"""Where the program's files live.

Two modes, chosen automatically:
  development -- running from the source folder (today's way): the app home is the project folder,
                 so config.yaml, data/ and reports/ stay exactly where they are.
  installed   -- a frozen (compiled) build: the app home is C:\\ProgramData\\PatternResearch (machine-wide, so the
                 background service and the viewer share it, and an upgrade of the program files never touches it).
Setting the environment variable PATTERNLAB_HOME overrides both (tests, side-by-side copies).

resource_dir() is where read-only program files live (the web page, the stage scripts, the default config):
the project folder in development, the bundle folder in a compiled build."""
from __future__ import annotations
import os
import shutil
import sys
from pathlib import Path

HOME_ENV = "PATTERNLAB_HOME"
APP_FOLDER = "PatternResearch"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def resource_dir() -> Path:
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent.parent.parent


def app_home() -> Path:
    env = os.environ.get(HOME_ENV)
    if env:
        return Path(env)
    if is_frozen():
        base = os.environ.get("PROGRAMDATA") or r"C:\ProgramData"
        return Path(base) / APP_FOLDER
    return Path(__file__).resolve().parent.parent.parent


def config_path() -> Path:
    return app_home() / "config.yaml"


def resolve_dir(value: str | os.PathLike) -> Path:
    """A folder setting from the config: absolute stays as it is, relative means 'inside the app home'."""
    p = Path(value)
    return p if p.is_absolute() else app_home() / p


def ensure_home() -> Path:
    """Create the app home and, on first run, put the default config.yaml in it (copied from the program's
    own files). In development this is a no-op: the home is the project folder and its config.yaml exists."""
    home = app_home()
    home.mkdir(parents=True, exist_ok=True)
    cfg = home / "config.yaml"
    default = resource_dir() / "config.yaml"
    if not cfg.exists() and default.exists() and default != cfg:
        shutil.copyfile(default, cfg)
    return home
