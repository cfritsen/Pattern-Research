from __future__ import annotations
import os
import re
from pathlib import Path
import yaml

from patternlab.paths import config_path, resolve_dir

VALID_HORIZONS = (1, 5, 10, 20, 63, 126, 252)

# Assumed round-trip trading cost per index, as a fraction of price (0.001 = 0.1%).
# Judgment-based starting points: wider bid/ask spreads and more price impact as
# companies get smaller. Override per index with `index_costs` in config.yaml or
# on the Settings page. `cost` is only the fallback for an index with no entry here.
DEFAULT_INDEX_COSTS = {"sp500": 0.001, "sp400": 0.002, "sp600": 0.003}


def cost_for(cfg: dict) -> float:
    """The assumed trading cost for cfg's index."""
    index = cfg.get("index")
    own = (cfg.get("index_costs") or {}).get(index)
    if own is None:
        own = DEFAULT_INDEX_COSTS.get(index)
    return float(own if own is not None else cfg.get("cost", 0.001))

DEFAULT_RISK_PER_TRADE_PCT = 1.0     # percent of Account Value one trade may risk (owner, 2026-12-16)
DEFAULT_MAX_OPEN_RISK_PCT = 5.0      # percent of Account Value all open and pending trades may risk together


def risk_limits_for(cfg: dict) -> tuple[float, float]:
    """(per-trade risk %, max open risk %) of Account Value, for the trade log's limit warnings."""
    return (float(cfg.get("risk_per_trade_pct", DEFAULT_RISK_PER_TRADE_PCT)),
            float(cfg.get("max_open_risk_pct", DEFAULT_MAX_OPEN_RISK_PCT)))


DEFAULT_WATCHLIST_STOP_ATR = 2.0     # default stop distance (x ATR): Watchlist Account Filter and the Trade Log's autofilled stop
DEFAULT_TARGET_R = 2.0               # default target distance, in multiples of the stop distance (R), for the Trade Log's autofill


DEFAULT_FILL_BUFFER = 0.10           # dollars: how near a stop, target or entry price counts as "check for a fill" (owner, 2026-12-24)


def fill_buffer_for(cfg: dict) -> float:
    return float(cfg.get("fill_check_buffer", DEFAULT_FILL_BUFFER))


def target_r_for(cfg: dict) -> float:
    return float(cfg.get("target_r_multiple", DEFAULT_TARGET_R))


def watchlist_stop_atr_for(cfg: dict) -> float:
    return float(cfg.get("watchlist_stop_atr", DEFAULT_WATCHLIST_STOP_ATR))


DEFAULT_SIGNAL_Z_CUTOFF = 6.0      # placeholder until the signal-stage shuffle test sets it (owner decision)


def signal_pool_z_cutoff_for(cfg: dict) -> float | None:
    """z-score the POOLED signal tests must reach (set from the pooled shuffle null). None until the owner sets it,
    and the pooled result is then reported without a verdict."""
    v = cfg.get("signal_pool_z_cutoff")
    return None if v is None else float(v)


def signal_z_cutoff_for(cfg: dict) -> float:
    """z-score a pattern x rule-set cell must reach in the SIGNAL stage (m7_signals.py). Separate from the
    pattern stage's z_cutoff: changing one never changes the other, and the pattern stage's results (which
    patterns passed) are never touched by the signal stage."""
    return float(cfg.get("signal_z_cutoff", DEFAULT_SIGNAL_Z_CUTOFF))


def z_cutoff_for(cfg: dict) -> float:
    """Calibrated z-score a pattern must exceed to pass (BF-13). Default 6, the strict start
    chosen by the owner 2026-12-11. Relax only if it proves too strict."""
    from patternlab.stats import DEFAULT_Z_CUTOFF
    return float(cfg.get("z_cutoff", DEFAULT_Z_CUTOFF))


REQUIRED_KEYS = [
    "index", "data_dir", "report_dir", "start_date",
    "use_stooq_fallback", "jump_threshold", "pause_seconds",
    "horizon", "move_atr", "discovery_frac", "cost",
    "corr_prune_threshold", "test_all_buckets", "multithreading",
    "disabled_features"
]


class ConfigError(ValueError):
    """Raised for invalid or missing config.yaml settings. Collects every
    problem found, not just the first, so a form can show them all at once."""


# A running job sets this to its own frozen copy of the settings (see jobs.py), so
# changing the index or saving Settings in the GUI cannot change a job that is
# already running. Unset means: read config.yaml as usual.
JOB_CONFIG_ENV = "PATTERNLAB_CONFIG"


def load_config(path: str | None = None) -> dict:
    """The validated settings, with the data and report folders made absolute (a relative folder means
    'inside the app home', see paths.py), so every stage finds the same folders from any working directory."""
    path = os.environ.get(JOB_CONFIG_ENV) or path or str(config_path())
    cfg = read_raw_config(path)
    validate_config(cfg, path)
    for key in ("data_dir", "report_dir"):
        if key in cfg:
            cfg[key] = str(resolve_dir(cfg[key]))
    return cfg


