"""Draws a stock's candles with the detected swing highs and lows, so you can compare them by eye with
your own charts (Thinkorswim). Writes a self-contained HTML file; nothing is changed or fetched.

  python scripts/swing_check.py AAPL                     daily bars, last 252 (about 1 year)
  python scripts/swing_check.py AAPL --timeframe weekly  weekly bars, last 156 (about 3 years)
  python scripts/swing_check.py AAPL --timeframe monthly --bars 120
  python scripts/swing_check.py AAPL --bars 120 --n 3 --index sp500

Triangles mark the pivot bar: red down-triangle above a swing high, green up-triangle below a swing low.
A small grey tick on the bar n bars later shows when the swing became known (never earlier).
Hover a triangle for the date, price and swing size in ATR units.
"""
from __future__ import annotations
import argparse
import sys
from html import escape
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from patternlab.config import index_data_dir, read_raw_config      # noqa: E402
from patternlab.swings import SWING_N, find_swings, resample_ohlc  # noqa: E402

DEFAULT_BARS = {"daily": 252, "weekly": 156, "monthly": 120}


def load_prices(index: str, ticker: str) -> pd.DataFrame:
    cfg = read_raw_config()
    cfg["index"] = index
    path = index_data_dir(cfg, "raw") / f"{ticker}.parquet"
    if not path.exists():
        sys.exit(f"No price file for {ticker} in {index}: {path}")
    return pd.read_parquet(path)


