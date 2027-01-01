import os
import subprocess
import sys
import pandas as pd
from pathlib import Path
from flask import Flask, jsonify, request, send_from_directory, Response
from patternlab import access
from patternlab.config import (
    load_config, ensure_dirs, read_raw_config, save_config, risk_limits_for,
    DEFAULT_RISK_PER_TRADE_PCT, DEFAULT_MAX_OPEN_RISK_PCT, DEFAULT_WATCHLIST_STOP_ATR, watchlist_stop_atr_for,
    DEFAULT_TARGET_R, target_r_for, DEFAULT_FILL_BUFFER, fill_buffer_for,
    validate_config, ConfigError, VALID_HORIZONS, cost_for, DEFAULT_INDEX_COSTS,
)
from patternlab.db import connect
from patternlab.stock_baselines import ensure_stock_baselines
from patternlab.reports import load_clusters, build_pattern_context, pattern_view, to_api_rows, stock_view, stock_to_api_rows, passes_direction_filter
from patternlab.humanize import badge_text, FEATURE_INFO, ALL_FEATURES, conditions_html
from patternlab.universe_fetch import get_universe, get_index_proxy, PROVIDERS
from patternlab.jobs import start_job, remove_queued, clear_results, get_status, discovery_status, price_update_status, STAGES
from patternlab.watchlist import compute_watchlist, load_edges, compute_matching_table, matching_table_to_api_rows, compute_pattern_matches
from datetime import datetime
from flask import Response
from patternlab import trade_log as tlog
from patternlab.market_insights import compute_market_insights


from patternlab.paths import resource_dir, resolve_dir

STATIC_DIR = resource_dir() / "web" / "static"
app = Flask(__name__, static_folder=None)
app.json.sort_keys = False

