"""Parse ACHA official M2 releases, map their team names to ours, and load the dashboard anchor."""
from __future__ import annotations

import difflib
import json
import os
import re

import pypdf

REGIONS = ("Northeast", "Southeast", "Central", "West")
# 2025-26: "  2,Niagara University____ 23  1  0  2  0,   3.9,   7.5,   0.00 11.37, 12.33 ,  N"
# 2026-27: "  2,Bentley University____,  9,  2,  0  0  0,   2.4,   9.1,   0.00, 11.45, 12.04 ,  N"
#          (extra commas, "*" rank for teams not in good standing, underscores sometimes split by a space)
ROW = re.compile(
    r"^\s*(-|\*|\d+)\s*,(.+?)_[_ ]*,?\s*(\d+)\s*,?\s*(\d+)\s*,?\s*(\d+)\s+(\d+)\s+(\d+),\s*(-?\s*[\d.]+),\s*(-?\s*[\d.]+),"
    r"\s*(-?\s*[\d.]+)\s*,?\s*(-?\s*[\d.]+)\s*,")

# Official-name -> feed-name exceptions that fuzzy matching gets wrong.
MANUAL_ALIASES: dict[str, str] = {
    "Buffalo": "University at Buffalo",          # M1 computer PDFs use short names
    "Navy": "United States Naval Academy",
}


def raw_text(path: str) -> str:
    """Text of an ACHA raw-data file: PDF, or DOCX (2026-27 R1 was posted as Word), one line per row."""
    if path.lower().endswith(".docx"):
        import html
        import zipfile
        xml = zipfile.ZipFile(path).read("word/document.xml").decode("utf-8")
        paras = re.findall(r"<w:p[ >].*?</w:p>", xml, flags=re.S)
        lines = []
        for p in paras:
            s = "".join(re.findall(r"<w:t(?: [^>]*)?>(.*?)</w:t>", p, flags=re.S))
            while html.unescape(s) != s:  # ACHA's docx double-escapes: "Texas A&amp;amp;M"
                s = html.unescape(s)
            lines.append(s)
        return "\n".join(lines)
    return "\n".join(p.extract_text() for p in pypdf.PdfReader(path).pages)


def parse_raw_pdf(path: str) -> dict[str, dict]:
    """Raw-data file (PDF or DOCX) -> {official name: {region, rank, W, L, T, OTW, OTL, GmPerf, Sched, OTAdj, Total}}."""
    text = raw_text(path)
    rows, region = {}, None
    for line in text.splitlines():
        s = line.strip()
        if s in REGIONS:
            region = s
            continue
        m = ROW.match(line)
        if not m:
            continue
        g = m.groups()
        num = lambda x: float(x.replace(" ", ""))
        rows[re.sub(r"[\s,_\\]+$", "", g[1])] = dict(region=region, rank=None if g[0] in "-*" else int(g[0]),
                                  W=int(g[2]), L=int(g[3]), T=int(g[4]), OTW=int(g[5]), OTL=int(g[6]),
                                  GmPerf=num(g[7]), Sched=num(g[8]), OTAdj=num(g[9]), Total=num(g[10]))
    return rows


# Raw and Final can print as whole numbers ("34 Bryant University * 3 6 0.267 5 5.267")
FULL_ROW = re.compile(r"^(?:(\d+)\s+)?(.+?)\s+(\d+)\s+(\d+)\s+(-?\d*\.\d+)\s+(-?\d*\.?\d+)\s+(?:(\d*\.?\d+)\s+)?(-?\d*\.?\d+)\s*$")


def clean_name(s: str) -> tuple[str, str]:
    s = (s or "").strip()
    flags = "".join(c for c in s if c in "*#")
    return re.sub(r"[\s*#]+$", "", re.sub(r"\s*[*#]+\s*", " ", s)).strip(), flags


