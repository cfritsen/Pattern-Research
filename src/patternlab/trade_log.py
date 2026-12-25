"""Trade log: its own database file (apart from the results databases that
rediscovery rewrites), ledger-based Account Value, trades with one entry and
any number of exit rows. Step 1 of the trade-log work: recording, Account
Value / Available Cash, recent close, export. Hard risk limits, position
sizing and open-risk are step 2 and are NOT enforced here."""
from __future__ import annotations
import csv
import io
import sqlite3
from datetime import date as _date, datetime, timezone
from pathlib import Path

import pandas as pd

DB_NAME = "user_data.db"
BACKUP_KEEP = 14
SIDES = ("long", "short")
LEDGER_KINDS = ("deposit", "withdrawal", "adjustment")

SCHEMA = """
CREATE TABLE IF NOT EXISTS ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('deposit','withdrawal','adjustment')),
    amount REAL NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    index_name TEXT,
    side TEXT NOT NULL CHECK (side IN ('long','short')),
    source TEXT NOT NULL DEFAULT 'Manual',   -- unused: every trade counts as manual (owner, 2026-12-16)
    instrument TEXT NOT NULL DEFAULT 'stock',
    status TEXT NOT NULL CHECK (status IN ('planned','open','closed','cancelled')),
    pending_price REAL,
    planned_entry REAL,
    stop REAL,
    target REAL,
    planned_shares INTEGER,
    entry_date TEXT,
    entry_price REAL,
    shares INTEGER,
    fees REAL NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    closed_at TEXT,
    cancelled_at TEXT
);
CREATE TABLE IF NOT EXISTS trade_exits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_id INTEGER NOT NULL REFERENCES trades(id),
    date TEXT NOT NULL,
    price REAL NOT NULL,
    shares INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
"""

# Fields a trade edit may change. Status is never edited directly; it follows
# from the fill, the exits and the cancel action.
EDITABLE = ("ticker", "side", "pending_price", "planned_entry", "stop", "target",
            "planned_shares", "entry_date", "entry_price", "shares", "fees", "notes")


class TradeLogError(ValueError):
    """A request the trade log refuses (bad input or a state that does not allow it)."""


class LimitsExceeded(TradeLogError):
    """The trade would break a cash or risk limit. Nothing was saved; the same request with
    confirm=True records it anyway (owner, 2026-12-16: the app records trades, it does not make
    them, so a limit is a warning to confirm, never a block)."""

    def __init__(self, warnings: list[str]):
        super().__init__(" ".join(warnings))
        self.warnings = warnings


def db_path(cfg: dict) -> Path:
    return Path(cfg["data_dir"]) / DB_NAME


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def backup_if_due(cfg: dict, today: _date | None = None) -> Path | None:
    """One dated copy per day (made with SQLite's own backup, safe while the
    file is in use), newest BACKUP_KEEP kept. Returns the new copy, or None."""
    src = db_path(cfg)
    if not src.exists() or src.stat().st_size == 0:
        return None
    folder = src.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"user_data_{(today or _date.today()).strftime('%Y%m%d')}.db"
    if target.exists():
        return None
    s = sqlite3.connect(src)
    d = sqlite3.connect(target)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()
    for old in sorted(folder.glob("user_data_*.db"))[:-BACKUP_KEEP]:
        old.unlink()
    return target


# ----------------------------------------------------------------------------
# schema versions (owner, 2026-12-22: an app update must never erase or break the user's data)
# ----------------------------------------------------------------------------
# MIGRATIONS[n-1] takes the database from version n-1 to n. NEVER edit or reorder an entry that has shipped:
# add a new one at the end. Version 1 is the original schema (CREATE ... IF NOT EXISTS, so a database made
# before versions existed, which reports version 0, is adopted unchanged). The database file is never
# deleted or recreated by the app; a copy is made before any upgrade; a database newer than this app is refused.
SNAPSHOT_SCHEMA = """
CREATE TABLE IF NOT EXISTS watchlist_snapshot_runs (
    index_name TEXT NOT NULL,
    snapshot_date TEXT NOT NULL,
    run_id INTEGER,
    row_count INTEGER NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (index_name, snapshot_date)
);
CREATE TABLE IF NOT EXISTS watchlist_snapshots (
    index_name TEXT NOT NULL,
    snapshot_date TEXT NOT NULL,
    ticker TEXT NOT NULL,
    pattern_id INTEGER NOT NULL,
    view TEXT NOT NULL,
    direction TEXT,
    market_edge REAL,
    historical_return REAL,
    return_source TEXT,
    reference_close REAL,
    run_id INTEGER,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (index_name, snapshot_date, ticker, pattern_id, view)
);
"""
MIGRATIONS = [SCHEMA, SNAPSHOT_SCHEMA]
SCHEMA_VERSION = len(MIGRATIONS)


