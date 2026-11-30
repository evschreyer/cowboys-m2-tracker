"""Backtest the anchored model: anchor on official release A, add feed games after A's cutoff, predict release B.

Usage: python3 scripts/backtest_anchor.py [--season 2025-26|2026-27]
Compares, for every consecutive pair of official releases:
  plain     the engine on HockeyTech scores alone (what the dashboard did before 2026-11-29)
  anchored  solve(..., anchor=release A), the dashboard default since then
Metrics against release B: Total MAE, W-L-T match rate, top 2 / top 16 sets and exact top-20 positions per region
(ordered by Total + AWP, so penalties do not enter).

Caveat: the plain engine here sees the feed as it is today, more complete than it was the week B came out,
so the live gap between the two models is larger than this shows.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import statistics
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "scripts")]

from engine.engine import anchor_from_official, games_from_feed, load_feed, solve  # noqa: E402
from official import RELEASES, map_official, parse_raw_pdf, raw_file  # noqa: E402

FEEDS = {"2025-26": "season60", "2026-27": "season73"}
REGIONS = ("Northeast", "Southeast", "Central", "West")


def metrics(pred: dict, off: dict) -> dict:
    d = [pred[t].raw - r["Total"] for t, r in off.items() if t in pred and pred[t].gp]
    rec = sum(1 for t, r in off.items() if t in pred and (pred[t].w, pred[t].l, pred[t].t) == (r["W"], r["L"], r["T"]))
    fo = lambda t: off[t]["Total"] + (0.8 * off[t]["W"] / (off[t]["W"] + off[t]["L"]) if off[t]["W"] + off[t]["L"] else 0)
    fp = lambda t: pred[t].raw + pred[t].awp if t in pred and pred[t].gp else -99.0
    top2 = set16 = ex20 = 0
    for reg in REGIONS:
        ts = [t for t, r in off.items() if r["region"] == reg and r["rank"] is not None]
        o, p = sorted(ts, key=lambda t: -fo(t)), sorted(ts, key=lambda t: -fp(t))
        top2 += len(set(o[:2]) & set(p[:2]))
        set16 += len(set(o[:16]) & set(p[:16]))
        ex20 += sum(o[i] == p[i] for i in range(min(20, len(o))))
    return dict(mae=statistics.mean(map(abs, d)), rec=rec / len(off), top2=top2, set16=set16, ex20=ex20)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--season", action="append", help="default: every season with 2+ releases")
    args = ap.parse_args()
    seasons = args.season or [s for s in RELEASES if len(RELEASES[s]) > 1]
    allm = {"plain": [], "anchored": []}
    print(f"{'pair':16} {'model':9} {'MAE':>6} {'rec%':>5} {'top2':>5} {'top16':>6} {'exact20':>8}")
    for season in seasons:
        feed = load_feed(os.path.join(ROOT, f"data/feeds/{FEEDS[season]}.json"))
        ovp = os.path.join(ROOT, f"data/overrides_{season}.json")
        ov = json.load(open(ovp)) if os.path.exists(ovp) else {}
        rel = RELEASES[season]
        for (a, ca), (b, cb) in zip(rel, rel[1:]):
            games, _ = games_from_feed(feed, cb, ov)
            plain = solve(games)
            names = sorted(set(plain))
            off_a = map_official(parse_raw_pdf(raw_file(season, a)), names)
            off_b = map_official(parse_raw_pdf(raw_file(season, b)), names)
            anch = solve(games, anchor=anchor_from_official(off_a, a, ca))
            for k, p in (("plain", plain), ("anchored", anch)):
                m = metrics(p, off_b)
                allm[k].append(m)
                print(f"{season} {a}->{b:4} {k:9} {m['mae']:6.3f} {100 * m['rec']:4.0f}% {m['top2']:3d}/8 "
                      f"{m['set16']:3d}/64 {m['ex20']:5d}/80")
    print()
    for k, v in allm.items():
        print(f"{'mean':16} {k:9} {statistics.mean(x['mae'] for x in v):6.3f} "
              f"{100 * statistics.mean(x['rec'] for x in v):4.0f}% {statistics.mean(x['top2'] for x in v):5.2f} "
              f"{statistics.mean(x['set16'] for x in v):6.1f} {statistics.mean(x['ex20'] for x in v):8.1f}")


if __name__ == "__main__":
    main()