# "folder" fields get an Open Folder button instead of a text input (see
# api_open_folder below). This is desktop-only functionality -- a hosted
# web app has no way to open a folder on the SERVER's machine for a remote
# user, so this route and these buttons are app-build-only and should be
# dropped (or replaced with something else, e.g. a download link) when a
# hosted version is built.
FIELD_METADATA = [
    {"key": "start_date", "label": "Start date", "type": "string",
     "help": "Earliest date to fetch price history from (YYYY-MM-DD)."},
    {"key": "use_stooq_fallback", "label": "Use Stooq fallback", "type": "boolean",
     "help": "Fall back to Stooq if yfinance fails for a ticker."},
    {"key": "jump_threshold", "label": "Jump threshold", "type": "number", "min": 0, "step": 0.01,
     "help": "A day's price move larger than this (as a fraction, 0.25 = 25%) gets flagged in the data-quality report."},
    {"key": "pause_seconds", "label": "Pause between fetches (seconds)", "type": "number", "min": 0, "step": 0.1,
     "help": "Seconds to wait between price-fetch requests, to be kind to the data provider's servers."},
    {"key": "horizon", "label": "Horizon (bars)", "type": "select", "options": list(VALID_HORIZONS),
     "help": "Forward-return horizon the search is run against. Must be one of the pre-computed horizons."},
    {"key": "move_atr", "label": "Move size (ATR multiple)", "type": "number", "min": 0.01, "step": 0.1,
     "help": "Size of the \"move\" outcome, in units of that bar's own ATR%."},
    {"key": "discovery_frac", "label": "Discovery fraction", "type": "number", "min": 0.01, "max": 0.99, "step": 0.01,
     "help": "Fraction of the date range used for discovery (vs. confirmation)."},
    {"key": "cost_sp500", "label": "Trading cost: S&P 500", "type": "number", "min": 0, "step": 0.0001,
     "help": "Assumed round-trip trading cost, as a fraction of price (0.001 = 0.1%). Edge is shown net of this, and results whose Edge is within it are hidden."},
    {"key": "cost_sp400", "label": "Trading cost: S&P 400", "type": "number", "min": 0, "step": 0.0001,
     "help": "Same, for mid-cap stocks (wider spreads, so a higher default)."},
    {"key": "cost_sp600", "label": "Trading cost: S&P 600", "type": "number", "min": 0, "step": 0.0001,
     "help": "Same, for small-cap stocks (widest spreads, so the highest default)."},
    {"key": "auto_update_enabled", "label": "Daily price update", "type": "boolean",
     "help": "Update prices and features automatically once a weekday while the program is running. If the PC was off at the scheduled time, the update runs once when the program next starts."},
    {"key": "auto_update_time", "label": "Daily update time (HH:MM)", "type": "string",
     "help": "24-hour time on this PC's clock, for example 14:00. Default 14:00 (after the US market closes at 1:00 PM Pacific)."},
    {"key": "auto_update_sp500", "label": "Daily update: S&P 500", "type": "boolean",
     "help": "Indices are queued in this order: S&P 500, then S&P 400, then S&P 600."},
    {"key": "auto_update_sp400", "label": "Daily update: S&P 400", "type": "boolean", "help": "Mid caps."},
    {"key": "auto_update_sp600", "label": "Daily update: S&P 600", "type": "boolean", "help": "Small caps."},
    {"key": "risk_per_trade_pct", "label": "Trade Log: risk per trade (%)", "type": "number", "min": 0.01, "max": 100, "step": 0.1,
     "help": "Percent of Account Value one trade may risk (shares x distance to the stop). The Trade Log warns before recording a trade above it; you can still record it after confirming."},
    {"key": "watchlist_stop_atr", "label": "Default stop distance (ATR)", "type": "number", "min": 0.1, "max": 20, "step": 0.1,
     "help": "There are no signals, so stops are a sizing convention: this many ATR from the price. Used by the Watchlist Account Filter (each stock's assumed stop) and to autofill the stop in a new Trade Log trade. Default 2 (the distance the stop tests used). Not a claim that this stop is better than another."},
    {"key": "network_access_enabled", "label": "Network access (other computers at home)", "type": "boolean",
     "help": "Let other computers on your home network open this app in a browser at http://<this PC's address>:5151. They need the access code set below. Takes effect when the background service restarts. Off: only this PC can open it."},
    {"key": "fill_check_buffer", "label": "Trade Log: fill-check buffer ($)", "type": "number", "min": 0, "max": 5, "step": 0.01,
     "help": "A trade is flagged 'check for a fill' when the day's price range reached, or came within this many dollars of, its stop, target or pending entry price. Covers small price differences between Yahoo and your broker. A flag means go check your broker; it never changes a trade. Default 0.10."},
    {"key": "target_r_multiple", "label": "Default target (R multiple)", "type": "number", "min": 0.1, "max": 20, "step": 0.1,
     "help": "Autofills the target in a new Trade Log trade at this multiple of the stop distance (2 = twice as far from the price as the stop). Default 2. A convention, not a tested target."},
    {"key": "max_open_risk_pct", "label": "Trade Log: max open risk (%)", "type": "number", "min": 0.01, "max": 100, "step": 0.1,
     "help": "Percent of Account Value that all open and pending trades may risk together. Same warn-and-confirm rule."},
    {"key": "corr_prune_threshold", "label": "Correlation prune threshold", "type": "number", "min": 0.01, "max": 0.99, "step": 0.01,
     "help": "Feature pairs with |Spearman correlation| above this are excluded from 2-condition testing."},
    {"key": "test_all_buckets", "label": "Test all buckets (full grid)", "type": "boolean",
     "help": "Off: 2-condition search only tests the extreme buckets of each continuous feature (faster). On: tests the full 5x5 grid (much slower)."},
    {"key": "multithreading", "label": "Multithreading", "type": "boolean",
     "help": "Run the 2-condition search across multiple CPU cores instead of one."},
]


def _cfg_for(index: str) -> dict:
    cfg = dict(load_config())
    cfg["index"] = index
    ensure_dirs(cfg)
    return cfg


_throttle = access.Throttle()


