"""One stint per franchise NAME (and home city): split what crosses a rename.

THE RULE. A stint carries the name and city the team had in those seasons.
Kevin Durant's 2007-2016 is Seattle SuperSonics 2007-2008, then Oklahoma City
Thunder 2008-2016. Years come from ERA_TABLE (scripts/era_correct_teams.py) and
CITY_ERAS (scripts/sync_era_locations.py: the Warriors left Oakland in 2019
without changing name).

WHERE IT RUNS. In merge_player(), on the freshly parsed article BEFORE the
"keep the career with more stints" test -- a split record compared with an
unsplit parse would always win, and the player would stop updating -- and again
in _persist() over every player. Idempotent: a piece never crosses a boundary.

ONE FRANCHISE, ONE TEAM. Every piece keeps the undivided years in `span`, and
joined() puts the pieces back together for anything that counts teams, stays or
returns. index.html's joinSplits() is the same rule.

TWO OTHER BALTIMORE BULLETS. The Wizards were the Baltimore Bullets in 1963-73.
The club that folded in 1954 and the Eastern League team of 1958-61 only share
the name. They used to be filed under the Wizards, and from there relabelled
"Chicago Packers", a team that first played in 1961.

Run standalone to apply to both stored files:
    python3 scripts/era_stints.py            # report only
    python3 scripts/era_stints.py --apply
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import split_combined_teams
import stint_order
from era_correct_teams import ERA_TABLE
from sync_era_locations import CITY_ERAS, LOC, loc_for
from wiki_parser import _select_current_team

ROOT = Path(__file__).resolve().parent.parent
CAREERS = ROOT / "data" / "players" / "nba_players_careers.json"
READY = ROOT / "nba_players_careers_READY.json"

OPEN = 9999
OLD_BULLETS = "Baltimore Bullets (1944–1954)"
EASTERN_BULLETS = "Baltimore Bullets (EPBL)"
WIZARDS_FIRST_SEASON = 1961

_FRANCHISE = {name: fr for fr, eras in ERA_TABLE.items() for _, name in eras}
_RANGE = re.compile(r"^\s*(\d{4})\s*(?:([–-])\s*(\d{4}|\d{2}|present)?)?\s*$", re.I)


def year_range(years):
    """(start, end, dash) of one plain span, or None ("2011,, 2012-2015")."""
    m = _RANGE.match(str(years or ""))
    if not m:
        return None
    start, dash, end = int(m.group(1)), m.group(2) or "–", m.group(3)
    if not m.group(2):
        return start, start, dash
    if not end or end.lower() == "present":
        return start, OPEN, dash
    if len(end) == 2:
        full = start // 100 * 100 + int(end)
        return start, full if full >= start else full + 100, dash
    return start, int(end), dash


def _eras(franchise: str):
    """[(start, end, name)] with end exclusive."""
    t = ERA_TABLE[franchise]
    return [(b, t[i + 1][0] if i + 1 < len(t) else OPEN, n)
            for i, (b, n) in enumerate(t)]


def _name_in(franchise: str, year: int) -> str:
    return next(n for a, b, n in _eras(franchise) if a <= year < b)


def franchise(team: str, start: int):
    """Franchise behind a stored name, or None. A former name used after the
    team dropped it is another club (the G League's San Diego Clippers)."""
    fr = _FRANCHISE.get(team)
    if not fr:
        return None
    if max(b for _, b, n in _eras(fr) if n == team) < start:
        return None
    return fr


def _other_bullets(team: str, start: int):
    if team in ("Baltimore Bullets", "Chicago Packers") and start < WIZARDS_FIRST_SEASON:
        return OLD_BULLETS if start <= 1954 else EASTERN_BULLETS
    return None


def _place(stint: dict) -> None:
    r = year_range(stint.get("years"))
    loc = loc_for(stint["team"], r and r[0], r and r[1])
    if loc:
        stint["city"], stint["state"], stint["country"] = loc


def split(stint: dict) -> list[dict]:
    team = (stint.get("team") or "").strip()
    r = year_range(stint.get("years"))
    if not team or not r:
        return [stint]
    start, end, dash = r
    other = _other_bullets(team, start)
    if other:
        return [{**stint, "team": other, "city": "Baltimore",
                 "state": "Maryland", "country": "USA"}]
    fr = franchise(team, start)
    if not fr and "/" in team:      # "Seattle SuperSonics / Oklahoma City Thunder"
        fr = split_combined_teams._identify(
            team, (start, split_combined_teams.CURRENT_YEAR if end == OPEN else end))
    if not fr:
        return [stint]

    cuts = sorted({b for b, _ in ERA_TABLE[fr]} | {b for b, *_ in CITY_ERAS.get(fr, [])})
    cuts = [c for c in cuts if start < c < end]
    if not cuts:
        # A bare year on a boundary can be either season: the stored name stands.
        fits = any(a <= start < b or (start == end == b)
                   for a, b, n in _eras(fr) if n == team)
        out = {**stint, "team": team if fits else _name_in(fr, start)}
        _place(out)
        return [out]

    points = [start, *cuts, end]
    pieces = []
    for i, (a, b) in enumerate(zip(points, points[1:])):
        piece = {**stint, "team": _name_in(fr, a),
                 "years": f"{a}{dash}{'present' if b == OPEN else b}",
                 "span": stint.get("span") or stint["years"]}
        if i:
            piece.pop("start_date", None)
        _place(piece)
        pieces.append(piece)
    return pieces


def apply(players: list) -> list[tuple]:
    """Split in place. Returns [(player, old team, years, [(team, years)])]."""
    changes = []
    for p in players:
        old = p.get("career_history") or []
        new, touched = [], False
        for s in old:
            pieces = split(s)
            if len(pieces) > 1 or pieces[0].get("team") != s.get("team"):
                touched = True
                changes.append((p.get("player"), s.get("team"), s.get("years"),
                                [(x["team"], x["years"]) for x in pieces]))
            new += pieces
        p["career_history"] = new
        if touched and p.get("current_team"):
            p["current_team"] = _select_current_team(new)
    return changes


def joined(history: list) -> list[dict]:
    """career_history with split pieces put back together: one entry per stay.

    Each is {teams: [names in order], team: the last of them, years, pieces}.
    Grouped by span, not adjacency: a G League assignment can sort in between.
    """
    out, open_spans = [], {}
    for s in history or []:
        team = (s.get("team") or "").strip()
        key = (s["span"], _FRANCHISE.get(team)) if s.get("span") else None
        entry = open_spans.get(key) if key else None
        if entry is None:
            entry = {"teams": [], "pieces": []}
            out.append(entry)
            if key:
                open_spans[key] = entry
        entry["pieces"].append(s)
        if team not in entry["teams"]:
            entry["teams"].append(team)
    for e in out:
        e["team"] = e["pieces"][-1].get("team") or ""
        e["years"] = e["pieces"][0].get("years") or ""
        if len(e["pieces"]) > 1:
            first = year_range(e["pieces"][0].get("years"))
            last = year_range(e["pieces"][-1].get("years"))
            if first and last:
                e["years"] = (f"{first[0]}{first[2]}"
                              f"{'present' if last[1] == OPEN else last[1]}")
    return out


def back_at(stay: dict, been: set) -> str:
    """The team this stay returned to, or "". Adds the stay to `been`. The two
    Oklahoma City seasons did not make the Hornets a different team to return to."""
    names = ["New Orleans Hornets" if n == "New Orleans/Oklahoma City Hornets" else n
             for n in stay["teams"]]
    hit = next((n for n in names if n in been), "")
    been.update(names)
    return hit


def main() -> None:
    write = "--apply" in sys.argv
    for path in (CAREERS, READY):
        players = json.loads(path.read_text(encoding="utf-8"))
        changes = apply(players)
        stint_order.order_players(players)
        print(f"{path.name}: {len(changes)} stint(s)")
        if path == CAREERS:
            for who, team, years, pieces in changes:
                print(f"  {who} | {team} {years} -> "
                      + "; ".join(f"{t} {y}" for t, y in pieces))
        if write:
            path.write_text(json.dumps(players, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")


if __name__ == "__main__":
    main()
