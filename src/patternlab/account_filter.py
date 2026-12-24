"""Watchlist Account Filter: which Watchlist stocks fit the user's account and risk limits.

There are no signals, so a stock has no entry or stop of its own. The risk of a stock is therefore
assessed from its own volatility: a stand-in stop `stop_atr` x ATR below the recent close (ATR = the
14-day ATR from the feature snapshot, as a share of the close). The multiple is a setting
(`watchlist_stop_atr`, default 2, the stop distance every stop test used). It is a sizing convention,
NOT a claim that this stop is better than any other: no stop rule has been shown to improve results.

For each stock the filter works out how many whole shares the account allows right now:
  shares = min( risk budget / risk per share , Available Cash / close ),
  risk budget = min(per-trade limit, room left under the max open risk), both from Account Value.
A stock fits when that is at least 1 share."""
from __future__ import annotations
import math

from patternlab import trade_log as tl
from patternlab.watchlist import load_latest_snapshot


def atr_dollars(cfg: dict, ticker: str, index: str | None = None) -> dict | None:
    """{atr, close, date} for the Trade Log's autofill: the stock's 14-day ATR in dollars (snapshot atr_pct
    times the recent close). Looks in the given index first, then the other two. None if unknown."""
    base = dict(cfg)
    for name in ([index] if index else []) + [n for n in ("sp500", "sp400", "sp600") if n != index]:
        base["index"] = name
        snap = load_latest_snapshot(base)
        t = tl.normalize_ticker(ticker)
        if snap.empty or t not in snap.index or "atr_pct" not in snap.columns:
            continue
        a = float(snap.at[t, "atr_pct"])
        c = tl.latest_close(cfg, t, name)
        if c and a > 0 and math.isfinite(a):
            return {"atr": a * c["close"], "close": c["close"], "date": c["date"]}
    return None


def assess(conn, cfg: dict, tickers, limits, stop_atr: float) -> dict:
    """{'account': {...}, 'stocks': {ticker: {...}}}. `conn` is the trade-log connection, `cfg` carries
    data_dir and index. Read-only."""
    per_pct, max_pct = limits
    acct = tl.account_summary(conn)
    value = acct["account_value"]
    snap = load_latest_snapshot(cfg)
    per_cap = per_pct / 100 * value
    headroom = max(max_pct / 100 * value - acct["open_risk"], 0.0)
    budget = min(per_cap, headroom)
    cash = max(acct["available_cash"], 0.0)
    out = {}
    for t in tickers:
        c = tl.latest_close(cfg, t, cfg.get("index"))
        atr_pct = float(snap.at[t, "atr_pct"]) if (t in snap.index and "atr_pct" in snap.columns) else None
        if c is None or atr_pct is None or not atr_pct > 0 or not math.isfinite(atr_pct):
            out[t] = {"fits": None, "reason": "no price or ATR stored"}
            continue
        price = c["close"]
        rps = stop_atr * atr_pct * price                  # risk per share
        n_risk = int(budget // rps) if value > 0 else 0
        n_cash = int(cash // price)
        shares = max(min(n_risk, n_cash), 0)
        reason = None
        if shares < 1:
            if value <= 0:
                reason = "Account Value is $0 or less"
            elif rps > per_cap:
                reason = "one share risks more than the per-trade limit"
            elif headroom < rps:
                reason = "no room under the max open risk"
            else:
                reason = "not enough Available Cash for one share"
        out[t] = {"fits": shares >= 1, "reason": reason, "price": price, "date": c["date"],
                  "stop": price - rps, "risk_per_share": rps, "shares": shares, "cost": shares * price,
                  "risk": shares * rps, "limited_by": ("cash" if n_cash < n_risk else
                                                       ("open risk" if headroom < per_cap else "per-trade limit")) if shares else None}
    return {"account": {"account_value": value, "available_cash": acct["available_cash"], "open_risk": acct["open_risk"],
                        "per_trade_cap": per_cap, "headroom": headroom},
            "stop_atr": stop_atr, "stocks": out}
