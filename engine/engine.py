"""ACHA Men's Division 2 ranking engine (reconstruction).

Reference implementation. engine/engine.js must produce identical numbers.

Formula, validated against the official 2025-26 ACHA raw-data and full-ranking files:
    GD          = clamp(goals_for - goals_against, -CAP, CAP)    CAP = 7
    GmPerf      = mean(GD) over M2-vs-M2 games
    Sched       = mean(Total of opponents)
    Total       = GmPerf + Sched            solved iteratively; GP-weighted mean pinned at START = 7.0
    OTAdj       = 0.5 * OTL / GP            added after convergence (does not feed opponents' Sched)
    RawRating   = Total + OTAdj
    AWP         = 0.8 * W / (W + L)
    FinalRating = RawRating + AWP - Penalty
Ranked by FinalRating within region. Forfeits are excluded from the math (ACHA Manual Part Five
Art. IV Sec. 5 applies the penalty post-calculation instead). League-playoff OT games count as ties (Sec. 3C).

Anchored mode (solve(..., anchor=...)), the dashboard default once ACHA has published a release:
ACHA compiles from its own score reports, which differ from HockeyTech (stuck games, duplicates, late
entries). So each team's games through the release cutoff are taken from the official raw data, and
HockeyTech supplies only the games after it:
    n_i T_i = n_A*T_A  +  c_i * sum_{our games <= cutoff} (T_opp - T_A_opp)  +  GD_new + sum_{new games} T_opp
    c_i     = n_A / (our games <= cutoff against anchored teams)
T_A is the official Total - OTAdj. Our pre-cutoff opponent list only carries *changes* in the opponents'
ratings, scaled to ACHA's game count, so at the cutoff the solution is the official release.
Backtest (scripts/backtest_anchor.py): exact top-20 positions 46 -> 62 of 80 per release.
"""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field, asdict

CAP = 7
START = 7.0
OT_ADJ = 0.5
AWP_WEIGHT = 0.8
MIN_GP_RANKED = 1  # 2026-27 official full rankings rank 0-1 and 1-1 teams (UCLA 1-1 was #17 West in R1)
PENALTY_PER_FORFEIT = 0.25

FINAL_STATUSES = ("Final", "Final OT", "Final OT2", "Final SO", "Unofficial Final")
FORFEIT_STATUSES = ("Home Forfeit", "Visiting Forfeit")


@dataclass
class Game:
    id: str
    date: str
    home: str
    away: str
    hg: int
    ag: int
    ot: bool = False
    so: bool = False
    tie: bool = False  # forced tie (league-playoff OT rule)

    def gd_home(self, cap: int = CAP) -> float:
        if self.tie:
            return 0.0
        return float(max(-cap, min(cap, self.hg - self.ag)))


@dataclass
class TeamRating:
    team: str
    gp: int = 0
    w: int = 0
    l: int = 0
    t: int = 0
    otw: int = 0
    otl: int = 0
    gf: int = 0
    ga: int = 0
    gmperf: float = 0.0
    sched: float = 0.0
    total: float = 0.0
    otadj: float = 0.0
    raw: float = 0.0
    awp: float = 0.0
    penalty: float = 0.0
    final: float = 0.0
    region: str | None = None
    rank: int | None = None
    status: str = "ranked"  # ranked | min_games | not_good_standing
    anchored: bool = False  # games through the anchor cutoff come from the official release
    opponents: list = field(default_factory=list)


def plausible_final(g: dict, today: str | None = None) -> bool:
    """Reject placeholder 'finals': games dated in the future, and 0-0 'Unofficial Final' entries
    (seen in 2026-27: JMU games marked Unofficial Final 0-0 weeks before they were played)."""
    import datetime as _dt
    today = today or _dt.date.today().isoformat()
    if g["date_played"] > today:
        return False
    if g["game_status"] == "Unofficial Final" and g["home_goal_count"] in ("0", 0) and g["visiting_goal_count"] in ("0", 0):
        return False
    return True


def m2_name(feed_name: str) -> str | None:
    return feed_name[4:].strip() if feed_name.startswith("MD2 ") else None


def load_feed(path: str) -> list[dict]:
    with open(path) as f:
        return json.load(f)["SiteKit"]["Schedule"]