class SchemaTooNew(TradeLogError):
    """user_data.db was written by a newer version of the app; this older one must not touch it."""


def migrate(conn: sqlite3.Connection, path: Path | None = None) -> int:
    """Bring the database to SCHEMA_VERSION. Returns the version it started at."""
    start = conn.execute("PRAGMA user_version").fetchone()[0]
    if start > SCHEMA_VERSION:
        raise SchemaTooNew(f"{DB_NAME} is from a newer version of this app (schema {start}; this app knows "
                           f"{SCHEMA_VERSION}). Update the app; nothing was changed.")
    if start < SCHEMA_VERSION:
        has_data = conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0] > 0
        if has_data and path is not None:
            copy = path.parent / "backups" / f"user_data_before_v{SCHEMA_VERSION}.db"
            copy.parent.mkdir(parents=True, exist_ok=True)
            if not copy.exists():
                d = sqlite3.connect(copy)
                try:
                    conn.backup(d)
                finally:
                    d.close()
        for n in range(start, SCHEMA_VERSION):
            conn.executescript(MIGRATIONS[n])        # each step is idempotent DDL
            conn.execute(f"PRAGMA user_version = {n + 1}")
    return start


def connect_user(cfg: dict) -> sqlite3.Connection:
    path = db_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    backup_if_due(cfg)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        migrate(conn, path)
    except Exception:
        conn.close()
        raise
    return conn


