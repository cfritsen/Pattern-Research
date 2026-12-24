# PyInstaller spec for the Pattern Research program (folder build, not a single file: a single file unpacks
# itself on every launch and is flagged by antivirus far more often).
# Build:  pyinstaller packaging/pattern_research.spec --noconfirm        (run from the project folder; see build.ps1)
# Result: dist/PatternResearch/PatternResearch.exe
from PyInstaller.utils.hooks import collect_submodules, collect_data_files

STAGES = ["m1_fetch", "m2_features", "m3_outcomes", "m4_search", "m5_search", "m6_postprocess"]

hidden = (
    collect_submodules("patternlab")
    + STAGES + ["gui_server", "run_app"]            # scripts that are imported by name at run time
    + collect_submodules("webview")                 # desktop window backends
    + ["pyarrow", "yfinance", "lxml", "bs4"]
)
datas = [
    ("../web/static", "web/static"),
    ("../config.yaml", "."),                        # becomes the default settings on first run
] + collect_data_files("yfinance") + collect_data_files("certifi")

a = Analysis(
    ["../scripts/app_entry.py"],
    pathex=["../src", "../scripts"],
    datas=datas,
    hiddenimports=hidden,
    excludes=["tkinter", "pytest"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="PatternResearch", console=True)
coll = COLLECT(exe, a.binaries, a.datas, name="PatternResearch")