def _access_ctx():
    """(raw settings, {'data_dir': ...}) for the access checks. A missing or broken config.yaml must not lock the PC out
    of the Settings page that fixes it, so any problem falls back to the defaults and the standard data folder."""
    try:
        cfg = read_raw_config()
    except Exception:
        cfg = {}
    try:
        data_dir = str(load_config()["data_dir"])
    except Exception:
        from patternlab.paths import app_home
        data_dir = str(app_home() / "data")
    return cfg, {"data_dir": data_dir}


@app.before_request
def _guard():
    """Who may do what (see patternlab/access.py): the PC itself freely; other computers need network access on,
    a set access code and a login; some routes answer only to the PC."""
    cfg, cfg_dir = _access_ctx()
    authed = False
    tok = access.token_for(cfg_dir)
    if tok is not None:
        import hmac as _hmac
        authed = _hmac.compare_digest(request.cookies.get(access.COOKIE, ""), tok)
    action, status, message = access.decide(
        request.method, request.path, request.remote_addr, request.headers.get("Host"), request.headers.get("Origin"),
        bool(cfg.get("network_access_enabled", True)), access.code_is_set(cfg_dir), authed)
    if action == "allow":
        if (request.method, request.path) == ("POST", "/api/login"):
            return _login(cfg_dir)
        return None
    if action == "login" and request.method == "GET" and not request.path.startswith("/api/"):
        return Response(access.LOGIN_PAGE, status=401, mimetype="text/html")
    return jsonify({"error": message}), status


def _login(cfg_dir):
    addr = request.remote_addr or "?"
    left = _throttle.locked(addr)
    if left:
        return jsonify({"error": f"Too many wrong codes. Try again in {int(left) + 1} seconds."}), 429
    code = (request.get_json(silent=True) or {}).get("code", "")
    if not access.check_login(cfg_dir, code):
        _throttle.failed(addr)
        return jsonify({"error": "Wrong code."}), 401
    _throttle.ok(addr)
    resp = jsonify({"status": "ok"})
    resp.set_cookie(access.COOKIE, access.token_for(cfg_dir), max_age=access.COOKIE_DAYS * 86400,
                    httponly=True, samesite="Lax")
    return resp


@app.get("/api/access-code")
def api_access_code_status():
    return jsonify({"set": access.code_is_set(_access_ctx()[1])})


@app.post("/api/access-code")
def api_access_code_set():
    """PC only (see access.LOCAL_ONLY). An empty code removes it (other computers are then refused)."""
    code = (request.get_json(silent=True) or {}).get("code", "")
    cfg_dir = _access_ctx()[1]
    if not code:
        access.clear_code(cfg_dir)
        return jsonify({"status": "removed"})
    try:
        access.set_code(cfg_dir, code)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"status": "set"})


@app.get("/")
def index_page():
    return send_from_directory(STATIC_DIR, "index.html")


@app.get("/<path:filename>")
def static_files(filename):
    return send_from_directory(STATIC_DIR, filename)


@app.get("/api/indices")
def api_indices():
    return jsonify(sorted(PROVIDERS))


# The sidebar's index selector is the only place "index" is set now --
# it's not a field in the Settings form or on Market Research anymore.
# This updates just that one key in config.yaml (the index used both for
# browsing results and as the target of the next pipeline run), leaving
# every other setting untouched.
@app.post("/api/set-index")
def api_set_index():
    index = (request.get_json() or {}).get("index")
    if index not in PROVIDERS:
        return jsonify({"error": f"Unknown index {index!r}"}), 400
    cfg = read_raw_config()
    cfg["index"] = index
    try:
        save_config(cfg)
    except ConfigError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"status": "ok"})


@app.get("/api/horizon")
def api_horizon():
    """Horizon (bars) the saved results for this index were computed with, so
    labels match the data on screen even if Settings changed since the run."""
    cfg0 = read_raw_config()
    index = request.args.get("index", cfg0.get("index", "sp500"))
    if index not in PROVIDERS:
        return jsonify({"error": f"Unknown index {index!r}"}), 400
    cfg = _cfg_for(index)
    conn = connect(cfg)
    row = conn.execute("SELECT horizon FROM pattern_results_pooled LIMIT 1").fetchone()
    return jsonify({"horizon": int(row[0]) if row else int(cfg.get("horizon", 5))})