def games_from_feed(schedule: list[dict], cutoff: str, overrides: dict | None = None,
                    start: str = "0000-00-00") -> tuple[list[Game], list[dict]]:
    """M2-vs-M2 completed games with start <= date <= cutoff (ISO dates).

    Returns (games, forfeits). Overrides keys used here:
      exclude_game_ids [id], score_fixes {id: {"hg","ag"}}, tie_game_ids [id],
      add_games [{id,date,home,away,hg,ag,ot,so}], aliases {feed_name: canonical}.
    """
    ov = overrides or {}
    alias = ov.get("aliases", {})
    excl = set(map(str, ov.get("exclude_game_ids", [])))
    fixes = {str(k): v for k, v in ov.get("score_fixes", {}).items()}
    ties = set(map(str, ov.get("tie_game_ids", [])))
    games, forfeits = [], []
    for g in schedule:
        h, a = m2_name(g["home_team_name"]), m2_name(g["visiting_team_name"])
        if not h or not a or not (start <= g["date_played"] <= cutoff):
            continue
        h, a = alias.get(h, h), alias.get(a, a)
        gid, st = str(g["id"]), g["game_status"]
        if gid in excl:
            continue
        if st in FORFEIT_STATUSES:
            forfeiter = h if st == "Home Forfeit" else a
            forfeits.append({"id": gid, "date": g["date_played"], "home": h, "away": a, "forfeiter": forfeiter})
            continue
        if st not in FINAL_STATUSES and gid not in fixes:
            continue
        if gid not in fixes and not plausible_final(g):
            continue
        hg, ag = int(g["home_goal_count"]), int(g["visiting_goal_count"])
        if gid in fixes:
            hg, ag = int(fixes[gid]["hg"]), int(fixes[gid]["ag"])
        so = g.get("shootout", "0") != "0" or "SO" in st
        ot = so or g.get("overtime", "0") != "0" or "OT" in st
        games.append(Game(gid, g["date_played"], h, a, hg, ag, ot, so, gid in ties))
    for x in ov.get("add_games", []):
        if x.get("date", "") <= cutoff:
            games.append(Game(str(x["id"]), x["date"], x["home"], x["away"], int(x["hg"]), int(x["ag"]),
                              bool(x.get("ot")), bool(x.get("so")), bool(x.get("tie"))))
    return games, forfeits


def solve(games: list[Game], cap: int = CAP, start: float = START, tol: float = 1e-10,
          max_iter: int = 100000, anchor: dict | None = None) -> dict[str, TeamRating]:
    """Compute ratings. Damped Jacobi iteration: same fixed point and same GP-weighted mean
    as the plain recursion, but it also converges on bipartite (early-season) schedules.
    anchor: {"through": date, "teams": {team: {gp, w, l, t, otw, otl, gd, ta}}} (see anchor_from_official)."""
    if anchor and anchor.get("teams"):
        return _solve_anchored(games, anchor, cap, start, tol, max_iter)
    teams: dict[str, TeamRating] = {}
    gd_sum = defaultdict(float)
    for g in games:
        d = g.gd_home(cap)
        for me, opp, dd, gf, ga in ((g.home, g.away, d, g.hg, g.ag), (g.away, g.home, -d, g.ag, g.hg)):
            r = teams.setdefault(me, TeamRating(me))
            r.gp += 1
            r.gf += gf
            r.ga += ga
            r.opponents.append(opp)
            gd_sum[me] += dd
            if g.tie or dd == 0:
                r.t += 1
            elif dd > 0:
                r.w += 1
                r.otw += g.ot
            else:
                r.l += 1
                r.otl += g.ot
    for r in teams.values():
        r.gmperf = gd_sum[r.team] / r.gp
    R = {t: start for t in teams}
    for _ in range(max_iter):
        new = {}
        delta = 0.0
        for t, r in teams.items():
            target = r.gmperf + sum(R[o] for o in r.opponents) / r.gp
            v = 0.5 * R[t] + 0.5 * target
            delta = max(delta, abs(v - R[t]))
            new[t] = v
        R = new
        if delta < tol:
            break
    for t, r in teams.items():
        r.total = R[t]
        r.sched = sum(R[o] for o in r.opponents) / r.gp
        r.otadj = OT_ADJ * r.otl / r.gp
        r.raw = r.total + r.otadj
        r.awp = AWP_WEIGHT * r.w / (r.w + r.l) if (r.w + r.l) else 0.0
    return teams


def anchor_from_official(rows: dict[str, dict], label: str, through: str) -> dict:
    """Official raw-data rows already keyed by our team names -> the anchor solve() takes.
    ta = Total - OTAdj (what opponents' Sched averages); gd = GmPerf * GP (rounded to 0.1 per game by ACHA)."""
    teams = {}
    for t, r in rows.items():
        gp = r["W"] + r["L"] + r["T"]
        if gp == 0:
            continue
        teams[t] = dict(gp=gp, w=r["W"], l=r["L"], t=r["T"], otw=r["OTW"], otl=r["OTL"],
                        gd=round(r["GmPerf"] * gp, 4), ta=round(r["Total"] - r["OTAdj"], 4))
    return dict(label=label, through=through, teams=teams)