def build_html(df: pd.DataFrame, swings: pd.DataFrame, ticker: str, timeframe: str, n: int,
               zones: list | None = None, note: str = "") -> str:
    hi = "adj_high" if "adj_high" in df.columns else "high"
    lo = "adj_low" if "adj_low" in df.columns else "low"
    op = "adj_open" if "adj_open" in df.columns else "open"
    cl = "adj_close" if "adj_close" in df.columns else "close"
    m = len(df)
    W, H, L, R, T, B = 1400, 640, 60, 20, 30, 40
    pmax, pmin = df[hi].max(), df[lo].min()
    pad = (pmax - pmin) * 0.04
    pmax, pmin = pmax + pad, pmin - pad
    xs = lambda i: L + (i + 0.5) * (W - L - R) / m
    ys = lambda p: T + (pmax - p) / (pmax - pmin) * (H - T - B)
    cw = max(1.0, (W - L - R) / m * 0.6)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" font-family="sans-serif" font-size="11">',
             f'<rect width="{W}" height="{H}" fill="white"/>']
    for k in range(6):                                           # price grid
        p = pmin + (pmax - pmin) * k / 5
        parts.append(f'<line x1="{L}" x2="{W - R}" y1="{ys(p):.1f}" y2="{ys(p):.1f}" stroke="#eee"/>'
                     f'<text x="4" y="{ys(p) + 4:.1f}" fill="#666">{p:,.2f}</text>')
    step = max(1, m // 10)
    for i in range(0, m, step):                                  # date labels
        parts.append(f'<text x="{xs(i) - 22:.1f}" y="{H - 12}" fill="#666">{df.index[i].date()}</text>')
    for zlo, zhi, zlabel, zcol, zstart in (zones or []):         # support / resistance zones (zone_check.py)
        x0 = xs(min(max(0, zstart), m - 1))
        top, bot = ys(min(zhi, pmax)), ys(max(zlo, pmin))
        if bot - top < 1.5:                                      # a lone level is a line
            parts.append(f'<line x1="{x0:.1f}" x2="{W - R}" y1="{(top + bot) / 2:.1f}" y2="{(top + bot) / 2:.1f}" stroke="{zcol}" stroke-opacity="0.7" stroke-dasharray="6,3"/>')
        else:
            parts.append(f'<rect x="{x0:.1f}" y="{top:.1f}" width="{W - R - x0:.1f}" height="{bot - top:.1f}" fill="{zcol}" fill-opacity="0.15" stroke="{zcol}" stroke-opacity="0.5"/>')
        parts.append(f'<text x="{W - R - 4}" y="{top - 2:.1f}" text-anchor="end" fill="{zcol}" font-size="10">{escape(zlabel)}</text>')
    for i in range(m):                                           # candles
        o, h, l, c = df[op].iat[i], df[hi].iat[i], df[lo].iat[i], df[cl].iat[i]
        col = "#2e7d32" if c >= o else "#c62828"
        x = xs(i)
        parts.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{ys(h):.1f}" y2="{ys(l):.1f}" stroke="{col}"/>')
        y1, y2 = sorted((ys(o), ys(c)))
        parts.append(f'<rect x="{x - cw / 2:.1f}" y="{y1:.1f}" width="{cw:.1f}" height="{max(1.0, y2 - y1):.1f}" fill="{col}"/>')
    shown = 0
    for r in swings.itertuples():
        if not (0 <= r.pos < m):
            continue
        shown += 1
        x = xs(r.pos)
        tip = escape(f"{r.kind} {r.date.date()}  price {r.price:,.2f}  size {r.size_atr:.1f} ATR  known {r.confirm_date.date()}"
                     if pd.notna(r.size_atr) else f"{r.kind} {r.date.date()}  price {r.price:,.2f}  known {r.confirm_date.date()}")
        if r.kind == "high":
            y = ys(r.price) - 6
            parts.append(f'<polygon points="{x - 5:.1f},{y - 8:.1f} {x + 5:.1f},{y - 8:.1f} {x:.1f},{y:.1f}" fill="#b71c1c"><title>{tip}</title></polygon>')
        else:
            y = ys(r.price) + 6
            parts.append(f'<polygon points="{x - 5:.1f},{y + 8:.1f} {x + 5:.1f},{y + 8:.1f} {x:.1f},{y:.1f}" fill="#1b5e20"><title>{tip}</title></polygon>')
        if r.confirm_pos < m:
            xc = xs(r.confirm_pos)
            yc = H - B + 4
            parts.append(f'<line x1="{xc:.1f}" x2="{xc:.1f}" y1="{yc}" y2="{yc + 6}" stroke="#999"/>')
    title = f"{ticker} {timeframe}, {m} bars, swings need {n} bars on each side ({shown} shown)"
    title += note
    parts.append(f'<text x="{L}" y="18" font-size="14" font-weight="bold">{escape(title)}</text></svg>')
    return ("<!doctype html><meta charset='utf-8'><title>swing check</title><body style='margin:12px'>"
            + "".join(parts) + "<p style='font-family:sans-serif;font-size:12px'>Red down-triangle = swing high, green up-triangle = "
            "swing low (placed at the pivot bar). Grey tick at the bottom = the bar on which that swing became known.</p>")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ticker")
    ap.add_argument("--index", default="sp500")
    ap.add_argument("--timeframe", choices=["daily", "weekly", "monthly"], default="daily")
    ap.add_argument("--bars", type=int, default=None, help="how many recent bars to draw")
    ap.add_argument("--n", type=int, default=SWING_N, help="bars on each side of a swing (default 3)")
    a = ap.parse_args()
    raw = load_prices(a.index, a.ticker.upper())
    df = raw if a.timeframe == "daily" else resample_ohlc(raw, "W" if a.timeframe == "weekly" else "M")
    swings = find_swings(df, a.n)                    # found on the full history, so swings near the left edge are right
    bars = a.bars or DEFAULT_BARS[a.timeframe]
    start = max(0, len(df) - bars)
    view = df.iloc[start:]
    sw = swings[swings["pos"] >= start].copy()
    sw["pos"] = sw["pos"] - start
    sw["confirm_pos"] = sw["confirm_pos"] - start
    out_dir = ROOT / "reports"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"swing_check_{a.ticker.upper()}_{a.timeframe}.html"
    out.write_text(build_html(view, sw, a.ticker.upper(), a.timeframe, a.n), encoding="utf-8")
    print(f"{len(sw)} swings in the last {len(view)} {a.timeframe} bars ({(sw.kind == 'high').sum()} highs, "
          f"{(sw.kind == 'low').sum()} lows). Wrote {out}")


if __name__ == "__main__":
    main()