def parse_full(path: str) -> dict[str, dict]:
    """Full-rankings file (PDF or XLSX) -> {official name: {region, rank, W, L, AWP, Raw, Penalty, Final, flags, below_min}}."""
    rows: dict[str, dict] = {}
    if path.lower().endswith(".xlsx"):
        import openpyxl
        wb = openpyxl.load_workbook(path, data_only=True)
        for ws in wb.worksheets:
            sheet_note = None if ws.title.lower().startswith("sheet") else ws.title
            region, below = None, None
            for r in ws.iter_rows(values_only=True):
                cells = [c for c in r]
                txt = " ".join(str(c) for c in cells if c is not None)
                m = re.search(r"(NORTHEAST|SOUTHEAST|CENTRAL|WEST) REGION", txt.upper())
                if m:
                    region, below = m.group(1).title(), None
                    continue
                low = txt.lower()
                if "minimum" in low:
                    below = "min_games"
                    continue
                if "good acha standing" in low:
                    below = "not_good_standing"
                    continue
                if "=" in txt and not any(isinstance(c, (int, float)) for c in cells):
                    continue
                # locate the team-name cell: first string cell that is not a header
                idx = next((i for i, c in enumerate(cells) if isinstance(c, str) and c.strip() and c.strip() not in ("Rank", "Team")), None)
                if idx is None:
                    continue
                nums = cells[idx + 1: idx + 7]
                if len(nums) < 6 or not isinstance(nums[0], (int, float)) or not isinstance(nums[1], (int, float)):
                    continue
                name, flags = clean_name(cells[idx])
                rk = cells[idx - 1] if idx > 0 and isinstance(cells[idx - 1], (int, float)) else None
                w, l, awp, raw, pen, fin = nums[:6]
                rows[name] = dict(region=region, rank=int(rk) if rk else None, W=int(w), L=int(l),
                                  AWP=float(awp or 0), Raw=float(raw), Penalty=float(pen or 0), Final=float(fin),
                                  flags=flags, below_min=below, sheet=sheet_note)
        return rows
    text = "\n".join(p.extract_text() for p in pypdf.PdfReader(path).pages)
    region = None
    for line in text.splitlines():
        s = line.strip()
        m = re.match(r"^(NORTHEAST|SOUTHEAST|CENTRAL|WEST) REGION", s.upper())
        if m:
            region = m.group(1).title()
            continue
        # "Did not meet minimum of recorded games" is a header above the unranked rows in 2025-26 and a caption
        # below them in 2026-27, and "* = Not in good ACHA standing" is only a legend (those teams are ranked
        # in place, flagged *). In both layouts the rows without a rank are the below-minimum group.
        if "minimum" in s.lower() or "good acha standing" in s.lower() or "eligible for postseason" in s.lower():
            continue
        m = FULL_ROW.match(s)
        if not m or s.startswith("Rank "):
            continue
        rk, name, w, l, awp, raw, pen, fin = m.groups()
        name, flags = clean_name(name)
        rows[name] = dict(region=region, rank=int(rk) if rk else None, W=int(w), L=int(l), AWP=float(awp),
                          Raw=float(raw), Penalty=float(pen or 0), Final=float(fin), flags=flags,
                          below_min=None if rk else "min_games", sheet=None)
    return rows


def _norm(s: str) -> str:
    s = s.lower().replace("&", "and").replace(".", "").replace("-", " ")
    s = re.sub(r"\(.*?\)", "", s)
    for w in ("university of ", " university", "college of ", " college", "the ", "saint ", "st "):
        s = s.replace(w, " ")
    return re.sub(r"\s+", " ", s).strip()


def match_names(official: list[str], feed: list[str]) -> dict[str, str]:
    """official name -> feed name (best fuzzy match on normalized names)."""
    norm_feed = {_norm(f): f for f in feed}
    out = {}
    for o in official:
        if MANUAL_ALIASES.get(o) in feed:
            out[o] = MANUAL_ALIASES[o]
            continue
        if o in feed:
            out[o] = o
            continue
        c = difflib.get_close_matches(_norm(o), list(norm_feed), 1, 0.75)
        if c:
            out[o] = norm_feed[c[0]]
    return out