def _solve_anchored(games: list[Game], anchor: dict, cap: int, start: float, tol: float,
                    max_iter: int) -> dict[str, TeamRating]:
    A, cut = anchor["teams"], anchor["through"]
    teams: dict[str, TeamRating] = {}
    pre, post = defaultdict(list), defaultdict(list)  # opponent lists
    gd_post, gd_all = defaultdict(float), defaultdict(float)
    rec = defaultdict(lambda: [0, 0, 0, 0, 0])  # post-cutoff W L T OTW OTL (all games for unanchored teams)
    for t in A:
        teams[t] = TeamRating(t, anchored=True)
    for g in games:
        d = g.gd_home(cap)
        is_post = g.date > cut
        for me, opp, dd, gf, ga in ((g.home, g.away, d, g.hg, g.ag), (g.away, g.home, -d, g.ag, g.hg)):
            r = teams.setdefault(me, TeamRating(me))
            r.gf += gf
            r.ga += ga
            r.opponents.append(opp)
            gd_all[me] += dd
            if is_post:
                post[me].append(opp)
                gd_post[me] += dd
            else:
                pre[me].append(opp)
            if is_post or me not in A:
                x = rec[me]
                if g.tie or dd == 0:
                    x[2] += 1
                elif dd > 0:
                    x[0] += 1
                    x[3] += g.ot
                else:
                    x[1] += 1
                    x[4] += g.ot
    names = sorted(teams)
    # per-team linear update: R_i <- (const_i + c_i * sum(pre R) + sum(post R)) / n_i
    rows = {}
    for t in names:
        if t in A:
            a = A[t]
            pa = [o for o in pre[t] if o in A]
            c = a["gp"] / len(pa) if pa else 0.0
            n = a["gp"] + len(post[t])
            const = a["gp"] * a["ta"] - c * sum(A[o]["ta"] for o in pa) + gd_post[t]
            rows[t] = (n, const, c, pa, post[t])
        else:
            n = len(pre[t]) + len(post[t])
            rows[t] = (n, gd_all[t], 1.0, pre[t], post[t])
    R = {t: (A[t]["ta"] if t in A else start) for t in names}
    wsum = sum(rows[t][0] for t in names)
    for _ in range(max_iter):
        new = {}
        for t in names:
            n, const, c, pa, po = rows[t]
            target = (const + c * sum(R[o] for o in pa) + sum(R[o] for o in po)) / n
            new[t] = 0.5 * R[t] + 0.5 * target
        shift = start - sum(rows[t][0] * new[t] for t in names) / wsum  # ACHA pins its GP-weighted mean at 7.0
        delta = 0.0
        for t in names:
            v = new[t] + shift
            delta = max(delta, abs(v - R[t]))
            R[t] = v
        if delta < tol:
            break
    for t in names:
        r, n, x = teams[t], rows[t][0], rec[t]
        a = A.get(t, dict(gp=0, w=0, l=0, t=0, otw=0, otl=0, gd=0.0))
        r.gp = n
        r.w, r.l, r.t, r.otw, r.otl = a["w"] + x[0], a["l"] + x[1], a["t"] + x[2], a["otw"] + x[3], a["otl"] + x[4]
        r.gmperf = (a["gd"] + gd_post[t]) / n if t in A else gd_all[t] / n
        r.total = R[t]
        r.sched = r.total - r.gmperf
        r.otadj = OT_ADJ * r.otl / n
        r.raw = r.total + r.otadj
        r.awp = AWP_WEIGHT * r.w / (r.w + r.l) if (r.w + r.l) else 0.0
    return teams


def rank(teams: dict[str, TeamRating], regions: dict[str, str], penalties: dict[str, float] | None = None,
         not_good_standing: set[str] | None = None, min_gp: int = MIN_GP_RANKED) -> dict[str, list[TeamRating]]:
    """Apply penalties, assign regions, rank within region.
    Tiebreak order: Final, Raw, Sched (ACHA 2024 article cites SOS as 3rd criterion)."""
    penalties = penalties or {}
    ngs = not_good_standing or set()
    out: dict[str, list[TeamRating]] = defaultdict(list)
    for t, r in teams.items():
        r.penalty = penalties.get(t, 0.0)
        r.final = r.raw + r.awp - r.penalty
        r.region = regions.get(t)
        r.status = "not_good_standing" if t in ngs else ("min_games" if r.gp < min_gp else "ranked")
        out[r.region or "Unassigned"].append(r)
    for reg, lst in out.items():
        lst.sort(key=lambda r: (r.status != "ranked", -r.final, -r.raw, -r.sched))
        n = 0
        for r in lst:
            if r.status == "ranked":
                n += 1
                r.rank = n
            else:
                r.rank = None
    return dict(out)


def components(teams: dict[str, TeamRating]) -> dict[str, int]:
    """Connected groups of the schedule graph (0 = largest). Ratings are only comparable
    within a group; each group's GP-weighted mean is pinned at START independently."""
    comp: dict[str, int] = {}
    groups = []
    for t in teams:
        if t in comp:
            continue
        stack, members = [t], []
        comp[t] = -1
        while stack:
            x = stack.pop()
            members.append(x)
            for o in teams[x].opponents:
                if o not in comp:
                    comp[o] = -1
                    stack.append(o)
        groups.append(members)
    groups.sort(key=len, reverse=True)
    for i, g in enumerate(groups):
        for t in g:
            comp[t] = i
    return comp


def forfeit_penalties(forfeits: list[dict]) -> dict[str, float]:
    """Suggested penalties: 0.25 per forfeited game (ineligible-player cases need manual entry)."""
    p = defaultdict(float)
    for f in forfeits:
        p[f["forfeiter"]] += PENALTY_PER_FORFEIT
    return dict(p)


def to_dict(r: TeamRating) -> dict:
    d = asdict(r)
    d.pop("opponents")
    return d
