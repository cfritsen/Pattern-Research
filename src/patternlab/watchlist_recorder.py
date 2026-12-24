"""Minimal daily Watchlist recorder (owner, 2026-12-22): writes one snapshot of each index's Watchlist per
trading day into user_data.db. WRITE ONLY: nothing reads it yet (display and statistics are a later update).

What a snapshot holds: for the index and bar date, every Watchlist match (ticker, pattern, view, direction,
market Edge, historical return) with the ticker's close on that date and the id of the discovery run the
patterns came from. Recording an (index, date) twice does nothing, so running it often is safe, and an empty
Watchlist is recorded too (a run row with 0 matches), so 'no matches that day' is distinguishable from 'not recorded'.
Recording is not a signal and not a track record of the Watchlist's value; it only preserves what was shown."""
from __future__ import annotations
import sqlite3
from datetime import datetime, timezone

from patternlab.trade_log import latest_close

SAMPLE_TICKERS = 10


def bar_date(cfg: dict, uni) -> str | None:
    """Date of the newest stored daily bar for the index (the latest among a few tickers; they all update together)."""
    best = None
    for t in list(uni["data_ticker"])[:SAMPLE_TICKERS]:
        lc = latest_close(cfg, t, cfg["index"])
        if lc and (best is None or lc["date"] > best):
            best = lc["date"]
    return best


def latest_run_id(results_conn) -> int | None:
    row = results_conn.execute("SELECT MAX(run_id) FROM runs").fetchone()
    return row[0] if row and row[0] is not None else None


def already_recorded(user_conn: sqlite3.Connection, index: str, date: str) -> bool:
    return user_conn.execute("SELECT 1 FROM watchlist_snapshot_runs WHERE index_name=? AND snapshot_date=?",
                             (index, date)).fetchone() is not None


def record_index(cfg: dict, uni, results_conn, user_conn: sqlite3.Connection, matches: list[dict] | None = None) -> dict:
    """Record today's snapshot for cfg['index']. `matches` can be passed in (tests); otherwise computed with
    compute_watchlist. Returns {"status": "recorded"|"exists"|"no_data", "date", "rows"}."""
    index = cfg["index"]
    date = bar_date(cfg, uni)
    if date is None:
        return {"status": "no_data", "date": None, "rows": 0}
    if already_recorded(user_conn, index, date):
        return {"status": "exists", "date": date, "rows": 0}
    if matches is None:
        from patternlab.watchlist import compute_watchlist
        matches = compute_watchlist(cfg, uni, results_conn)
    run_id = latest_run_id(results_conn)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    closes: dict[str, float | None] = {}
    rows = []
    for m in matches:
        t = m["ticker"]
        if t not in closes:
            lc = latest_close(cfg, t, index)
            closes[t] = lc["close"] if lc and lc["date"] == date else None   # only a close from the snapshot date
        rows.append((index, date, t, int(m["pattern_id"]), m["view"], m.get("direction"), m.get("market_edge"),
                     m.get("historical_return"), m.get("return_source"), closes[t], run_id, now))
    with user_conn:   # one transaction: all rows and the run row, or nothing
        user_conn.executemany(
            "INSERT OR IGNORE INTO watchlist_snapshots (index_name, snapshot_date, ticker, pattern_id, view, direction,"
            " market_edge, historical_return, return_source, reference_close, run_id, recorded_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        user_conn.execute("INSERT INTO watchlist_snapshot_runs (index_name, snapshot_date, run_id, row_count, recorded_at)"
                          " VALUES (?,?,?,?,?)", (index, date, run_id, len(rows), now))
    return {"status": "recorded", "date": date, "rows": len(rows)}


def record_all(indices=("sp500", "sp400", "sp600")) -> list[str]:
    """Record every index whose newest bar date has no snapshot yet. Cheap when nothing is new (a few file reads and
    one lookup per index). Returns log lines for the snapshots it made (and any index it could not record)."""
    from patternlab.config import load_config
    from patternlab.db import connect
    from pathlib import Path
    from patternlab.config import ensure_dirs
    from patternlab.trade_log import connect_user
    from patternlab.universe_fetch import get_universe
    lines = []
    base = load_config()
    user = connect_user(base)
    try:
        for index in indices:
            cfg = dict(base)
            cfg["index"] = index
            if not (Path(base["data_dir"]) / index / "raw").exists():
                continue                       # an index never downloaded: nothing to record, and no network fetch
            try:
                ensure_dirs(cfg)
                uni = get_universe(cfg)
                date = bar_date(cfg, uni)
                if date is None or already_recorded(user, index, date):
                    continue
                conn = connect(cfg)
                try:
                    r = record_index(cfg, uni, conn, user)
                finally:
                    conn.close()
                lines.append(f"watchlist snapshot {index} {r['date']}: {r['status']}, {r['rows']} rows")
            except Exception as e:
                lines.append(f"watchlist snapshot {index} failed: {e!r}")
    finally:
        user.close()
    return lines
