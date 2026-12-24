from __future__ import annotations
import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    settings_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    data_version TEXT NOT NULL,
    universe_snapshot TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS patterns (
    pattern_id INTEGER PRIMARY KEY AUTOINCREMENT,
    description TEXT NOT NULL,
    conditions_json TEXT NOT NULL,
    n_conditions INTEGER NOT NULL,
    UNIQUE(conditions_json)
);

CREATE TABLE IF NOT EXISTS pattern_results_pooled (
    result_id INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern_id INTEGER NOT NULL REFERENCES patterns(pattern_id),
    run_id INTEGER NOT NULL REFERENCES runs(run_id),
    view TEXT NOT NULL,
    horizon INTEGER NOT NULL,
    outcome_type TEXT NOT NULL,
    split TEXT NOT NULL,
    n_occurrences INTEGER NOT NULL,
    mean_fwd_return REAL,
    baseline_mean REAL,
    hit_rate REAL,
    baseline_hit_rate REAL,
    effect REAL,
    p_value REAL,
    q_value REAL,
    ci_low REAL,
    ci_high REAL,
    breadth_stocks REAL,
    breadth_years REAL,
    passed INTEGER
);
CREATE INDEX IF NOT EXISTS idx_results_run ON pattern_results_pooled(run_id);
CREATE INDEX IF NOT EXISTS idx_results_pattern ON pattern_results_pooled(pattern_id);
ALTER TABLE runs ADD COLUMN n_conditions INTEGER;