@app.get("/api/patterns")
def api_patterns():
    cfg0 = read_raw_config()
    index = request.args.get("index", cfg0.get("index", "sp500"))
    if index not in PROVIDERS:
        return jsonify({"error": f"Unknown index {index!r}"}), 400

    cfg = _cfg_for(index)
    conn = connect(cfg)
    edges_by_feature: dict[str, list[float]] = {}
    for feat, idx, val in conn.execute(
            "SELECT feature, edge_index, edge_value FROM feature_bucket_edges ORDER BY feature, edge_index"):
        edges_by_feature.setdefault(feat, []).append(val)

    context = build_pattern_context(conn, cost_for(cfg))
    return jsonify(to_api_rows(context, edges_by_feature, load_clusters(conn)))


@app.get("/api/config")
def api_get_config():
    cfg = read_raw_config()
    errors = None
    try:
        validate_config(dict(cfg))
    except ConfigError as e:
        errors = str(e)
    meta = [dict(f) for f in FIELD_METADATA]
    for f in meta:
        if f["key"] == "multithreading":
            from patternlab.parallel import resolved_worker_count
            on_count = resolved_worker_count({**cfg, "multithreading": True})
            f["help"] += f" (currently resolves to {on_count} worker{'s' if on_count != 1 else ''} when on)"
    costs = {**DEFAULT_INDEX_COSTS, **(cfg.get("index_costs") or {})}
    cfg = {**cfg, **{f"cost_{k}": v for k, v in costs.items()}}
    cfg.setdefault("risk_per_trade_pct", DEFAULT_RISK_PER_TRADE_PCT)
    cfg.setdefault("max_open_risk_pct", DEFAULT_MAX_OPEN_RISK_PCT)
    cfg.setdefault("watchlist_stop_atr", DEFAULT_WATCHLIST_STOP_ATR)
    cfg.setdefault("target_r_multiple", DEFAULT_TARGET_R)
    cfg.setdefault("fill_check_buffer", DEFAULT_FILL_BUFFER)
    cfg.setdefault("network_access_enabled", True)
    cfg.setdefault("auto_update_enabled", True)
    cfg.setdefault("auto_update_time", "14:00")
    for _i in ("sp500", "sp400", "sp600"):
        cfg.setdefault(f"auto_update_{_i}", True)
    feature_meta = [{"key": f, "label": FEATURE_INFO[f][0] if f in FEATURE_INFO else f.capitalize()}
                    for f in ALL_FEATURES]
    return jsonify({"config": cfg, "fields": meta, "errors": errors, "all_features": feature_meta})


@app.post("/api/config")
def api_save_config():
    cfg = request.get_json()
    if not access.is_local_addr(request.remote_addr):
        current = read_raw_config()
        changed = [k for k, default in access.REMOTE_LOCKED_SETTINGS.items()
                   if k in cfg and cfg[k] != current.get(k, default)]
        if changed:
            return jsonify({"error": "These settings can only be changed on the PC itself: " + ", ".join(changed)
                                     + ". The rest of the settings can be saved from here."}), 403
    costs = dict(DEFAULT_INDEX_COSTS)
    for k in list(DEFAULT_INDEX_COSTS):
        if f"cost_{k}" in cfg:
            costs[k] = cfg.pop(f"cost_{k}")
    cfg["index_costs"] = costs
    cfg.setdefault("cost", read_raw_config().get("cost", 0.001))
    try:
        save_config(cfg)
    except ConfigError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"status": "ok"})


# Desktop-app-only. See the FIELD_METADATA comment above -- a hosted web
# version has no equivalent and should not expose this route.
@app.get("/api/open-folder")
def api_open_folder():
    which = request.args.get("which")
    if which not in ("data_dir", "report_dir"):
        return jsonify({"error": f"Unknown folder {which!r}"}), 400

    cfg = read_raw_config()
    path = resolve_dir(cfg.get(which, which.replace("_dir", "")))
    path.mkdir(parents=True, exist_ok=True)

    try:
        if sys.platform == "win32":
            os.startfile(path)
        elif sys.platform == "darwin":
            subprocess.run(["open", str(path)], check=True)
        else:
            subprocess.run(["xdg-open", str(path)], check=True)
    except Exception as e:
        return jsonify({"error": f"Couldn't open {path}: {e}"}), 500
    return jsonify({"status": "ok"})

