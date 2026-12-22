"""One-off, Dec 2026: undo the Zagreb merge, fix five club places and eleven colleges.

ZAGREB. The alias table sent "Zagreb", "Cibona Zagreb", "Benston Zagreb" and
"Dinamo Zagreb" to "Cedevita Zagreb": five clubs in one. The names below are the
ones the first upload carried (nba_players_careers_READY.json at 8bf97e9,
2025-12-07). All ten plain "Zagreb" stints were checked and are KK Zagreb: the
player's Wikipedia article names or links KK Zagreb (for Erik Daniels, its
"KK Zagreb players" category, and FIBA's EuroChallenge record). "Cedevita
Zagreb" is the club already stored as "Cedevita".
What keeps it fixed: data/teams/team_aliases.json, updated here.

PLACES. Set in team_locations.json, which the daily job reads, and on the
stored stints, which it does not revisit for retired players.

COLLEGES. The last school sat inside {{nowrap|...}}, which the parser dropped
(wiki_parser._college_text now keeps it). Values from each player's article.

Idempotent. Run:  python3 scripts/fix_clubs_dec2026.py
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CAREERS = ROOT / "data" / "players" / "nba_players_careers.json"
READY = ROOT / "nba_players_careers_READY.json"
LOCATIONS = ROOT / "data" / "teams" / "team_locations.json"
ALIASES = ROOT / "data" / "teams" / "team_aliases.json"
REVIEW = ROOT / "data" / "teams" / "teams_needing_review.json"

# club -> [(player, start year)] among the stints stored as "Cedevita Zagreb"
ZAGREB = {
    "KK Zagreb": [
        ("Damir Markota", 2012), ("Dario Saric", 2009), ("DeMarcus Nelson", 2009),
        ("Diante Garrett", 2011), ("Erik Daniels", 2010), ("Mario Kasun", 2010),
        ("Mike James (1990)", 2012), ("Sean May", 2011), ("TJ Ford", 2011),
        ("Trey Gilder", 2010)],
    "Cibona": [
        ("Chucky Atkins", 1997), ("D.J. Strawberry", 2012), ("Dell Demps", 1998),
        ("Doug Lee", 1993), ("Gordan Giricek", 1993), ("Gordan Giricek", 2010),
        ("Jamison Brewer", 2005), ("Khalid El-Amin", 2011), ("Rawle Marshall", 2008)],
    "Benston Zagreb": [
        ("Dalibor Bagaric", 1997), ("Dalibor Bagaric", 1999), ("Zoran Planinic", 1999)],
    "Dinamo Zagreb": [("Damir Markota", 2022)],
    "Cedevita": [
        ("AJ Guyton", 2007), ("Allan Ray", 2013), ("Chris Johnson", 2017),
        ("Chris Owens", 2011), ("Corsley Edwards", 2010), ("David Stockton", 2016),
        ("Demetris Nichols", 2017), ("Duje Dukan", 2016), ("God Shammgod", 2008),
        ("James White", 2015), ("Josh Magette", 2018), ("Josh Selby", 2014),
        ("Nolan Smith", 2013), ("Will Cherry", 2017)],
}
CLUB_OF = {who: club for club, rows in ZAGREB.items() for who in rows}

ALIAS = {"Zagreb": "KK Zagreb", "Cibona Zagreb": "Cibona", "Cedevita Zagreb": "Cedevita"}
ALIAS_GONE = ("Benston Zagreb", "Dinamo Zagreb")

PLACES = {
    "KK Zagreb": ("Zagreb", "", "Croatia"),
    "Hemofarm": ("Vršac", "", "Serbia"),
    "Khimik Engels": ("Engels", "", "Russia"),
    "Vojvodina": ("Novi Sad", "", "Serbia"),
    "Vojvodina Srbijagas": ("Novi Sad", "", "Serbia"),   # Belgrade only until 2000
    "Baltimore Bullets (1944–1954)": ("Baltimore", "Maryland", "USA"),
    "Baltimore Bullets (EPBL)": ("Baltimore", "Maryland", "USA"),
    "New Orleans/Oklahoma City Hornets": ("Oklahoma City", "Oklahoma", "USA"),
}

COLLEGES = {
    "Al Brightman": "Charleston (WV) (1945–1946)",
    "Gaylon Nickerson": "*Wichita State (1989–1990) *Butler CC (1990–1991) "
                        "*Kansas State (1991–1992) *Northwestern Oklahoma State (1993–1994)",
    "Howard Nathan": "*DePaul (1991–1992) *Louisiana–Monroe (1993–1994) "
                     "*Northwest Arkansas CC (1994–1995)",
    "Ivan Johnson": "*Cisco JC (2002–2003) *L.A. Southwest CC (2004–2005) "
                    "*Oregon (2005–2006) *Cal State San Bernardino (2006–2007)",
    "Lee Johnson": "*McCook CC (1975–1976) *Montana (1976–1977) *East Texas A&M (1977–1979)",
    "Lee Knorek": "*DeSales (OH) *Detroit Mercy (1942–1943, 1946–1947)",
    "Lucious Jackson": "*Texas Southern (1960–1961) *Texas–Rio Grande Valley (1961–1964)",
    "Marshall Rogers": "*Kansas (1972–1973) *Texas–Rio Grande Valley (1974–1976)",
    "Qyntel Woods": "*Moberly Area CC (2000–2001) *Northeast Mississippi CC (2001–2002)",
    "Ron Moore": "*Salem (1982–1984) *West Virginia State (1985–1987)",
    "Tom Black": "*Wisconsin (1960–1961) *South Dakota State (1962–1964)",
}


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    for path in (CAREERS, READY):
        players, n_club, n_place, n_college = _load(path), 0, 0, 0
        for p in players:
            for s in p.get("career_history", []):
                if s["team"] == "Cedevita Zagreb":
                    year = int(re.search(r"\d{4}", s["years"]).group())
                    s["team"] = CLUB_OF[(p["player"], year)]   # KeyError = unlisted
                    n_club += 1
                place = PLACES.get(s["team"])
                if place and (s.get("city"), s.get("state"), s.get("country")) != place:
                    s["city"], s["state"], s["country"] = place
                    n_place += 1
            if p.get("current_team") == "Cedevita Zagreb":
                p["current_team"] = p["career_history"][-1]["team"]
            fixed = COLLEGES.get(p["player"])
            if fixed and path == CAREERS and p.get("college") != fixed:
                p["college"] = fixed
                n_college += 1
        _write(path, players)
        print(f"{path.name}: {n_club} Zagreb stints, {n_place} places, {n_college} colleges")

    locations = _load(LOCATIONS)
    for team, (city, state, country) in PLACES.items():
        entry = locations.get(team) or {"team": team, "league": ""}
        entry.update({"city": city, "state": state, "country": country})
        locations[team] = entry
    _write(LOCATIONS, dict(sorted(locations.items())))

    review = _load(REVIEW)
    for team in PLACES:
        review.pop(team, None)
    _write(REVIEW, review)

    raw = _load(ALIASES)
    raw["aliases"].update(ALIAS)
    for name in ALIAS_GONE:
        raw["aliases"].pop(name, None)
    raw["aliases"] = dict(sorted(raw["aliases"].items()))
    _write(ALIASES, raw)


if __name__ == "__main__":
    main()