# ----------------------------------------------------------------------------
# validation helpers
# ----------------------------------------------------------------------------
def _date_str(v, name: str) -> str:
    try:
        return datetime.strptime(str(v), "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        raise TradeLogError(f"{name} must be a date as YYYY-MM-DD")


def _pos(v, name: str, required: bool = False) -> float | None:
    if v is None or v == "":
        if required:
            raise TradeLogError(f"{name} is required")
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise TradeLogError(f"{name} must be a number")
    if not f > 0:
        raise TradeLogError(f"{name} must be greater than 0")
    return f


def _shares(v, name: str, required: bool = False) -> int | None:
    f = _pos(v, name, required)
    if f is None:
        return None
    if f != int(f):
        raise TradeLogError(f"{name} must be a whole number of shares")
    return int(f)


def normalize_ticker(t: str) -> str:
    t = (t or "").strip().upper().replace(".", "-")
    if not t:
        raise TradeLogError("ticker is required")
    return t


# ----------------------------------------------------------------------------
# ledger
# ----------------------------------------------------------------------------
def add_ledger(conn, date: str, kind: str, amount, note: str = "") -> int:
    if kind not in LEDGER_KINDS:
        raise TradeLogError(f"kind must be one of {', '.join(LEDGER_KINDS)}")
    date = _date_str(date, "date")
    note = (note or "").strip()
    if kind == "adjustment":
        if not note:
            raise TradeLogError("an adjustment requires a note")
        try:
            amt = float(amount)
        except (TypeError, ValueError):
            raise TradeLogError("amount must be a number")
        if amt == 0:
            raise TradeLogError("amount must not be 0")
    else:
        amt = _pos(amount, "amount", required=True)
    cur = conn.execute("INSERT INTO ledger (date, kind, amount, note, created_at) VALUES (?,?,?,?,?)",
                       (date, kind, amt, note, _now()))
    conn.commit()
    return cur.lastrowid


def list_ledger(conn) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM ledger ORDER BY date DESC, id DESC")]


# ----------------------------------------------------------------------------
# trades
# ----------------------------------------------------------------------------
def _clean_fields(f: dict, partial: bool = False) -> dict:
    out = {}
    if "ticker" in f:
        out["ticker"] = normalize_ticker(f["ticker"])
    if "side" in f:
        if f["side"] not in SIDES:
            raise TradeLogError("side must be long or short")
        out["side"] = f["side"]
    for k in ("pending_price", "planned_entry", "stop", "target", "entry_price"):
        if k in f:
            out[k] = _pos(f[k], k)
    for k in ("planned_shares", "shares"):
        if k in f:
            out[k] = _shares(f[k], k)
    if "entry_date" in f:
        out["entry_date"] = _date_str(f["entry_date"], "entry date") if f["entry_date"] else None
    if "fees" in f:
        try:
            fees = float(f["fees"] or 0)
        except (TypeError, ValueError):
            raise TradeLogError("fees must be a number")
        if fees < 0:
            raise TradeLogError("fees must not be negative")
        out["fees"] = fees
    if "notes" in f:
        out["notes"] = (f["notes"] or "").strip()
    if "index_name" in f:
        out["index_name"] = f["index_name"] or None
    return out


def create_trade(conn, fields: dict, limits=None, confirm: bool = False) -> int:
    """A planned (pending) trade needs ticker, side, planned shares and a Pending
    Price (cash is reserved at it). A trade entered with an entry (date, price,
    shares) is created open."""
    f = _clean_fields(fields)
    for k in ("ticker", "side"):
        if k not in f:
            raise TradeLogError(f"{k} is required")
    filled = f.get("entry_price") is not None
    if filled:
        if not f.get("entry_date") or not f.get("shares"):
            raise TradeLogError("an entered trade needs entry date, entry price and shares")
        status = "open"
    else:
        if not f.get("planned_shares"):
            raise TradeLogError("planned shares is required for a pending trade")
        if f.get("pending_price") is None:
            f["pending_price"] = f.get("planned_entry")
        if f.get("pending_price") is None:
            raise TradeLogError("a pending trade needs a Pending Price (or a planned entry)")
        status = "planned"
    if limits and not confirm:
        price, n = (f["entry_price"], f["shares"]) if filled else (f["pending_price"], f["planned_shares"])
        _raise_if_exceeded(conn, limits, f["side"], price, n, f.get("stop"), status)
    f["status"] = status
    f["created_at"] = _now()
    cols = ", ".join(f)
    cur = conn.execute(f"INSERT INTO trades ({cols}) VALUES ({', '.join('?' * len(f))})", list(f.values()))
    conn.commit()
    return cur.lastrowid


def _get(conn, trade_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM trades WHERE id = ?", (trade_id,)).fetchone()
    if row is None:
        raise TradeLogError(f"trade {trade_id} not found")
    return row


RISK_FIELDS = ("pending_price", "planned_shares", "stop", "entry_price", "shares")


def update_trade(conn, trade_id: int, fields: dict, limits=None, confirm: bool = False) -> None:
    t = _get(conn, trade_id)
    if t["status"] == "cancelled":
        raise TradeLogError("a cancelled trade cannot be edited")
    f = _clean_fields({k: v for k, v in fields.items() if k in EDITABLE})
    if not f:
        return
    sold = 0
    if t["status"] == "planned":
        for k in ("entry_date", "entry_price", "shares"):
            if f.get(k) is not None:
                raise TradeLogError("enter the fill with Fill, not Edit")
    else:
        sold = conn.execute("SELECT COALESCE(SUM(shares),0) FROM trade_exits WHERE trade_id=?", (trade_id,)).fetchone()[0]
        if f.get("shares") is not None and f["shares"] < sold:
            raise TradeLogError(f"shares cannot be below the {sold} already exited")
        for k in ("entry_date", "entry_price", "shares"):
            if k in f and f[k] is None:
                raise TradeLogError(f"{k} cannot be cleared on a trade that is open or closed")
    merged = {**dict(t), **f}
    if t["status"] == "planned" and (merged["pending_price"] is None or merged["planned_shares"] is None):
        raise TradeLogError("a pending trade needs planned shares and a Pending Price")
    if limits and not confirm and any(k in f for k in RISK_FIELDS):
        if t["status"] == "planned":
            price, n = merged["pending_price"], merged["planned_shares"]
        else:
            price, n = merged["entry_price"], merged["shares"] - sold
        if n > 0:
            _raise_if_exceeded(conn, limits, merged["side"], price, n, merged["stop"], t["status"], exclude_id=trade_id)
    sets = ", ".join(f"{k} = ?" for k in f)
    conn.execute(f"UPDATE trades SET {sets} WHERE id = ?", list(f.values()) + [trade_id])
    if t["status"] in ("open", "closed"):
        _refresh_status(conn, trade_id)
    conn.commit()


def fill_trade(conn, trade_id: int, entry_date: str, entry_price, shares=None, limits=None, confirm: bool = False) -> None:
    """The pending trade filled: the real entry replaces the Pending Price."""
    t = _get(conn, trade_id)
    if t["status"] != "planned":
        raise TradeLogError("only a pending trade can be filled")
    price = _pos(entry_price, "entry price", required=True)
    n = _shares(shares, "shares") or t["planned_shares"]
    d = _date_str(entry_date, "entry date")
    if limits and not confirm:
        _raise_if_exceeded(conn, limits, t["side"], price, n, t["stop"], "open", exclude_id=trade_id)
    conn.execute("UPDATE trades SET status='open', entry_date=?, entry_price=?, shares=? WHERE id=?",
                 (d, price, n, trade_id))
    conn.commit()


def add_exit(conn, trade_id: int, date: str, price, shares=None) -> int:
    t = _get(conn, trade_id)
    if t["status"] != "open":
        raise TradeLogError("exits can only be added to an open trade")
    d = _date_str(date, "exit date")
    if d < t["entry_date"]:
        raise TradeLogError("the exit date is before the entry date")
    remaining = remaining_shares(conn, t)
    n = _shares(shares, "shares") or remaining
    if n > remaining:
        raise TradeLogError(f"only {remaining} shares remain open")
    cur = conn.execute("INSERT INTO trade_exits (trade_id, date, price, shares, created_at) VALUES (?,?,?,?,?)",
                       (trade_id, d, _pos(price, "exit price", required=True), n, _now()))
    _refresh_status(conn, trade_id)
    conn.commit()
    return cur.lastrowid


def cancel_trade(conn, trade_id: int) -> None:
    t = _get(conn, trade_id)
    if t["status"] != "planned":
        raise TradeLogError("only a pending trade can be cancelled")
    conn.execute("UPDATE trades SET status='cancelled', cancelled_at=? WHERE id=?", (_now(), trade_id))
    conn.commit()


def remaining_shares(conn, t) -> int:
    if t["shares"] is None:
        return 0
    sold = conn.execute("SELECT COALESCE(SUM(shares),0) FROM trade_exits WHERE trade_id=?", (t["id"],)).fetchone()[0]
    return int(t["shares"]) - int(sold)


def _refresh_status(conn, trade_id: int) -> None:
    t = _get(conn, trade_id)
    rem = remaining_shares(conn, t)
    if rem == 0:
        last = conn.execute("SELECT MAX(date) FROM trade_exits WHERE trade_id=?", (trade_id,)).fetchone()[0]
        conn.execute("UPDATE trades SET status='closed', closed_at=? WHERE id=?", (last, trade_id))
    else:
        conn.execute("UPDATE trades SET status='open', closed_at=NULL WHERE id=?", (trade_id,))


def trade_pnl(t, exits) -> dict:
    """Realized profit and loss from the exit rows; fees count once the trade is closed.
    A short earns when price falls."""
    sign = 1 if t["side"] == "long" else -1
    gross = sum(sign * (e["price"] - t["entry_price"]) * e["shares"] for e in exits) if t["entry_price"] else 0.0
    fees = t["fees"] if t["status"] == "closed" else 0.0
    net = gross - fees
    out = {"gross_pnl": gross, "realized_pnl": net, "return_pct": None}
    if t["status"] == "closed" and t["entry_price"] and t["shares"]:
        out["return_pct"] = net / (t["entry_price"] * t["shares"])
    return out


def list_trades(conn) -> list[dict]:
    trades = []
    for r in conn.execute("SELECT * FROM trades ORDER BY id DESC"):
        t = dict(r)
        ex = [dict(e) for e in conn.execute("SELECT * FROM trade_exits WHERE trade_id=? ORDER BY date, id", (t["id"],))]
        t["exits"] = ex
        t["remaining_shares"] = remaining_shares(conn, r)
        t.update(trade_pnl(r, ex))
        t["avg_exit_price"] = (sum(e["price"] * e["shares"] for e in ex) / sum(e["shares"] for e in ex)) if ex else None
        trades.append(t)
    return trades


def _exposure(side: str, price: float, shares: int, stop):
    """(cost, risk to the stop). Risk is None without a stop, and never negative: a stop that has
    moved past the entry (a trailing stop) risks nothing."""
    cost = price * shares
    if stop is None:
        return cost, None
    per = (price - stop) if side == "long" else (stop - price)
    return cost, shares * max(per, 0.0)


def _book(conn, exclude_id=None) -> dict:
    """Open cost, pending reservations and open risk (pending counted as open, owner 2026-12-11;
    open trades use the real entry and the current stop) over every pending and open trade, optionally
    leaving one out. Trades with no stop are counted in `unmeasured` and add no risk."""
    open_cost = pending = risk = 0.0
    unmeasured = 0
    for t in list_trades(conn):
        if t["id"] == exclude_id or t["status"] not in ("planned", "open"):
            continue
        if t["status"] == "open":
            cost, r = _exposure(t["side"], t["entry_price"], t["remaining_shares"], t["stop"])
            open_cost += cost
        else:
            cost, r = _exposure(t["side"], t["pending_price"], t["planned_shares"], t["stop"])
            pending += cost
        if r is None:
            unmeasured += 1
        else:
            risk += r
    return {"open_cost": open_cost, "pending_reserved": pending, "open_risk": risk, "unmeasured": unmeasured}


def _m(v: float) -> str:
    return ("-$" if v < 0 else "$") + f"{abs(v):,.2f}"


def check_limits(conn, limits, side, price, shares, stop, status="planned", exclude_id=None) -> list[str]:
    """Warnings (plain sentences) for a trade that would break the cash limit, the per-trade risk
    limit or the max open risk limit. Empty list: nothing to confirm. `limits` = (per-trade %, max open %)."""
    per_pct, max_pct = limits
    value = account_summary(conn)["account_value"]
    b = _book(conn, exclude_id)
    cost, risk = _exposure(side, price, shares, stop)
    eps = 1e-9
    out = []
    avail = value - b["open_cost"] - b["pending_reserved"]
    if cost > avail + eps:
        out.append(f"Cost {_m(cost)} is more than Available Cash {_m(avail)}; Available Cash would be {_m(avail - cost)}.")
    if risk is None:
        out.append("No stop entered, so this trade's risk can't be measured and the risk limits were not checked.")
        return out
    if status == "planned" and risk == 0:
        out.append("The stop is not on the losing side of the entry price, so the risk to the stop is $0.00. Check the stop.")
    if value <= 0:
        out.append("Account Value is $0 or less, so the percentage risk limits can't be applied. Add a deposit to the ledger.")
        return out
    per_cap = per_pct / 100 * value
    if risk > per_cap + eps:
        out.append(f"Risk {_m(risk)} is {risk / value * 100:.2f}% of Account Value; the per-trade limit is {per_pct:g}% ({_m(per_cap)}).")
    total = b["open_risk"] + risk
    max_cap = max_pct / 100 * value
    if total > max_cap + eps:
        out.append(f"Total open risk would be {_m(total)} ({total / value * 100:.2f}% of Account Value); the limit is {max_pct:g}% ({_m(max_cap)}).")
    return out


def _raise_if_exceeded(conn, limits, side, price, shares, stop, status, exclude_id=None):
    w = check_limits(conn, limits, side, price, shares, stop, status, exclude_id)
    if w:
        raise LimitsExceeded(w)


def max_shares(conn, limits, price: float, stop: float, side: str = "long") -> int | None:
    """Whole shares that keep this trade inside the per-trade limit (ignores the other limits)."""
    value = account_summary(conn)["account_value"]
    per = (price - stop) if side == "long" else (stop - price)
    if value <= 0 or per <= 0:
        return None
    return int(limits[0] / 100 * value // per)


def account_summary(conn) -> dict:
    """Account Value = deposits - withdrawals + adjustments + realized P&L (exit rows;
    fees once closed). Open trades count at cost, not marked to market.
    Available Cash = Account Value - open cost (remaining shares at entry price)
    - pending reservations (planned shares at the Pending Price).
    A short is reserved at its entry price like a long (conservative stand-in;
    shorts are low priority)."""
    dep = wd = adj = 0.0
    for r in conn.execute("SELECT kind, SUM(amount) FROM ledger GROUP BY kind"):
        if r[0] == "deposit":
            dep = r[1]
        elif r[0] == "withdrawal":
            wd = r[1]
        else:
            adj = r[1]
    realized = 0.0
    n_open = n_pending = 0
    for t in list_trades(conn):
        if t["status"] in ("open", "closed"):
            realized += t["realized_pnl"]
        if t["status"] == "open":
            n_open += 1
        elif t["status"] == "planned":
            n_pending += 1
    value = dep - wd + adj + realized
    b = _book(conn)
    return {"deposits": dep, "withdrawals": wd, "adjustments": adj, "realized_pnl": realized,
            "account_value": value, "open_cost": b["open_cost"], "pending_reserved": b["pending_reserved"],
            "available_cash": value - b["open_cost"] - b["pending_reserved"], "n_open": n_open, "n_pending": n_pending,
            "open_risk": b["open_risk"], "open_risk_pct": (b["open_risk"] / value) if value > 0 else None,
            "unmeasured": b["unmeasured"]}


# ----------------------------------------------------------------------------
# recent close
# ----------------------------------------------------------------------------
def latest_close(cfg: dict, ticker: str, index: str | None = None) -> dict | None:
    """Last stored daily close for the ticker: {close, date, change} (change = that day's move, or None). Looks in the given
    index's price folder first, then the others. The date is returned so the
    screen can show how old the price is."""
    base = Path(cfg["data_dir"])
    t = normalize_ticker(ticker)
    names = ([index] if index else []) + [n for n in ("sp500", "sp400", "sp600") if n != index]
    for name in names:
        p = base / name / "raw" / f"{t}.parquet"
        if p.exists():
            have = pd.read_parquet(p).columns
            cols = ["close"] + (["adj_close"] if "adj_close" in have else [])
            df = pd.read_parquet(p, columns=cols).dropna(subset=["close"])
            if len(df):
                # Day change from the adjusted close, so a split or dividend day does not look like a move.
                adj = df["adj_close"] if "adj_close" in df.columns else df["close"]
                change = float(adj.iloc[-1] / adj.iloc[-2] - 1) if len(df) > 1 and adj.iloc[-2] else None
                return {"close": float(df["close"].iloc[-1]), "date": pd.Timestamp(df.index[-1]).strftime("%Y-%m-%d"),
                        "change": change}
    return None


def _raw_bars(cfg: dict, ticker: str, index: str | None) -> pd.DataFrame | None:
    """Stored daily bars (unadjusted high and low) for the ticker, looking in the trade's index first."""
    base = Path(cfg["data_dir"])
    t = normalize_ticker(ticker)
    for name in ([index] if index else []) + [n for n in ("sp500", "sp400", "sp600") if n != index]:
        p = base / name / "raw" / f"{t}.parquet"
        if p.exists():
            df = pd.read_parquet(p, columns=["high", "low"]).dropna()
            if len(df):
                df.index = pd.to_datetime(df.index)
                return df
    return None


def _local_date(iso: str) -> str:
    """The date a UTC timestamp falls on for the user's clock (a trade logged at 9 PM Pacific has a next-day UTC date)."""
    return datetime.fromisoformat(iso).astimezone().strftime("%Y-%m-%d")


def fill_flags(cfg: dict, t: dict, buffer: float) -> list[dict]:
    """'Go check whether it filled' flags for a pending or open trade (owner, 2026-12-24).

    Looks at the stored daily bars from the day the trade was logged (pending: the day it was created; open: its
    entry date, that day included, because a miss costs more than a false flag). A level counts as reached when
    the day's range touched it or came within `buffer` dollars (covers Yahoo vs broker price differences).
      pending: its Pending Price (a buy or a sell limit alike: the range reached the price)
      open long: stop (low reached it), target (high reached it); open short: the reverse
    Informational only: nothing here changes a trade or records a fill. Daily bars cannot say that an order filled,
    or which of a stop and a target came first on a day that reached both, so the text says to check the broker.
    Returns the first day each level was reached: [{kind, date, level, extreme, text}]."""
    if t["status"] not in ("planned", "open"):
        return []
    start = _local_date(t["created_at"]) if t["status"] == "planned" else t["entry_date"]
    bars = _raw_bars(cfg, t["ticker"], t.get("index_name"))
    if bars is None or not start:
        return []
    bars = bars[bars.index >= pd.Timestamp(start)]
    if bars.empty:
        return []
    out = []

    def first(kind, level, mask, extreme_col, word, extreme_fn):
        if level is None:
            return
        hit = bars[mask(bars)]
        if hit.empty:
            return
        day = hit.index[0]
        ext = float(hit.iloc[0][extreme_col])
        out.append({"kind": kind, "date": day.strftime("%Y-%m-%d"), "level": float(level), "extreme": ext,
                    "text": f"{word} ${level:,.2f}: the {extreme_col} on {day:%Y-%m-%d} was ${ext:,.2f}"
                            f" (within ${buffer:,.2f}). Check your broker for a fill."})

    if t["status"] == "planned":
        p = t["pending_price"]
        if p is not None:
            hit = bars[(bars["low"] <= p + buffer) & (bars["high"] >= p - buffer)]
            if not hit.empty:
                day = hit.index[0]
                out.append({"kind": "entry", "date": day.strftime("%Y-%m-%d"), "level": float(p), "extreme": None,
                            "text": f"Pending price ${p:,.2f}: the range on {day:%Y-%m-%d} was ${hit.iloc[0]['low']:,.2f} to "
                                    f"${hit.iloc[0]['high']:,.2f} (within ${buffer:,.2f}). Check your broker for an entry fill."})
        return out
    long = t["side"] == "long"
    first("stop", t["stop"], (lambda b: b["low"] <= t["stop"] + buffer) if long else (lambda b: b["high"] >= t["stop"] - buffer),
          "low" if long else "high", "Stop", None)
    first("target", t["target"], (lambda b: b["high"] >= t["target"] - buffer) if long else (lambda b: b["low"] <= t["target"] + buffer),
          "high" if long else "low", "Target", None)
    return out


# ----------------------------------------------------------------------------
# export
# ----------------------------------------------------------------------------
TRADE_COLUMNS = ["id", "ticker", "side", "status", "planned_shares", "pending_price", "planned_entry",
                 "stop", "target", "entry_date", "entry_price", "shares", "avg_exit_price", "closed_at",
                 "fees", "realized_pnl", "return_pct", "notes"]
LEDGER_COLUMNS = ["id", "date", "kind", "amount", "note"]


def export_rows(conn, what: str) -> tuple[list[str], list[list]]:
    """what: 'current' (pending and open trades), 'history' (closed and cancelled), 'ledger'."""
    if what == "ledger":
        return LEDGER_COLUMNS, [[r[c] for c in LEDGER_COLUMNS] for r in list_ledger(conn)]
    if what not in ("current", "history"):
        raise TradeLogError("what must be current, history or ledger")
    keep = ("planned", "open") if what == "current" else ("closed", "cancelled")
    rows = [[t.get(c) for c in TRADE_COLUMNS] for t in list_trades(conn) if t["status"] in keep]
    return TRADE_COLUMNS, rows


def to_csv(columns, rows) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(columns)
    w.writerows(rows)
    return buf.getvalue()


def to_xlsx(columns, rows, sheet: str = "Trade log") -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(columns)
    for r in rows:
        ws.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