M1_ROW = re.compile(r"^(\d+) (.+?) (\d+) (\d+) ([\d.]+) (.+?) (NR|\d+)\s*$")


def parse_m1_computer(path: str) -> dict[str, dict]:
    """ACHA M1 'Computer Poll Average' PDF -> {team: {rank, A, B, avg, league, last}} (ranking-sorted pages only)."""
    rows = {}
    for page in pypdf.PdfReader(path).pages:
        text = page.extract_text()
        if "SORTED BY LEAGUE" in text:
            break
        for line in text.splitlines():
            m = M1_ROW.match(line.strip())
            if m:
                rows[m.group(2).strip()] = dict(rank=int(m.group(1)), A=int(m.group(3)), B=int(m.group(4)),
                                                avg=float(m.group(5)), league=m.group(6).strip(),
                                                last=None if m.group(7) == "NR" else int(m.group(7)))
    return rows


# ----------------------------------------------------------------------------- strict name matching
EXPAND = {"univ": ["university"], "wisc": ["wisconsin"], "mass": ["massachusetts"], "nc": ["north", "carolina"],
          "unc": ["north", "carolina"], "csu": ["california", "state"], "cal": ["california"], "st": ["saint"],
          "ucla": ["california", "los", "angeles"], "uc": ["california"], "tech": ["technological"], "mt": ["mount"],
          "msu": ["metropolitan", "state"], "suny": ["suny"], "u": []}
STOP = {"university", "of", "the", "college", "at", "and", "in"}


def core(name: str) -> list[str]:
    s = name.lower().replace("&;", "&").replace("&amp;", "&").replace("&", " and ").replace("'", "").replace("\u2019", "").replace(".", " ")
    s = re.sub(r"\(.*?\)", " ", s).replace("-", " ").replace(",", " ")
    out = []
    for t in s.split():
        out += EXPAND.get(t, [t])
    return [t for t in out if t not in STOP]


def tok_eq(a: str, b: str) -> bool:
    return a == b or (min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a))) or \
        (min(len(a), len(b)) >= 5 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.8)


def covered(xs: list[str], ys: list[str]) -> bool:
    return all(any(tok_eq(x, y) for y in ys) for x in xs)


ALIASES = {"Dakota College": "Dakota College-Bottineau"}  # official -> feed, where word rules can't decide


def match_strict(official: list[str], feed: list[str]) -> dict[str, str]:
    """One-to-one official -> feed mapping. Exact core-token match beats a fuzzy token bijection, which beats a
    unique subset ('Dakota College' -> 'Dakota College-Bottineau'). Distinctive words must agree, so
    'Saint Cloud State' never maps to 'Colorado State'."""
    fc = {f: core(f) for f in feed}
    # identical names first: core() drops "university"/"college", so "Boston College" and "Boston University"
    # share the core ["boston"] and would otherwise pair up in whatever order the lists come in
    cands = [(5, o, o) for o in official if o in fc]
    cands += [(4, o, ALIASES[o]) for o in official if ALIASES.get(o) in feed]
    for o in official:
        oc = core(o)
        if not oc:
            continue
        subs = []
        for f, c in fc.items():
            if f == o:
                continue
            if sorted(oc) == sorted(c):
                cands.append((3, o, f))
            elif covered(oc, c) and covered(c, oc):
                cands.append((2, o, f))
            elif covered(oc, c) or covered(c, oc):
                subs.append(f)
        if len(subs) == 1:
            cands.append((1, o, subs[0]))
    cands.sort(key=lambda x: -x[0])
    out, used = {}, set()
    for sc, o, f in cands:
        if o in out or f in used:
            continue
        # a subset/fuzzy match is ambiguous if the same official name has another candidate at that score
        if sc < 4 and sum(1 for s2, o2, f2 in cands if o2 == o and s2 == sc and f2 not in used) > 1:
            continue
        out[o] = f
        used.add(f)
    return out




