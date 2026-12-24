"""Signal stage: structure-break signals paired with the passed patterns, discovered on the discovery period
(as a VETO layer) and tested on the confirm period.

  python scripts/m7_signals.py --index sp500 --dry-run      discovery then confirm, compute and print, write nothing
  python scripts/m7_signals.py --index sp500                discovery then confirm, writes signal_results / signal_baseline
  python scripts/m7_signals.py --index sp500 --stage discovery   only the discovery pass (writes the veto decisions)
  python scripts/m7_signals.py --index sp500 --stage confirm     only the confirm test of what discovery carried
  python scripts/m7_signals.py --tickers 60                 quick trial on the first 60 stocks (implies --dry-run)
  python scripts/m7_signals.py --detail passed              after the run, break the passed cells down by date/year/stock

How it works. Only patterns that already passed the pattern stage are used (no widening). Each pattern x rule set
cell is first judged on the DISCOVERY period against the same signal with no pattern (fill-delay matched baseline,
adjusted z). Cells with a positive effect and an adjusted z of at least 1.0 survive. Cells with a negative effect and
an adjusted z of -2.0 or lower are carried as WARNING candidates. Everything else is vetoed and never touches the
confirm period. The CONFIRM period then tests only the survivors (BH 5%, signal_z_cutoff from config.yaml) and,
separately, the warnings (does the negative effect hold). Passing discovery is not evidence, since those patterns were
selected on that period. Only the confirm result counts.
"""
from __future__ import annotations
import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from patternlab.config import (cost_for, ensure_dirs, load_config, signal_pool_z_cutoff_for,        # noqa: E402
                               signal_z_cutoff_for)
from patternlab.db import connect                                                      # noqa: E402
from patternlab.search import build_buckets, load_panel                                # noqa: E402
from patternlab.signal_stage import (FAMILIES, FAMILY, MIN_TRADES, VETO_Z, WARN_Z, apply_pass_rule, compute_cells,   # noqa: E402
                                     discovery_carry, group_guard, pooled_report, read_passed_patterns)
from patternlab.universe_fetch import get_universe                                     # noqa: E402


def report_detail(cfg: dict, cells: pd.DataFrame, detail_rows: list, desc: dict, family: str = FAMILY) -> None:
    """For every passed cell: how concentrated is the excess R in a few dates, years or stocks. Read-only."""
    passed = cells[cells["passed"] == 1]
    if passed.empty or not detail_rows:
        print("\nDetail: no passed cells.")
        return
    allrows = pd.concat(detail_rows, ignore_index=True)
    out_dir = Path(cfg.get("report_dir", "reports"))
    out_dir.mkdir(parents=True, exist_ok=True)
    keys = set(zip(passed["pattern_id"], passed["rule_set"]))
    sel = allrows[[(p, r) in keys for p, r in zip(allrows["pattern_id"], allrows["rule_set"])]].copy()
    path = out_dir / (f"signal_detail_{cfg['index']}.csv" if family == FAMILY else f"signal_detail_{cfg['index']}_{family}.csv")
    sel.to_csv(path, index=False)
    print(f"\nDetail of the passed cells ({len(sel):,} trades, saved to {path}):")
    for (pid, rs), g in sel.groupby(["pattern_id", "rule_set"]):
        g = g.copy()
        g["date"] = pd.to_datetime(g["date"])
        n, tot = len(g), g["excess"].sum()
        by_date = g.groupby("date")["excess"].sum().sort_values(ascending=False)
        by_tkr = g.groupby("ticker")["excess"].sum().sort_values(ascending=False)
        by_month = g.groupby(g["date"].dt.to_period("M"))["excess"].agg(["sum", "size"])
        top5d = by_date.head(5)
        rest = g[~g["date"].isin(top5d.index)]
        print(f"\n  {desc.get(pid, pid)} | {rs}: {n} trades, {g['ticker'].nunique()} stocks, {g['date'].nunique()} dates, "
              f"mean excess {g['excess'].mean():+.3f} R")
        print(f"    top 5 dates carry {top5d.sum() / tot:.0%} of the total excess; without their {int(g['date'].isin(top5d.index).sum())} "
              f"trades the mean excess is {rest['excess'].mean():+.3f} R")
        print(f"    top 10 stocks carry {by_tkr.head(10).sum() / tot:.0%} of the total excess ({', '.join(by_tkr.head(5).index)})")
        yr = g.groupby(g["date"].dt.year)["excess"].agg(trades="size", mean_excess="mean").round(3)
        print("    by year:", "; ".join(f"{y}: {int(r.trades)} trades {r.mean_excess:+.3f}" for y, r in yr.iterrows()))
        pos_months = int((by_month["sum"] > 0).sum())
        print(f"    months with a positive total: {pos_months} of {len(by_month)}; busiest month {by_month['size'].idxmax()} "
              f"({int(by_month['size'].max())} trades)")


