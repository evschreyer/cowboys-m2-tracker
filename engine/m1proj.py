"""Projections for the focus team's remaining games against M1 teams (dashboard "vs M1" tab).

Per game: win probability from the cross-division model (engine/xdiv.py), the same odds the game log shows
as "pre-game", plus a range for how unsure the two strength ratings are and an average score.
Per series and for the season: a simulation in which a rating error carries over from game to game
(if OSU is really better than rated, it is better in all of them), so sweeps and swept series are more
likely than multiplying single-game odds would say.

Not in the odds: OSU's habit of beating them. Tested on 182 M1-M2 games by other M2 teams, how far a team had
beaten the model against M1 so far told us nothing about its next M1 game (slope 0.03, 95% -0.15 to 0.18).
"""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

from engine.allgames import XGame, parse_team
from engine.engine import FINAL_STATUSES, FORFEIT_STATUSES
from engine.xdiv import FITTED, SeasonModel, p_home_win, solve_strength

SIMS = 40000
Z80 = 1.2816
TOTAL_W = 0.25        # weight on the two teams' scoring tendencies (best of 0/.25/.5/.75/1 on 179 M1-M2 games)
TOTAL_K = 8           # games of league-average scoring mixed into each team's tendency
SCENARIO_MARGIN = 2   # goals, for the "rank after the series" scenarios
OFF = set(FORFEIT_STATUSES) | {"Postponed", "Suspended", "Cancelled", "Canceled"}


def _phi(z: float) -> float:
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def rating_sd(gp: int) -> float:
    return FITTED.sigma / math.sqrt(gp + FITTED.k)


def upcoming(feed: list[dict], focus: str, excluded: set[str], played: set[str]) -> list[dict]:
    """Focus-team games vs M1 teams that aren't over (feed rows -> small dicts), in date order."""
    out = []
    for g in feed:
        gid = str(g["id"])
        (hd, h), (ad, a) = parse_team(g["home_team_name"]), parse_team(g["visiting_team_name"])
        if gid in excluded or gid in played or not hd or not ad or "TBD" in (h, a):
            continue
        home, away = f"M{hd} {h}", f"M{ad} {a}"
        if focus not in (home, away) or {hd, ad} != {1, 2}:
            continue
        if g["game_status"] in FINAL_STATUSES or g["game_status"] in OFF:
            continue
        out.append(dict(id=gid, date=g["date_played"], start=g.get("GameDateISO8601") if g.get("time_tbd") != "1" else None,
                        opp=away if home == focus else home, home=home == focus, venue=(g.get("venue_name") or "").strip()))
    return sorted(out, key=lambda x: (x["date"], x["id"]))


def scoring(games: list[XGame]) -> tuple[float, dict[str, float]]:
    """Average total goals in M1/M2 games, and each team's shrunken lean above or below it."""
    tot, n, t = 0, 0, defaultdict(lambda: [0, 0])
    for g in games:
        if 3 in (g.hdiv, g.adiv):
            continue
        tot += g.hg + g.ag; n += 1
        for q in (g.home, g.away):
            t[q][0] += g.hg + g.ag; t[q][1] += 1
    mu = tot / n
    return mu, {q: (s + TOTAL_K * mu) / (c + TOTAL_K) - mu for q, (s, c) in t.items()}