CREATE TABLE IF NOT EXISTS feature_correlations (
    run_id INTEGER NOT NULL REFERENCES runs(run_id),
    feature_a TEXT NOT NULL,
    feature_b TEXT NOT NULL,
    spearman_rho REAL,
    pruned INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS pattern_results_by_stock (
    pattern_id INTEGER NOT NULL REFERENCES patterns(pattern_id),
    run_id INTEGER NOT NULL REFERENCES runs(run_id),
    ticker TEXT NOT NULL,
    view TEXT NOT NULL,
    horizon INTEGER NOT NULL,
    split TEXT NOT NULL,
    n INTEGER NOT NULL,
    mean_fwd_return REAL,
    hit_rate REAL,
    effect REAL
);

-- NOTE: connect() splits this script on semicolons, so no comment may contain one.
CREATE TABLE IF NOT EXISTS stock_baselines (
    ticker TEXT NOT NULL,
    view TEXT NOT NULL,
    horizon INTEGER NOT NULL,
    n INTEGER NOT NULL,
    mean_fwd_return REAL,          -- the stock's own average forward return, NULL when it has too little history
    source_mtime REAL,             -- newest outcome file used, a newer one triggers a rebuild
    PRIMARY KEY (ticker, view)
);

CREATE TABLE IF NOT EXISTS pattern_clusters (
    pattern_id INTEGER PRIMARY KEY REFERENCES patterns(pattern_id),
    cluster_id INTEGER NOT NULL,      -- the lead pattern's pattern_id
    is_lead INTEGER NOT NULL,
    cluster_size INTEGER NOT NULL,
    jaccard REAL NOT NULL             -- overlap with the lead (1.0 for the lead itself)
);

CREATE TABLE IF NOT EXISTS signal_results (
    pattern_id INTEGER NOT NULL REFERENCES patterns(pattern_id),
    view TEXT NOT NULL,
    split TEXT NOT NULL,              -- discovery or confirm
    carry TEXT,                       -- discovery: survivor, warning, vetoed or too_few. confirm: survivor or warning (what it was tested as)
    family TEXT NOT NULL,             -- signal family, for now only structure_break
    side TEXT NOT NULL,               -- long or short, set by the pattern's direction
    rule_set TEXT NOT NULL,
    status TEXT NOT NULL,             -- judged or too_few
    n_signals INTEGER,                -- non-overlapping signals in the confirm period
    n_trades INTEGER,                 -- of those, the ones that filled
    fill_rate REAL,
    mean_r REAL,                      -- average result per trade in R after cost
    median_r REAL,
    win_rate REAL,
    mean_days_held REAL,
    capped_share REAL,                -- share of trades still open at the 252 bar cap
    mean_risk REAL,                   -- average stop distance as a fraction of the entry price
    base_mean_risk REAL,              -- the same for the signal with no pattern
    base_mean_r REAL,                 -- the same signal and rule set with no pattern, matched on fill delay
    effect REAL,                      -- mean_r minus base_mean_r
    ci_low REAL,
    ci_high REAL,
    p_value REAL,
    q_value REAL,
    z REAL,
    base_se REAL,                     -- uncertainty of the matched baseline (date-clustered bootstrap)
    z_adj REAL,                       -- effect over its error including the baseline's, for comparison only
    group_mean_z REAL,                -- average adjusted z of all judged cells of this side and rule set
    group_flag INTEGER NOT NULL DEFAULT 0, -- 1 when that average is at or above 1.0, the passes of the group are suspect
    passed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (pattern_id, view, split, family, rule_set)
);

CREATE TABLE IF NOT EXISTS signal_baseline (
    view TEXT NOT NULL,
    split TEXT NOT NULL,
    family TEXT NOT NULL,
    side TEXT NOT NULL,
    rule_set TEXT NOT NULL,
    n_signals INTEGER,
    n_trades INTEGER,
    fill_rate REAL,
    mean_r REAL,
    median_r REAL,
    win_rate REAL,
    mean_days_held REAL,
    PRIMARY KEY (view, split, family, side, rule_set)
);

CREATE TABLE IF NOT EXISTS signal_pooled (
    pool TEXT PRIMARY KEY,            -- all_survivors, all_warnings, or carry:side:rule_set
    carry TEXT NOT NULL,
    side TEXT NOT NULL,
    rule_set TEXT NOT NULL,
    n_cells INTEGER,
    n_patterns INTEGER,
    n_trades INTEGER,                 -- unique trades, a trade in several overlapping cells counts once
    n_dates INTEGER,
    effect REAL,                      -- mean of R minus the matched baseline R
    se REAL,                          -- date-clustered bootstrap
    base_se REAL,                     -- the baseline's own uncertainty, added in the adjusted z
    z_adj REAL
);

CREATE TABLE IF NOT EXISTS signal_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS feature_bucket_edges (
    feature TEXT NOT NULL,
    edge_index INTEGER NOT NULL,
    edge_value REAL NOT NULL,
    PRIMARY KEY (feature, edge_index)
);

"""


def connect(cfg: dict) -> sqlite3.Connection:
    path = Path(cfg["data_dir"]) / f"results_{cfg['index']}.db"
    conn = sqlite3.connect(path)
    for stmt in SCHEMA.split(";"):
        stmt = stmt.strip()
        if not stmt:
            continue
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass  # table/column already exists
    for col in ("overlap_ratio", "top3_year_share", "mean_excl_top3", "avg_beta"):
        try:
            conn.execute(f"ALTER TABLE pattern_results_pooled ADD COLUMN {col} REAL")
        except sqlite3.OperationalError:
            pass
    try:   # cases left after overlapping occurrences are thinned out (NULL in results from before this column)
        conn.execute("ALTER TABLE pattern_results_pooled ADD COLUMN n_thinned INTEGER")
    except sqlite3.OperationalError:
        pass
    conn.commit()
    return conn


def insert_run(conn: sqlite3.Connection, settings: dict, data_version: str, universe_snapshot: str) -> int:
    from datetime import datetime, timezone
    cur = conn.execute(
        "INSERT INTO runs (settings_json, created_at, data_version, universe_snapshot, n_conditions) VALUES (?, ?, ?, ?, ?)",
        (json.dumps(settings, sort_keys=True), datetime.now(timezone.utc).isoformat(timespec="seconds"),
         data_version, universe_snapshot, settings.get("n_conditions")))
    conn.commit()
    return cur.lastrowid


def get_or_create_pattern(conn: sqlite3.Connection, description: str, conditions: list) -> int:
    cj = json.dumps(conditions, sort_keys=True)
    row = conn.execute("SELECT pattern_id FROM patterns WHERE conditions_json = ?", (cj,)).fetchone()
    if row:
        return row[0]
    cur = conn.execute(
        "INSERT INTO patterns (description, conditions_json, n_conditions) VALUES (?, ?, ?)",
        (description, cj, len(conditions)))
    conn.commit()
    return cur.lastrowid


def insert_result(conn: sqlite3.Connection, row: dict) -> None:
    cols = ", ".join(row.keys())
    qs = ", ".join("?" for _ in row)
    conn.execute(f"INSERT INTO pattern_results_pooled ({cols}) VALUES ({qs})", tuple(row.values()))