COLS = ["pattern_id", "view", "split", "carry", "family", "side", "rule_set", "status", "n_signals", "n_trades",
        "fill_rate", "mean_r", "median_r", "win_rate", "mean_days_held", "capped_share", "mean_risk", "base_mean_risk",
        "base_mean_r", "effect", "ci_low", "ci_high", "p_value", "q_value", "z", "base_se", "z_adj", "group_mean_z",
        "group_flag", "passed"]
BCOLS = ["view", "split", "family", "side", "rule_set", "n_signals", "n_trades", "fill_rate", "mean_r", "median_r",
         "win_rate", "mean_days_held"]


def _val(v):
    if isinstance(v, float) and np.isnan(v):
        return None
    return v.item() if hasattr(v, "item") else v


def write_rows(conn, cells: pd.DataFrame, baseline: pd.DataFrame, split: str) -> None:
    cells = cells.assign(view="all", split=split)
    baseline = baseline.assign(view="all", split=split)
    conn.execute("DELETE FROM signal_results WHERE split = ?", (split,))
    conn.execute("DELETE FROM signal_baseline WHERE split = ?", (split,))
    for row in cells.reindex(columns=COLS).itertuples(index=False):
        conn.execute(f"INSERT INTO signal_results ({','.join(COLS)}) VALUES ({','.join('?' * len(COLS))})",
                     tuple(_val(v) for v in row))
    for row in baseline.reindex(columns=BCOLS).itertuples(index=False):
        conn.execute(f"INSERT INTO signal_baseline ({','.join(BCOLS)}) VALUES ({','.join('?' * len(BCOLS))})",
                     tuple(_val(v) for v in row))