@app.post("/api/jobs/start")
def api_jobs_start():
    body = request.get_json() or {}
    ok, msg = start_job(body.get("job"), body.get("indices"))
    if not ok:
        return jsonify({"error": msg}), 409
    return jsonify({"status": msg})


@app.post("/api/jobs/results/clear")
def api_jobs_results_clear():
    clear_results()
    return jsonify({"status": "cleared"})


@app.post("/api/jobs/queue/remove")
def api_jobs_queue_remove():
    pos = (request.get_json() or {}).get("position")
    if not isinstance(pos, int) or not remove_queued(pos):
        return jsonify({"error": "Nothing at that queue position."}), 404
    return jsonify({"status": "removed"})


@app.get("/api/jobs/status")
def api_jobs_status():
    status = get_status()
    status["stages_meta"] = STAGES
    status["price_update"] = price_update_status()
    status["discovery"] = discovery_status()
    return jsonify(status)

@app.get("/api/watchlist")
def api_watchlist():
    cfg0 = read_raw_config()
    index = request.args.get("index", cfg0.get("index", "sp500"))
    if index not in PROVIDERS:
        return jsonify({"error": f"Unknown index {index!r}"}), 400

    cfg = _cfg_for(index)
    uni = get_universe(cfg)
    conn = connect(cfg)
    matches = compute_watchlist(cfg, uni, conn)
    for m in matches:
        m["badge"] = badge_text(m["conditions"])
    return jsonify(matches)


@app.get("/api/stock-research")
def api_stock_research():
    cfg0 = read_raw_config()
    index = request.args.get("index", cfg0.get("index", "sp500"))
    ticker = request.args.get("ticker", "").upper().strip()
    if index not in PROVIDERS:
        return jsonify({"error": f"Unknown index {index!r}"}), 400
    if not ticker:
        return jsonify({"error": "ticker is required"}), 400

    cfg = _cfg_for(index)
    uni = get_universe(cfg)
    conn = connect(cfg)
    edges_by_feature = load_edges(conn)
    cost = cost_for(cfg)
    context = build_pattern_context(conn, cost)
    # Same direction-consistency filter Market Research and the Watchlist
    # already apply -- without it, Per Stock showed patterns that had
    # already been excluded everywhere else (confirm-period reversals).
    kept = context[context.apply(passes_direction_filter, axis=1)] if not context.empty else context
    ensure_stock_baselines(cfg, uni, conn)
    sdf = stock_view(conn, ticker, kept, top_n=100000, cost=cost)

    live_matches = compute_watchlist(cfg, uni, conn, only_ticker=ticker)
    live_ids = {m["pattern_id"] for m in live_matches}

    return jsonify(stock_to_api_rows(sdf, edges_by_feature, live_ids))

@app.get("/api/stock-matching")
def api_stock_matching():
    cfg0 = read_raw_config()
    index = request.args.get("index", cfg0.get("index", "sp500"))
    ticker = request.args.get("ticker", "").upper().strip()
    if index not in PROVIDERS:
        return jsonify({"error": f"Unknown index {index!r}"}), 400
    if not ticker:
        return jsonify({"error": "ticker is required"}), 400
    cfg = _cfg_for(index)
    uni = get_universe(cfg)
    conn = connect(cfg)
    edges_by_feature = load_edges(conn)
    rows = compute_matching_table(cfg, uni, conn, ticker)
    return jsonify(matching_table_to_api_rows(rows, edges_by_feature))

