"""Draws a stock's candles with the swings and the support / resistance ZONES as of one day, so you can compare them
by eye with your own charts. Writes a self-contained HTML file; nothing is changed or fetched.

  python scripts/zone_check.py AAPL                          zones as of the last bar, last 180 bars
  python scripts/zone_check.py AAPL --asof 2025-06-02        zones as they were known at the close of that day
  python scripts/zone_check.py AAPL --asof 2025-06-02 --after 40     also show the 40 bars after, for context only

Green bands are support (below the price), red bands are resistance (above it). The label says how many swings
make up the zone and how many of those are broken levels that flipped side. Only zones near the price range of
the picture are drawn. Zones use only what was known at the close of the as-of day; the bars after it (if shown)
are for your eyes only. The printed table also shows the bounce setup (limit entry and stop) on that day, if any.
"""
from __future__ import annotations
import argparse
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from patternlab.swings import SWING_N, find_swings                      # noqa: E402
from patternlab.zones import ZONE_LINK_ATR, ZONE_STOP_BUFFER_ATR, stock_zone_setups, zones_asof  # noqa: E402
from swing_check import build_html, load_prices                         # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ticker")
    ap.add_argument("--index", default="sp500")
    ap.add_argument("--asof", default=None, help="date the zones are as of (default: the last bar)")
    ap.add_argument("--bars", type=int, default=180, help="bars to draw up to the as-of day")
    ap.add_argument("--after", type=int, default=0, help="extra bars after the as-of day, for context only")
    ap.add_argument("--near", type=int, default=4, help="how many of the nearest support and resistance zones to draw")
    a = ap.parse_args()
    tk = a.ticker.upper()
    df = load_prices(a.index, tk)
    t = len(df) - 1 if a.asof is None else int(df.index.searchsorted(pd.Timestamp(a.asof), side="right") - 1)
    if t < 0:
        sys.exit("As-of date is before the first bar.")
    z = zones_asof(df, t)
    start = max(0, t - a.bars + 1)
    end = min(len(df), t + 1 + a.after)
    view = df.iloc[start:end]
    hi = "adj_high" if "adj_high" in view.columns else "high"
    lo = "adj_low" if "adj_low" in view.columns else "low"
    pmin, pmax = view[lo].min(), view[hi].max()
    drawn = []
    for kind, col in (("support", "#2e7d32"), ("resistance", "#c62828")):
        for zlo, zhi, k, nf, fp in z[kind][:a.near]:
            if zhi >= pmin and zlo <= pmax:
                drawn.append((zlo, zhi, f"{kind[0].upper()}: {k} swing{'s' if k != 1 else ''}" + (f", {nf} flipped" if nf else ""),
                              col, max(0, fp - start)))
    swings = find_swings(df, SWING_N)
    sw = swings[(swings["pos"] >= start) & (swings["pos"] < end)].copy()
    sw["pos"] -= start
    sw["confirm_pos"] -= start
    day = df.index[t].date()
    note = f"  |  zones as of {day} (levels linked within {ZONE_LINK_ATR} ATR)" + (f", showing {a.after} later bars" if a.after else "")
    out_dir = ROOT / "reports"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"zone_check_{tk}_{day}.html"
    out.write_text(build_html(view, sw, tk, "daily", SWING_N, zones=drawn, note=note), encoding="utf-8")
    print(f"{tk} as of {day}: {len(z['support'])} support and {len(z['resistance'])} resistance zones known; {len(drawn)} drawn (nearest {a.near} per side).")
    for zlo, zhi, label, *_ in sorted(drawn, key=lambda r: -r[1]):
        print(f"  {label:24} {zlo:10.2f} to {zhi:10.2f}")
    s = stock_zone_setups(df)
    for side, sg in (("long", 1), ("short", -1)):
        d = s[side]
        if pd.notna(d["entry"][t]):
            print(f"  {side} bounce setup: limit {sg * d['entry'][t]:.2f}, zone stop {sg * d['stop_zone'][t]:.2f} "
                  f"({ZONE_STOP_BUFFER_ATR} ATR beyond the zone), 2 ATR stop {sg * d['stop_atr'][t]:.2f}, zone of {int(d['n_swings'][t])} swing(s)")
        else:
            print(f"  {side} bounce setup: none")
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
