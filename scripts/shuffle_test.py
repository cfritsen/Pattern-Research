"""Full-pipeline shuffle test (spec Section 8).

Builds shuffled copies of one index's price data in a sandbox folder, runs
M2-M6 on them with their own settings and results database, and counts how many
patterns the pipeline "finds". The shuffled data has no real time structure, so a
sound pipeline finds (almost) nothing. Nothing real is touched: your price data,
results databases and config.yaml are only read.

  python scripts/shuffle_test.py --index sp500
  python scripts/shuffle_test.py --index sp500 --report-only     (re-read a finished run)
  python scripts/shuffle_test.py --index sp500 --tickers 60      (quick trial on a subset)
  python scripts/shuffle_test.py --index sp500 --demean          (remove each stock's drift first)
  python scripts/shuffle_test.py --index sp500 --seed 2          (a different shuffle)

It runs the same stages as a Full Rediscovery (minus the price fetch), so it takes
about as long as one. Don't run it at the same time as a job in the app.
"""
from __future__ import annotations
import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from patternlab.config import read_raw_config                      # noqa: E402
from patternlab.universe_fetch import get_index_proxy               # noqa: E402
from patternlab.shuffle_null import day_keys, shuffle_bars, shuffle_levels   # noqa: E402

STAGES = [("m2", "scripts/m2_features.py"), ("m3", "scripts/m3_outcomes.py"),
          ("m4", "scripts/m4_search.py"), ("m5", "scripts/m5_search.py"),
          ("m6", "scripts/m6_postprocess.py")]
VIX = "^VIX"


def build_sandbox(real: dict, sandbox: Path, seed: int, n_tickers: int | None, demean: bool = False) -> dict:
    index = real["index"]
    real_dir = Path(real["data_dir"])
    if sandbox.exists():
        shutil.rmtree(sandbox)
    (sandbox / "universe").mkdir(parents=True)

    snaps = sorted((real_dir / "universe").glob(f"{index}_*.csv"))
    if not snaps:
        raise SystemExit(f"No universe snapshot for {index} in {real_dir / 'universe'}.")
    uni = pd.read_csv(snaps[-1])
    if n_tickers:
        uni = uni.head(n_tickers)
    uni.to_csv(sandbox / "universe" / snaps[-1].name, index=False)

    raw_in = real_dir / index / "raw"
    raw_out = sandbox / index / "raw"
    raw_out.mkdir(parents=True)
    tickers = list(uni["data_ticker"]) + [get_index_proxy(index)]
    frames = {t: pd.read_parquet(raw_in / f"{t}.parquet") for t in dict.fromkeys(tickers)
              if (raw_in / f"{t}.parquet").exists()}
    vix = pd.read_parquet(real_dir / "market" / "raw" / f"{VIX}.parquet")
    keys = day_keys([f.index for f in frames.values()] + [vix.index], seed)
    for t, f in frames.items():
        shuffle_bars(f, keys, demean).to_parquet(raw_out / f"{t}.parquet")
    (sandbox / "market" / "raw").mkdir(parents=True)
    pd.DataFrame({"adj_close": shuffle_levels(vix["adj_close"], keys)}).to_parquet(
        sandbox / "market" / "raw" / f"{VIX}.parquet")

    manifest = json.loads((real_dir / f"manifest_{index}.json").read_text())
    manifest["shuffle_test"] = {"seed": seed, "tickers": len(frames), "demean": demean}
    (sandbox / f"manifest_{index}.json").write_text(json.dumps(manifest), encoding="utf-8")

    cfg = dict(real)
    cfg.update(data_dir=str(sandbox), report_dir=str(sandbox / "reports"), offline=True)
    cfg_path = sandbox / "config_shuffle.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    print(f"Sandbox built: {len(frames)} shuffled price files, seed {seed}" + (", drift removed" if demean else ""))
    return cfg