@app.get("/api/pattern-matches")
def api_pattern_matches():
    cfg0 = read_raw_config()
    index = request.args.get("index", cfg0.get("index", "sp500"))
    try:
        pattern_id = int(request.args.get("pattern_id", ""))
    except ValueError:
        return jsonify({"error": "pattern_id must be an integer"}), 400
    if index not in PROVIDERS:
        return jsonify({"error": f"Unknown index {index!r}"}), 400

    cfg = _cfg_for(index)
    uni = get_universe(cfg)
    conn = connect(cfg)
    edges_by_feature = load_edges(conn)
    context = build_pattern_context(conn, cost_for(cfg))
    if context.empty or pattern_id not in context.index:
        return jsonify({"error": "Pattern not found"}), 404
    prow = context.loc[pattern_id]

    meta = {
        "pattern_id": pattern_id,
        "conditions_html": conditions_html(prow["description"], edges_by_feature),
        "baseline_mean_all": None if pd.isna(prow["baseline_mean_all"]) else float(prow["baseline_mean_all"]),
        "baseline_mean_flagged": None if pd.isna(prow["baseline_mean_flagged"]) else float(prow["baseline_mean_flagged"]),
    }
    matches = compute_pattern_matches(cfg, uni, conn, pattern_id)
    return jsonify({"pattern": meta, "matches": matches})

# ---------------------------------------------------------------------------
# Trade log (its own database file, data/user_data.db -- see trade_log.py)
# ---------------------------------------------------------------------------
def _tl_conn():
    return tlog.connect_user(load_config())


def _tl_state(conn) -> dict:
    cfg = load_config()
    trades = tlog.list_trades(conn)
    for t in trades:
        if t["status"] in ("planned", "open"):
            t["recent_close"] = tlog.latest_close(cfg, t["ticker"], t["index_name"])
            t["fill_flags"] = tlog.fill_flags(cfg, t, fill_buffer_for(cfg))
    per, mx = risk_limits_for(cfg)
    return {"account": tlog.account_summary(conn), "trades": trades, "ledger": tlog.list_ledger(conn),
            "limits": {"per_trade_pct": per, "max_open_pct": mx},
            "defaults": {"stop_atr": watchlist_stop_atr_for(cfg), "target_r": target_r_for(cfg)}}


def _tl_call(fn):
    """Run a trade-log change, return the fresh state, or a 400 with the refusal text."""
    conn = _tl_conn()
    try:
        fn(conn)
        return jsonify(_tl_state(conn))
    except tlog.LimitsExceeded as e:
        # nothing was saved; the page asks the user and resends with confirm_limits
        return jsonify({"limit_warnings": e.warnings}), 409
    except tlog.TradeLogError as e:
        return jsonify({"error": str(e)}), 400
    finally:
        conn.close()


@app.get("/api/trade-log")
def api_trade_log():
    conn = _tl_conn()
    try:
        return jsonify(_tl_state(conn))
    finally:
        conn.close()


@app.post("/api/trade-log/trades")
def api_trade_log_create():
    body = request.get_json() or {}
    return _tl_call(lambda c: tlog.create_trade(c, body, risk_limits_for(load_config()), bool(body.get("confirm_limits"))))


@app.post("/api/trade-log/trades/<int:trade_id>/edit")
def api_trade_log_edit(trade_id):
    body = request.get_json() or {}
    return _tl_call(lambda c: tlog.update_trade(c, trade_id, body, risk_limits_for(load_config()), bool(body.get("confirm_limits"))))


@app.post("/api/trade-log/trades/<int:trade_id>/fill")
def api_trade_log_fill(trade_id):
    b = request.get_json() or {}
    return _tl_call(lambda c: tlog.fill_trade(c, trade_id, b.get("entry_date"), b.get("entry_price"), b.get("shares"),
                                              risk_limits_for(load_config()), bool(b.get("confirm_limits"))))


@app.post("/api/trade-log/trades/<int:trade_id>/exit")
def api_trade_log_exit(trade_id):
    b = request.get_json() or {}
    return _tl_call(lambda c: tlog.add_exit(c, trade_id, b.get("date"), b.get("price"), b.get("shares")))


