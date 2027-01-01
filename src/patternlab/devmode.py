"""Development mode: run the program from the project folder at the same time as the installed app, without conflicts.

Switched on ONLY by the environment variable PATTERNLAB_DEV=1, set in the terminal you develop in (never system-wide),
and never in the installed (frozen) program, which ignores it. In development mode:
  - the server uses port 5160 and the one-viewer lock port 5161 (installed: 5151 and 5152),
  - the server listens on this PC only (no network access, no firewall question),
  - the daily scheduler does not start (PATTERNLAB_DEV_SCHEDULER=1 turns it on),
  - the Windows service is never queried, started or stopped (service_control sees "not installed"),
  - it refuses to run on the installed app's data folder (C:\\ProgramData\\PatternResearch), so two programs never
    write to the same data.
The data folder is the project folder's own `data` (PATTERNLAB_HOME unset), the same as development always was."""
from __future__ import annotations

import os
from pathlib import Path

DEV_ENV = "PATTERNLAB_DEV"
SCHEDULER_ENV = "PATTERNLAB_DEV_SCHEDULER"
INSTALLED_PORT = 5151
DEV_PORT = 5160


def is_dev() -> bool:
    from patternlab.paths import is_frozen
    return os.environ.get(DEV_ENV) == "1" and not is_frozen()


def server_port() -> int:
    return DEV_PORT if is_dev() else INSTALLED_PORT


def lock_port() -> int:
    return server_port() + 1


def scheduler_allowed() -> bool:
    return (not is_dev()) or os.environ.get(SCHEDULER_ENV) == "1"


def installed_home() -> Path:
    from patternlab.paths import APP_FOLDER
    return Path(os.environ.get("PROGRAMDATA") or r"C:\ProgramData") / APP_FOLDER


def refuse_installed_data() -> None:
    """Exit with a message if development mode points at the installed app's data folder."""
    if not is_dev():
        return
    from patternlab.paths import app_home
    same = os.path.normcase(os.path.abspath(app_home())) == os.path.normcase(os.path.abspath(installed_home()))
    if same:
        raise SystemExit("Development mode (PATTERNLAB_DEV=1) will not run on the installed app's data folder "
                         f"({installed_home()}): two programs would write to the same data. "
                         "Clear PATTERNLAB_HOME in this terminal (Remove-Item Env:PATTERNLAB_HOME) and start again.")
