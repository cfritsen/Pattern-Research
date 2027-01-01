"""What goes into the installed program: only modules the program itself uses (packaging/build_excludes.txt)."""
import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC, SCRIPTS = ROOT / "src" / "patternlab", ROOT / "scripts"
# what the installed program starts from: its entry points, the six pipeline stages (run through stage_runner)
PRODUCTION_SCRIPTS = ["app_entry", "gui_server", "run_app", "serve", "viewer_tray", "service_control",
                      "m1_fetch", "m2_features", "m3_outcomes", "m4_search", "m5_search", "m6_postprocess"]
# runtime.py may import the development layer: it is optional there (an ImportError is handled), so it is no dependency
OPTIONAL = {("patternlab.runtime", "patternlab.devmode")}


def excluded() -> set[str]:
    lines = (ROOT / "packaging" / "build_excludes.txt").read_text(encoding="utf-8").splitlines()
    return {ln.strip() for ln in lines if ln.strip() and not ln.startswith("#")}


def imports_of(path: pathlib.Path) -> set[str]:
    out = set()
    for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(n, ast.Import):
            out.update(a.name for a in n.names)
        elif isinstance(n, ast.ImportFrom) and n.module:
            out.add(n.module)
            out.update(f"{n.module}.{a.name}" for a in n.names)
    return out


def reachable() -> set[str]:
    mods = {f"patternlab.{p.stem}": p for p in SRC.glob("*.py") if p.stem != "__init__"}
    scripts = {p.stem: p for p in SCRIPTS.glob("*.py")}
    seen: set[str] = set()
    stack = [("script", s) for s in PRODUCTION_SCRIPTS]
    while stack:
        kind, name = stack.pop()
        path = scripts.get(name) if kind == "script" else mods.get(name)
        if path is None or (kind, name) in seen:
            continue
        seen.add((kind, name))
        for imp in imports_of(path):
            if kind == "mod" and (name, imp) in OPTIONAL:
                continue
            if imp in mods:
                stack.append(("mod", imp))
            elif imp in scripts:
                stack.append(("script", imp))
            elif imp.startswith("patternlab.") and ".".join(imp.split(".")[:2]) in mods:
                stack.append(("mod", ".".join(imp.split(".")[:2])))
    return {n for k, n in seen if k == "mod"}


def test_nothing_the_program_uses_is_left_out_of_the_build():
    used = reachable() & excluded()
    assert not used, f"build_excludes.txt lists modules the installed program imports: {sorted(used)}"


def test_every_module_the_program_does_not_use_is_listed_as_excluded():
    all_mods = {f"patternlab.{p.stem}" for p in SRC.glob("*.py") if p.stem != "__init__"}
    unlisted = all_mods - reachable() - excluded()
    assert not unlisted, ("These modules are not imported by the installed program. If they are research or development "
                          f"tools add them to packaging/build_excludes.txt; if the program needs them, import them: {sorted(unlisted)}")


def test_the_exclude_list_has_no_stale_names():
    all_mods = {f"patternlab.{p.stem}" for p in SRC.glob("*.py") if p.stem != "__init__"}
    assert not (excluded() - all_mods)


def test_without_the_development_layer_the_installed_values_are_used(monkeypatch):
    from patternlab import runtime
    monkeypatch.setenv("PATTERNLAB_DEV", "1")
    monkeypatch.setattr(runtime, "_dev", None)          # what the build looks like: devmode.py is not there
    assert (runtime.server_port(), runtime.lock_port()) == (5151, 5152)
    assert runtime.scheduler_allowed() and not runtime.is_dev()
    runtime.refuse_installed_data()                     # nothing to refuse