@app.post("/api/trade-log/trades/<int:trade_id>/cancel")
def api_trade_log_cancel(trade_id):
    return _tl_call(lambda c: tlog.cancel_trade(c, trade_id))


@app.post("/api/trade-log/ledger")
def api_trade_log_ledger():
    b = request.get_json() or {}
    return _tl_call(lambda c: tlog.add_ledger(c, b.get("date"), b.get("kind"), b.get("amount"), b.get("note", "")))


@app.get("/api/trade-log/export")
def api_trade_log_export():
    what = request.args.get("what", "current")
    fmt = request.args.get("format", "csv")
    conn = _tl_conn()
    try:
        cols, rows = tlog.export_rows(conn, what)
    except tlog.TradeLogError as e:
        return jsonify({"error": str(e)}), 400
    finally:
        conn.close()
    name = f"trade_log_{what}_{datetime.now().strftime('%Y%m%d')}"
    if fmt == "xlsx":
        return Response(tlog.to_xlsx(cols, rows, what), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{name}.xlsx"'})
    return Response(tlog.to_csv(cols, rows), mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})


@app.get("/api/watchlist-account")
def api_watchlist_account():
    """Watchlist Account Filter: for each ticker, the shares the account allows at a stand-in ATR stop."""
    from patternlab import account_filter
    cfg0 = read_raw_config()
    index = request.args.get("index", cfg0.get("index", "sp500"))
    if index not in PROVIDERS:
        return jsonify({"error": f"Unknown index {index!r}"}), 400
    cfg = load_config()
    cfg["index"] = index
    tickers = [x for x in request.args.get("tickers", "").split(",") if x]
    conn = _tl_conn()
    try:
        return jsonify(account_filter.assess(conn, cfg, tickers, risk_limits_for(cfg), watchlist_stop_atr_for(cfg)))
    finally:
        conn.close()


@app.get("/api/trade-defaults")
def api_trade_defaults():
    """ATR in dollars for a ticker, so the Trade Log form can autofill the stop and target."""
    from patternlab import account_filter
    cfg = load_config()
    ticker = request.args.get("ticker", "").strip()
    if not ticker:
        return jsonify({"error": "ticker is required"}), 400
    r = account_filter.atr_dollars(cfg, ticker, request.args.get("index"))
    return jsonify({"atr": r["atr"], "close": r["close"], "date": r["date"]} if r else {"atr": None})


@app.get("/api/ping")
def api_ping():
    """Lets the viewer (and the service installer) tell this server from any other program on the port."""
    return jsonify({"app": "pattern-research", "pid": os.getpid()})


@app.get("/api/scheduler")
def api_scheduler():
    """The daily update schedule: settings, the next run, how the current slot is going, the last log lines."""
    from patternlab import scheduler
    return jsonify(scheduler.get().status(datetime.now().astimezone()))


@app.get("/api/recent-closes")
def api_recent_closes():
    """Last stored close and its date for each ticker (Watchlist cards)."""
    cfg = load_config()
    index = request.args.get("index")
    out = {}
    for t in {x for x in request.args.get("tickers", "").split(",") if x}:
        try:
            r = tlog.latest_close(cfg, t, index)
        except Exception:
            r = None
        if r:
            out[t] = r
    return jsonify(out)


@app.get("/api/dashboard/market-insights")
def api_market_insights():
    # load_config(), not the raw settings: it turns the relative "data" folder into the app's real data folder. The raw
    # value means "next to wherever the program was started", which for the service is the program's own folder.
    return jsonify(compute_market_insights(load_config()))


if __name__ == "__main__":
    # threaded=True so status polls are served while a job's background
    # thread is running; use_reloader=False so an in-progress job isn't
    # lost if the dev-reloader restarts the process (e.g. editing a .py
    # file while a 20+ minute job is running).
    # Flask debug mode (an interactive debugger that can run code) is OFF unless PATTERNLAB_DEBUG=1 is set.
    from patternlab import runtime
    runtime.refuse_installed_data()
    app.run(port=runtime.server_port(), debug=os.environ.get("PATTERNLAB_DEBUG") == "1", threaded=True, use_reloader=False)