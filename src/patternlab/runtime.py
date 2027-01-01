"""Where the program listens and what runs at start: the installed values, unless the development layer is present.

The installed program uses port 5151 (viewer lock 5152), starts the scheduler and may manage its Windows service. The
development layer (`patternlab.devmode`, development only) changes those when PATTERNLAB_DEV=1 so development can run
beside the installed app. `devmode.py` is left OUT of the build (packaging/build_excludes.txt), so in the installed
program the import below fails and the answers are always the installed ones; this file is all that remains of it."""
from __future__ import annotations

INSTALLED_PORT = 5151

try:
    from patternlab import devmode as _dev          # present only in the project folder
except ImportError:
    _dev = None


def is_dev() -> bool:
    return _dev is not None and _dev.is_dev()


def server_port() -> int:
    return _dev.server_port() if is_dev() else INSTALLED_PORT


def lock_port() -> int:
    return server_port() + 1


def scheduler_allowed() -> bool:
    return _dev.scheduler_allowed() if is_dev() else True


def refuse_installed_data() -> None:
    if is_dev():
        _dev.refuse_installed_data()