# ----------------------------------------------------------------------------- release registry
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def releases(season: str) -> list[dict]:
    """data/official/<season>/manifest.json releases, oldest first: [{label, thru, raw, full, ...}]."""
    p = os.path.join(ROOT, "data/official", season, "manifest.json")
    if not os.path.exists(p):
        return []
    with open(p) as f:
        return sorted(json.load(f).get("releases", []), key=lambda r: r["thru"])


# releases with a raw-data file (what the backtests need); a full-only release has "raw": null
RELEASES = {s: [(r["label"], r["thru"]) for r in releases(s) if r.get("raw")]
            for s in sorted(os.listdir(os.path.join(ROOT, "data/official"))) if releases(s)}


def raw_file(season: str, label: str) -> str:
    r = next(x for x in releases(season) if x["label"] == label)
    return os.path.join(ROOT, "data/official", season, r["raw"])


def map_official(rows: dict[str, dict], names: list[str]) -> dict[str, dict]:
    """{official name: row} -> {our name: row}, dropping names that do not map one-to-one."""
    nm = match_strict(list(rows), list(names))
    return {nm[o]: r for o, r in rows.items() if o in nm}


def anchor_from_full(full: dict[str, dict], base: dict, games: list, label: str, through: str) -> dict:
    """Anchor from a release that has only its full ranking (2026-27 R4 was posted without raw data).

    The full file gives W, L and Raw (= Total). Ties, OT results and goal differential are not in it, so they come
    from `base` (the last raw-data anchor) plus the feed games up to this release's cutoff. Only OTL and T touch the
    ratings (OTAdj = 0.5 * OTL / GP); goal differential only splits the rating into GmPerf and Sched.
    Leave-one-raw-out test on 2025-26 (predict release C when B has no raw file, 7 cases): anchoring this way on B
    gives a rating error of 0.063 and 65/80 exact top-20 positions, staying on A's raw data 0.101 and 57/80."""
    from engine.engine import OT_ADJ, anchor_from_official, solve
    est = solve([g for g in games if g.date <= through], anchor=base)
    rows = {}
    for t, x in full.items():
        e = est.get(t)
        gp = x["W"] + x["L"] + (e.t if e else 0)
        if not e or not gp:
            continue
        otl = min(e.otl, x["L"])
        rows[t] = dict(W=x["W"], L=x["L"], T=e.t, OTW=min(e.otw, x["W"]), OTL=otl, GmPerf=e.gmperf,
                       Total=x["Raw"], OTAdj=OT_ADJ * otl / gp)
    a = anchor_from_official(rows, label, through)
    a["basis"] = f"full ranking only; ties, OT losses and goal differential estimated from {base['label']} raw data plus the feed"
    return a


def load_anchor(season: str, through: str, names: list[str], games: list | None = None) -> dict | None:
    """Anchor for solve(): the latest official release whose cutoff is on or before `through`.
    If that release has no raw-data file, its full ranking is used with `games` filling the gaps (anchor_from_full);
    without `games` the latest release that has raw data is used."""
    from engine.engine import anchor_from_official
    rel = [r for r in releases(season) if r["thru"] <= through]
    with_raw = [r for r in rel if r.get("raw")]
    if not with_raw:
        return None
    r = with_raw[-1]
    a = anchor_from_official(map_official(parse_raw_pdf(raw_file(season, r["label"])), names), r["label"], r["thru"])
    if games is not None and rel[-1] is not r:
        r = rel[-1]
        full = parse_full(os.path.join(ROOT, "data/official", season, r["full"]))
        a = anchor_from_full(map_official(full, names), a, games, r["label"], r["thru"])
    a.update(posted=r.get("posted"), source=r.get("source"))
    return a
