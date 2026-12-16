"""Engine parity: engine/engine.py vs engine/engine.js on the same games (plain and anchored modes).

Usage: python3 tests/parity.py        (needs node)
Writes tests/parity_2025-26.json (also used by tests/parity.html) and tests/parity_anchor_2026-27.json,
then runs tests/parity.mjs, which fails if any team's numbers differ by more than 1e-6.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "scripts")]

from engine.engine import games_from_feed, load_feed, solve  # noqa: E402
from official import load_anchor, releases  # noqa: E402

FIELDS = ("gp", "w", "l", "t", "otw", "otl", "gmperf", "sched", "total", "otadj", "raw", "awp")


def fixture(path: str, games, anchor=None) -> None:
    res = solve(games, anchor=anchor)
    out = dict(anchor=anchor,
               games=[dict(id=g.id, date=g.date, home=g.home, away=g.away, hg=g.hg, ag=g.ag, ot=g.ot, so=g.so, tie=g.tie)
                      for g in games],
               python={t: {f: getattr(r, f) for f in FIELDS} for t, r in res.items()})
    with open(path, "w") as f:
        json.dump(out, f, separators=(",", ":"))


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    g25, _ = games_from_feed(load_feed(os.path.join(ROOT, "data/feeds/season60.json")), "2026-02-08")
    fixture(os.path.join(here, "parity_2025-26.json"), g25)
    with open(os.path.join(ROOT, "data/overrides_2026-27.json")) as f:
        ov = json.load(f)
    with open(os.path.join(ROOT, "data/regions_2026-27.json")) as f:
        names = list(json.load(f)["regions"])
    g26, _ = games_from_feed(load_feed(os.path.join(ROOT, "data/feeds/season73.json")), "9999-12-31", ov)
    anchor = load_anchor("2026-27", releases("2026-27")[-1]["thru"], names, g26)
    fixture(os.path.join(here, "parity_anchor_2026-27.json"), g26, anchor)
    sys.exit(subprocess.call(["node", os.path.join(here, "parity.mjs")]))


if __name__ == "__main__":
    main()