def run_stages(cfg_path: Path, stages=None) -> None:
    env = {**os.environ, "PATTERNLAB_CONFIG": str(cfg_path),
           "PYTHONPATH": str(ROOT / "src") + os.pathsep + os.environ.get("PYTHONPATH", "")}
    for sid, script in (stages or STAGES):
        t0 = time.time()
        print(f"  {sid} ...", flush=True)
        log = cfg_path.parent / f"shuffle_{sid}.log"
        with open(log, "w", encoding="utf-8") as f:
            rc = subprocess.run([sys.executable, str(ROOT / script)], cwd=ROOT, env=env,
                                stdout=f, stderr=subprocess.STDOUT).returncode
        if rc != 0:
            print(log.read_text(encoding="utf-8", errors="replace")[-1500:])
            raise SystemExit(f"Stage {sid} failed (log: {log})")
        print(f"  {sid} done in {time.time() - t0:.0f}s", flush=True)


def passed_counts(db_path: Path) -> dict:
    """Patterns passing at the discovery split, by number of conditions and view,
    taken from the latest run of each kind (the later two-condition run
    re-corrects the single-condition ones, so its flags are the final ones)."""
    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    out = {}
    for n in (1, 2):
        run = c.execute("SELECT MAX(run_id) FROM runs WHERE n_conditions=?", (n,)).fetchone()[0]
        if run is None:
            continue
        for view, tested, passed in c.execute(
                "SELECT r.view, COUNT(*), COALESCE(SUM(r.passed),0) FROM pattern_results_pooled r "
                "WHERE r.run_id=? AND r.split='discovery' GROUP BY r.view", (run,)):
            out[(n, view)] = (int(tested), int(passed))
    return out


def report(index: str, real_db: Path, shuffled_db: Path) -> None:
    null = passed_counts(shuffled_db)
    real = passed_counts(real_db) if real_db.exists() else {}
    print("\nPatterns passing 5% false discovery rate at the discovery split")
    print(f"{'conditions':>10} {'view':>8} {'tested':>8} {'shuffled':>9} {'real data':>10}")
    total = 0
    for key in sorted(null):
        t, p = null[key]
        total += p
        rt, rp = real.get(key, (None, None))
        print(f"{key[0]:>10} {key[1]:>8} {t:>8} {p:>9} {('-' if rp is None else rp):>10}")
    verdict = ("CLEAN: nothing found in shuffled data." if total == 0 else
               "BORDERLINE: a few found. Rerun with another --seed before concluding anything." if total <= 2 else
               "FAIL: the pipeline finds patterns in data with no time structure. Investigate before trusting results.")
    print(f"\nTotal passing in shuffled data: {total}")
    print(verdict)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--index", default=None, help="index to test (default: the one in config.yaml)")
    ap.add_argument("--seed", type=int, default=20261211)
    ap.add_argument("--tickers", type=int, default=None, help="use only the first N tickers (quick trial)")
    ap.add_argument("--demean", action="store_true",
                    help="remove each stock's long-run drift before shuffling (isolates statistical errors from the stock-selection effect)")
    ap.add_argument("--sandbox", default=None,
                    help="sandbox folder (default: <data_dir>/_shuffle_test_<index>_s<seed>[_demean])")
    ap.add_argument("--overwrite", action="store_true", help="allow replacing an existing sandbox folder")
    ap.add_argument("--report-only", action="store_true", help="skip building and running, just read the results")
    args = ap.parse_args()

    real = read_raw_config(os.environ.get("PATTERNLAB_CONFIG") or str(ROOT / "config.yaml"))
    if args.index:
        real["index"] = args.index
    tag = f"_shuffle_test_{real['index']}_s{args.seed}" + ("_demean" if args.demean else "")
    sandbox = Path(args.sandbox) if args.sandbox else Path(real["data_dir"]) / tag
    if not sandbox.is_absolute():
        sandbox = ROOT / sandbox
    real_dir = Path(real["data_dir"]) if Path(real["data_dir"]).is_absolute() else ROOT / real["data_dir"]
    real["data_dir"] = str(real_dir)
    cfg_path = sandbox / "config_shuffle.yaml"

    if not args.report_only:
        if sandbox.exists() and not args.overwrite:
            raise SystemExit(f"{sandbox} already exists. Use --overwrite to replace it, "
                             f"--report-only to re-read its results, or pick another --seed.")
        build_sandbox(real, sandbox, args.seed, args.tickers, args.demean)
        print("Running M2-M6 on the shuffled data:")
        run_stages(cfg_path)
    report(real["index"], real_dir / f"results_{real['index']}.db",
           sandbox / f"results_{real['index']}.db")


if __name__ == "__main__":
    main()