def print_baseline(baseline: pd.DataFrame, title: str) -> None:
    print(f"\n{title}")
    print(baseline[["side", "rule_set", "n_signals", "n_trades", "fill_rate", "mean_r", "win_rate", "mean_days_held"]]
          .round(3).to_string(index=False))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--index", default=None, help="index to run (default: the one in config.yaml)")
    ap.add_argument("--stage", choices=["both", "discovery", "confirm"], default="both")
    ap.add_argument("--detail", choices=["passed"], default=None,
                    help="after the confirm test, break the passed cells down by date, year and stock (read-only analysis)")
    ap.add_argument("--tickers", type=int, default=None)
    ap.add_argument("--family", choices=sorted(FAMILIES), default=FAMILY,
                    help="signal family: structure_break (default) or bounce (support/resistance zones, limit entry)")
    a = ap.parse_args()
    dry = a.dry_run or a.tickers is not None
    if a.family != FAMILY and not dry:
        sys.exit(f"Writing the {a.family} family to the database is not built yet (the pooled and meta tables have no "
                 f"family column). Use --dry-run.")

    cfg = load_config()
    if a.index:
        cfg["index"] = a.index
    ensure_dirs(cfg)
    uni = get_universe(cfg)
    cost = cost_for(cfg)
    z_cut = signal_z_cutoff_for(cfg)
    t0 = time.time()
    print(f"Family {a.family}. Index {cfg['index']}: cost {cost:.2%}, signal z cutoff {z_cut}, minimum trades {MIN_TRADES}, "
          f"discovery veto z {VETO_Z}, warning z -{WARN_Z}")

    db_path = Path(cfg["data_dir"]) / f"results_{cfg['index']}.db"
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) if dry else connect(cfg)
    patterns = read_passed_patterns(conn)
    print(f"Passed patterns: {len(patterns)}")
    if patterns.empty:
        sys.exit("No passed patterns, run the pattern search first.")
    desc = dict(zip(patterns["pattern_id"], patterns["description"]))

    carried = None          # DataFrame of discovery cells with their carry, kept in memory for stage both
    if a.stage == "confirm":
        try:
            carried = pd.read_sql("SELECT pattern_id, rule_set, carry FROM signal_results WHERE split = 'discovery'", conn)
        except Exception:
            carried = pd.DataFrame()
        if carried.empty:
            sys.exit("No discovery results in the database. Run --stage discovery (or both) first, "
                     "the confirm period is only tested on what discovery carried.")

    panel, feature_cols = load_panel(cfg, uni)
    if a.tickers:
        keep = panel["ticker"].drop_duplicates().head(a.tickers)
        panel = panel[panel["ticker"].isin(set(keep))].reset_index(drop=True)
    h0 = cfg["horizon"]
    is_disc = panel[f"split_{h0}"] == 0
    buckets, _ = build_buckets(panel, feature_cols, is_disc)
    print(f"Panel loaded: {len(panel):,} rows ({time.time() - t0:.0f}s)")

    # ---------------- discovery: the veto layer ----------------
    if a.stage in ("both", "discovery"):
        print("\n=== DISCOVERY period (veto layer, passing here is not evidence) ===")
        dcells, dbase = compute_cells(cfg, panel, buckets, patterns, cost, split=0, family=a.family)
        dcells["carry"] = discovery_carry(dcells)
        n = dcells["carry"].value_counts()
        print(f"\nCells: {len(dcells)} | survivors {int(n.get('survivor', 0))} | warnings {int(n.get('warning', 0))} "
              f"| vetoed {int(n.get('vetoed', 0))} | too few to judge {int(n.get('too_few', 0))}")
        print_baseline(dbase, "Baseline (the signal with no pattern), discovery period:")
        g = dcells.groupby("rule_set")["carry"].value_counts().unstack(fill_value=0)
        print("\nBy rule set:")
        print(g.to_string())
        pats_by_carry = dcells[dcells["carry"] == "survivor"]["pattern_id"].nunique()
        print(f"\nPatterns with at least one surviving cell: {pats_by_carry} of {len(patterns)}")
        carried = dcells[["pattern_id", "rule_set", "carry"]]
        if not dry:
            write_rows(conn, dcells, dbase, "discovery")
            conn.commit()
            print("Discovery rows written.")

    # ---------------- confirm: only what discovery carried ----------------
    if a.stage in ("both", "confirm"):
        keep_rows = carried[carried["carry"].isin(["survivor", "warning"])]
        only = set(zip(keep_rows["pattern_id"].astype(int), keep_rows["rule_set"]))
        carry_map = {(int(p), r): c for p, r, c in zip(keep_rows["pattern_id"], keep_rows["rule_set"], keep_rows["carry"])}
        print(f"\n=== CONFIRM period (the test): {len(only)} carried cells "
              f"({int((keep_rows['carry'] == 'survivor').sum())} survivors, {int((keep_rows['carry'] == 'warning').sum())} warnings) ===")
        detail_rows: list = []
        extras: dict = {}
        cells, baseline = compute_cells(cfg, panel, buckets, patterns, cost, split=1, only=only, detail_out=detail_rows,
                                        extras=extras, family=a.family)
        cells["carry"] = [carry_map.get((int(p), r)) for p, r in zip(cells["pattern_id"], cells["rule_set"])]
        group_guard(cells, extra="carry")
        apply_pass_rule(cells, cells["carry"] == "survivor", z_cut, tail=1)
        apply_pass_rule(cells, cells["carry"] == "warning", z_cut, tail=-1)
        judged = cells[cells["status"] == "judged"]
        surv = cells[cells["carry"] == "survivor"]
        warn = cells[cells["carry"] == "warning"]
        print(f"\nSurvivor cells: {len(surv)} | judged {int((surv['status'] == 'judged').sum())} | "
              f"too few to judge {int((surv['status'] == 'too_few').sum())} | PASSED {int(surv['passed'].sum())}")
        print(f"Warning cells:  {len(warn)} | judged {int((warn['status'] == 'judged').sum())} | "
              f"too few to judge {int((warn['status'] == 'too_few').sum())} | CONFIRMED {int(warn['passed'].sum())}")
        print_baseline(baseline, "Baseline (the signal with no pattern), confirm period:")
        if len(surv[surv["status"] == "judged"]):
            sj = surv[surv["status"] == "judged"]
            gtab = sj.groupby(["side", "rule_set"]).agg(judged=("passed", "size"), passed=("passed", "sum"),
                                                        group_mean_z=("group_mean_z", "first"), flag=("group_flag", "first"))
            gtab["flag"] = gtab["flag"].map({1: "SHARED-OFFSET SUSPECT", 0: ""})
            print("\nSurvivors by side and rule set (a group whose cells average an adjusted z of 1.0 or more is flagged):")
            print(gtab.round(2).to_string())
        for label, frame in (("Passed survivor cells by effect (R over the baseline)", surv),
                             ("Confirmed warnings by effect (R below the baseline)", warn)):
            top = frame[frame["passed"] == 1].sort_values("effect", ascending=(label.startswith("Confirmed")))
            if len(top):
                top = top.assign(description=top["pattern_id"].map(desc)).head(15)
                print(f"\n{label}:")
                with pd.option_context("display.width", 200, "display.max_colwidth", 70):
                    print(top[["description", "side", "rule_set", "n_trades", "mean_r", "base_mean_r", "effect", "z_adj",
                               "group_flag"]].round(3).to_string(index=False))
        # ---- pooled tests: one number per set of cells (survivors, warnings), trades counted once ----
        pool_cut = signal_pool_z_cutoff_for(cfg)
        detail_all = pd.concat(detail_rows, ignore_index=True) if detail_rows else pd.DataFrame()
        pooled = pooled_report(detail_all, carry_map, extras.get("base_reps", {}), FAMILIES[a.family])
        print("\n=== POOLED tests (all carried cells of one kind, each trade counted once, date-clustered, "
              "adjusted z) ===")
        if pooled.empty:
            print("No trades to pool.")
        else:
            head = pooled[pooled["side"] == "all"]
            print(head[["pool", "n_cells", "n_patterns", "n_trades", "n_dates", "effect", "se", "base_se", "z_adj"]]
                  .round(3).to_string(index=False))
            if pool_cut is None:
                print("No pooled z cutoff is set (signal_pool_z_cutoff in config.yaml), so no verdict is given. "
                      "It is set from the pooled shuffle null.")
            else:
                for _, r in head.iterrows():
                    ok = r["z_adj"] >= pool_cut if r["carry"] == "survivor" else r["z_adj"] <= -pool_cut
                    print(f"  {r['pool']}: z_adj {r['z_adj']:+.2f} against cutoff {pool_cut}: "
                          f"{'CARRIES FORWARD' if ok else 'not detected'}")
            by = pooled[pooled["side"] != "all"]
            if len(by):
                print("\nBy side and rule set (descriptive only, overlapping with the totals):")
                print(by[["pool", "n_cells", "n_trades", "effect", "z_adj"]].round(3).to_string(index=False))
        if a.detail:
            report_detail(cfg, surv, [d for d in detail_rows], desc, a.family)
        if not dry:
            write_rows(conn, cells, baseline, "confirm")
            conn.execute("DELETE FROM signal_pooled")
            for r in pooled.itertuples(index=False):
                cols = ["pool", "carry", "side", "rule_set", "n_cells", "n_patterns", "n_trades", "n_dates", "effect", "se", "base_se", "z_adj"]
                conn.execute(f"INSERT INTO signal_pooled ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                             tuple(_val(getattr(r, c)) for c in cols))
            meta = {"created_at": datetime.now(timezone.utc).isoformat(), "cost": cost, "z_cutoff": z_cut,
                    "min_trades": MIN_TRADES, "family": a.family, "patterns": len(patterns), "veto_z": VETO_Z,
                    "warn_z": WARN_Z, "survivor_cells": len(surv), "survivors_passed": int(surv["passed"].sum()),
                    "warnings_confirmed": int(warn["passed"].sum())}
            for k, v in meta.items():
                conn.execute("INSERT OR REPLACE INTO signal_meta (key, value) VALUES (?, ?)", (k, str(v)))
            conn.commit()
            print("\nConfirm rows written.")

    print(f"\n{'Dry run: nothing written. ' if dry else ''}({time.time() - t0:.0f}s)")


if __name__ == "__main__":
    main()
