"""Runs one pipeline stage (M1..M6) as its own process.

Today each stage is a script started as `python scripts/mN_*.py`. A compiled program has no separate Python to
start a script with, so the program starts ITSELF with `--run-stage mN <args>` and this module runs the stage.
Both ways run the same script file's `if __name__ == "__main__":` block, so the stages behave identically."""
from __future__ import annotations
import runpy
import sys
from pathlib import Path

from patternlab.paths import is_frozen, resource_dir

STAGE_MODULES = {
    "m1": "m1_fetch",
    "m2": "m2_features",
    "m3": "m3_outcomes",
    "m4": "m4_search",
    "m5": "m5_search",
    "m6": "m6_postprocess",
}

RUN_STAGE_FLAG = "--run-stage"


def stage_command(stage: dict, extra_args: list[str]) -> list[str]:
    """The command line that runs a stage. `stage` is an entry of jobs.STAGES ({'id', 'script', ...})."""
    if is_frozen():
        # Always the console program (PatternResearch.exe), even when the windowed viewer is the one running: the
        # windowed program has no console, so a stage's output could not be captured the same way.
        console_exe = Path(sys.executable).with_name("PatternResearch.exe")
        exe = str(console_exe) if console_exe.exists() else sys.executable
        return [exe, RUN_STAGE_FLAG, stage["id"], *extra_args]
    return [sys.executable, str(resource_dir() / stage["script"]), *extra_args]


def run_stage(stage_id: str, args: list[str]) -> None:
    """Run the stage in THIS process (called by the program's entry point after `--run-stage`)."""
    if stage_id not in STAGE_MODULES:
        raise SystemExit(f"Unknown stage {stage_id!r}")
    module = STAGE_MODULES[stage_id]
    sys.argv = [f"{module}.py", *args]
    if is_frozen():
        runpy.run_module(module, run_name="__main__")          # the script is bundled as an importable module
    else:
        runpy.run_path(str(resource_dir() / "scripts" / f"{module}.py"), run_name="__main__")


def handle_stage_request(argv: list[str]) -> bool:
    """If argv is `<program> --run-stage <id> <args...>`, run that stage and return True; else return False."""
    if len(argv) >= 3 and argv[1] == RUN_STAGE_FLAG:
        run_stage(argv[2], argv[3:])
        return True
    return False