def project(m: SeasonModel, feed: list[dict], focus: str, excluded: set[str], record: tuple[int, int, int]) -> dict:
    """{games, series, record}. `record` is the focus team's (w, l, t) vs M1 so far."""
    s, gp = m.final(), m.gp_before("2999-01-01")
    prior = lambda t: s.get(t, m.priors.get(t, m.div_prior.get(int(t[1]), 0.0)))
    todo = upcoming(feed, focus, excluded, {g.id for g in m.games})
    mu, lean = scoring(m.games)
    sd_f = rating_sd(gp.get(focus, 0))
    rows = []
    for g in todo:
        edge = FITTED.home_edge if g["home"] else -FITTED.home_edge
        margin = prior(focus) - prior(g["opp"]) - FITTED.gap_12 + edge
        sd_o = rating_sd(gp.get(g["opp"], 0))
        wide = Z80 * math.hypot(sd_f, sd_o)
        total = mu + TOTAL_W * (lean.get(focus, 0.0) + lean.get(g["opp"], 0.0))
        total = max(total, abs(margin) + 1)
        reg_w = 1 - _phi((0.5 - margin) / FITTED.sigma)
        reg_l = _phi((-0.5 - margin) / FITTED.sigma)
        rows.append(dict(g, margin=margin, sd_opp=sd_o, p=p_home_win(margin, FITTED.sigma),
                         p_lo=p_home_win(margin - wide, FITTED.sigma), p_hi=p_home_win(margin + wide, FITTED.sigma),
                         reg_w=reg_w, ot=1 - reg_w - reg_l, reg_l=reg_l,
                         gf=(total + margin) / 2, ga=(total - margin) / 2))

    # consecutive games against one opponent within four days = one series
    series: list[list[int]] = []
    for i, g in enumerate(rows):
        if series:
            last = rows[series[-1][-1]]
            if last["opp"] == g["opp"] and last["home"] == g["home"] and \
                    (np.datetime64(g["date"]) - np.datetime64(last["date"])).astype(int) <= 4:
                series[-1].append(i)
                continue
        series.append([i])

    wins = np.zeros((len(rows), SIMS), dtype=bool)
    rng = np.random.default_rng(11)
    err_f = rng.normal(0, sd_f, SIMS)
    err_o = {t: rng.normal(0, rating_sd(gp.get(t, 0)), SIMS) for t in sorted({g["opp"] for g in rows})}
    for i, g in enumerate(rows):
        game_sd = math.sqrt(max(1.0, FITTED.sigma ** 2 - sd_f ** 2 - g["sd_opp"] ** 2))
        x = g["margin"] + err_f - err_o[g["opp"]] + rng.normal(0, game_sd, SIMS)
        wins[i] = np.where(np.abs(x) < 0.5, rng.random(SIMS) < 0.5, x > 0)

    def rank_after(idx: list[int], w: int) -> int:
        """Focus team's shared-scale rank among M1 teams if it wins w of these games, each by two goals."""
        extra = []
        for j, i in enumerate(idx):
            g, won = rows[i], j < w
            us, them = (3 + SCENARIO_MARGIN, 3) if won else (3, 3 + SCENARIO_MARGIN)
            h, a, hg, ag = (focus, g["opp"], us, them) if g["home"] else (g["opp"], focus, them, us)
            extra.append(XGame(f"sim{i}", m.season, g["date"], h, a, int(h[1]), int(a[1]), hg, ag, False, False))
        f = solve_strength(m.games + extra, m.priors, m.div_prior, m.p)
        return 1 + sum(f[t] + FITTED.gap_12 > f[focus] for t in f if t.startswith("M1 ") and gp.get(t, 0) >= 3)

    out_series = []
    for k, idx in enumerate(series):
        c = wins[idx].sum(axis=0)
        outs = [dict(wins=w, p=float((c == w).mean())) for w in range(len(idx), -1, -1)]
        if k == 0:
            for o in outs:
                o["rank_after"] = rank_after(idx, o["wins"])
        out_series.append(dict(opp=rows[idx[0]]["opp"], home=rows[idx[0]]["home"], games=[rows[i]["id"] for i in idx], outcomes=outs))

    w0, l0, t0 = record
    n = len(rows)
    c = wins.sum(axis=0) if n else np.zeros(SIMS, dtype=int)
    dist = [dict(w=w0 + k, l=l0 + n - k, p=float((c == k).mean())) for k in range(n + 1)]
    srt = np.sort(c)
    return dict(games=rows, series=out_series,
                record=dict(w=w0, l=l0, t=t0, left=n, exp_w=w0 + sum(g["p"] for g in rows), dist=dist,
                            lo=w0 + int(srt[int(.10 * (SIMS - 1))]), hi=w0 + int(srt[int(.90 * (SIMS - 1))])))