def read_raw_config(path: str | None = None) -> dict:
    """Loads config.yaml without validating -- lets a Settings UI display
    and fix an invalid file instead of crashing on load."""
    with open(path or config_path(), "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def save_config(cfg: dict, path: str | None = None) -> None:
    """Validates before writing -- never persists an invalid config.
    NOTE: this rewrites the whole file via yaml.safe_dump, which does not
    preserve comments -- any hand-written explanatory comments in the file
    are lost once it's saved from here."""
    path = path or str(config_path())
    validate_config(cfg, path)
    ordered = {k: cfg[k] for k in REQUIRED_KEYS if k in cfg}
    if "start_overrides" in cfg:
        ordered["start_overrides"] = cfg["start_overrides"]
    if "index_costs" in cfg:
        ordered["index_costs"] = cfg["index_costs"]
    if "z_cutoff" in cfg:
        ordered["z_cutoff"] = cfg["z_cutoff"]
    if "signal_z_cutoff" in cfg:
        ordered["signal_z_cutoff"] = cfg["signal_z_cutoff"]
    for key in ("risk_per_trade_pct", "max_open_risk_pct", "watchlist_stop_atr", "target_r_multiple", "fill_check_buffer", "network_access_enabled",
                "auto_update_enabled", "auto_update_time", "auto_update_sp500", "auto_update_sp400", "auto_update_sp600"):
        if key in cfg:
            ordered[key] = cfg[key]
    if "signal_pool_z_cutoff" in cfg:
        ordered["signal_pool_z_cutoff"] = cfg["signal_pool_z_cutoff"]
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(ordered, f, default_flow_style=False, sort_keys=False)


def validate_config(cfg: dict, path: str = "config.yaml") -> None:
    errors = []

    missing = [k for k in REQUIRED_KEYS if k not in cfg]
    if missing:
        errors.append(f"missing required setting(s): {', '.join(missing)}")

    if "horizon" in cfg and cfg["horizon"] not in VALID_HORIZONS:
        errors.append(
            f"horizon={cfg['horizon']!r} is not one of the pre-computed horizons "
            f"{VALID_HORIZONS} (see outcomes.py). Pick one of these.")

    for key in ("discovery_frac", "corr_prune_threshold"):
        if key in cfg:
            v = cfg[key]
            if not isinstance(v, (int, float)) or not (0 < v < 1):
                errors.append(f"{key}={v!r} must be a number between 0 and 1 (exclusive).")

    if "move_atr" in cfg and (not isinstance(cfg["move_atr"], (int, float)) or cfg["move_atr"] <= 0):
        errors.append(f"move_atr={cfg['move_atr']!r} must be a positive number.")

    if "z_cutoff" in cfg and (not isinstance(cfg["z_cutoff"], (int, float)) or cfg["z_cutoff"] <= 0):
        errors.append(f"z_cutoff={cfg['z_cutoff']!r} must be a positive number.")

    if "auto_update_time" in cfg:
        import re as _re
        if not isinstance(cfg["auto_update_time"], str) or not _re.match(r"^([01]?\d|2[0-3]):[0-5]\d$", cfg["auto_update_time"].strip()):
            errors.append(f"auto_update_time={cfg['auto_update_time']!r} must be a time as HH:MM (24-hour), for example 14:00.")
    for key in ("network_access_enabled", "auto_update_enabled", "auto_update_sp500", "auto_update_sp400", "auto_update_sp600"):
        if key in cfg and not isinstance(cfg[key], bool):
            errors.append(f"{key}={cfg[key]!r} must be true or false.")

    if "watchlist_stop_atr" in cfg and (not isinstance(cfg["watchlist_stop_atr"], (int, float)) or isinstance(cfg["watchlist_stop_atr"], bool)
                                        or not 0 < cfg["watchlist_stop_atr"] <= 20):
        errors.append(f"watchlist_stop_atr={cfg['watchlist_stop_atr']!r} must be a number greater than 0 and at most 20.")

    if "fill_check_buffer" in cfg and (not isinstance(cfg["fill_check_buffer"], (int, float)) or isinstance(cfg["fill_check_buffer"], bool)
                                       or not 0 <= cfg["fill_check_buffer"] <= 5):
        errors.append(f"fill_check_buffer={cfg['fill_check_buffer']!r} must be a number from 0 to 5 (dollars).")
    if "target_r_multiple" in cfg and (not isinstance(cfg["target_r_multiple"], (int, float)) or isinstance(cfg["target_r_multiple"], bool)
                                       or not 0 < cfg["target_r_multiple"] <= 20):
        errors.append(f"target_r_multiple={cfg['target_r_multiple']!r} must be a number greater than 0 and at most 20.")

    for key in ("risk_per_trade_pct", "max_open_risk_pct"):
        if key in cfg and (not isinstance(cfg[key], (int, float)) or isinstance(cfg[key], bool) or not 0 < cfg[key] <= 100):
            errors.append(f"{key}={cfg[key]!r} must be a percentage greater than 0 and at most 100.")

    if "signal_z_cutoff" in cfg and (not isinstance(cfg["signal_z_cutoff"], (int, float)) or cfg["signal_z_cutoff"] <= 0):
        errors.append(f"signal_z_cutoff={cfg['signal_z_cutoff']!r} must be a positive number.")

    if "signal_pool_z_cutoff" in cfg and cfg["signal_pool_z_cutoff"] is not None and (
            not isinstance(cfg["signal_pool_z_cutoff"], (int, float)) or cfg["signal_pool_z_cutoff"] <= 0):
        errors.append(f"signal_pool_z_cutoff={cfg['signal_pool_z_cutoff']!r} must be a positive number.")

    if "cost" in cfg and (not isinstance(cfg["cost"], (int, float)) or cfg["cost"] < 0):
        errors.append(
            f"cost={cfg['cost']!r} must be zero or a positive number "
            f"(a fraction of price, e.g. 0.001 = 0.1% round-trip).")

    ic = cfg.get("index_costs")
    if ic is not None:
        if not isinstance(ic, dict):
            errors.append("index_costs must be a mapping of index name to cost (a fraction of price).")
        else:
            for k, v in ic.items():
                if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
                    errors.append(f"index_costs[{k!r}]={v!r} must be zero or a positive number.")

    if "jump_threshold" in cfg and (not isinstance(cfg["jump_threshold"], (int, float)) or cfg["jump_threshold"] <= 0):
        errors.append(f"jump_threshold={cfg['jump_threshold']!r} must be a positive number.")

    if "pause_seconds" in cfg and (not isinstance(cfg["pause_seconds"], (int, float)) or cfg["pause_seconds"] < 0):
        errors.append(f"pause_seconds={cfg['pause_seconds']!r} must be zero or positive.")

    for key in ("test_all_buckets", "use_stooq_fallback", "multithreading"):
        if key in cfg and not isinstance(cfg[key], bool):
            errors.append(f"{key}={cfg[key]!r} must be true or false.")

    if "index" in cfg:
        from patternlab.universe_fetch import PROVIDERS, get_index_proxy
        if cfg["index"] not in PROVIDERS:
            errors.append(
                f"index={cfg['index']!r} has no registered loader. "
                f"Available: {sorted(PROVIDERS)}.")
        else:
            try:
                get_index_proxy(cfg["index"])
            except ValueError as e:
                errors.append(str(e))

    overrides = cfg.get("start_overrides") or {}
    if not isinstance(overrides, dict):
        errors.append("start_overrides must be a mapping of TICKER: \"YYYY-MM-DD\".")
    else:
        for ticker, date_str in overrides.items():
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", str(date_str)):
                errors.append(
                    f"start_overrides[{ticker!r}]={date_str!r} must be a YYYY-MM-DD date string.")

    if "disabled_features" in cfg:
        if not isinstance(cfg["disabled_features"], list) or not all(isinstance(f, str) for f in cfg["disabled_features"]):
            errors.append("disabled_features must be a list of feature-name strings.")
        else:
            from patternlab.humanize import ALL_FEATURES
            from patternlab.humanize import LEGACY_FEATURES
            unknown = [f for f in cfg["disabled_features"] if f not in ALL_FEATURES and f not in LEGACY_FEATURES]
            if unknown:
                errors.append(f"disabled_features contains unknown feature name(s): {unknown}. "
                              f"Valid names: {ALL_FEATURES}.")

    if errors:
        raise ConfigError(f"{path}: " + "; ".join(errors))


def ensure_dirs(cfg: dict) -> None:
    for key in ("data_dir", "report_dir"):
        Path(cfg[key]).mkdir(parents=True, exist_ok=True)


def index_data_dir(cfg: dict, kind: str) -> Path:
    """Per-index cache folder: <data_dir>/<index>/<kind> (kind = raw, features,
    outcomes). Every index owns its own price data, features and outcomes, so
    a refresh, rebuild or index-relative feature on one index can never touch
    another's files."""
    return Path(cfg["data_dir"]) / cfg["index"] / kind


def market_data_dir(cfg: dict) -> Path:
    """Shared folder for the market-wide tickers (Market Insights' SPY, DIA, QQQ,
    IWM, ^VIX, ^VIX3M). One copy, so every index shows the same values. Stocks
    and each index's own proxy stay in their per-index folders."""
    return Path(cfg["data_dir"]) / "market" / "raw"


def manifest_path(cfg: dict) -> Path:
    return Path(cfg["data_dir"]) / f"manifest_{cfg['index']}.json"


def report_dir_for(cfg: dict) -> Path:
    d = Path(cfg["report_dir"]) / cfg["index"]
    d.mkdir(parents=True, exist_ok=True)
    return d